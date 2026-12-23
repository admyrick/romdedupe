"""Smoke tests in a real browser. Skipped if Playwright or the built frontend is missing."""

from __future__ import annotations

import os
import re
import zipfile
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from tests.conftest import Server

sync_api = pytest.importorskip("playwright.sync_api")
Page, expect = sync_api.Page, sync_api.expect

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(
        not (Path(__file__).parent.parent / "frontend/dist/index.html").exists(),
        reason="build the frontend first: cd frontend && npm run build",
    ),
]


@pytest.fixture
def page(server: Server) -> Iterator[Page]:
    with sync_api.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        problems: list[str] = []
        page.on("pageerror", lambda e: problems.append(str(e)))
        page.on(
            "console",
            lambda m: problems.append(m.text) if "Content Security Policy" in m.text else None,
        )
        page.goto(server.url)
        yield page
        browser.close()
        assert not problems, problems


def fill(server: Server, folder: str, files: int, size: int = 10) -> None:
    (server.roms / folder).mkdir(parents=True, exist_ok=True)
    for i in range(files):
        (server.roms / folder / f"Game {i:03}.gb").write_bytes(os.urandom(size))


def add_library(server: Server, folder: str) -> int:
    body = {"libraries": [{"path": str(server.roms / folder)}]}
    return httpx.post(f"{server.url}/api/libraries", json=body).json()["libraries"][0]["id"]


def test_add_folders_and_scan(server: Server, page: Page) -> None:
    fill(server, "Game Boy", 3)
    fill(server, "snes", 2)
    page.get_by_role("button", name="Add folders").first.click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("button", name=str(server.roms)).click()
    dialog.get_by_label(re.compile("Tick all 2")).check()
    expect(dialog.get_by_label("System for snes")).to_have_value("snes")
    dialog.get_by_role("button", name="Add 2 folders").click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("2 of 2 scans finished")).to_be_visible(timeout=15000)
    row = page.get_by_role("row", name=re.compile("Game Boy"))
    expect(row.get_by_role("cell", name="3", exact=True)).to_be_visible()
    expect(row).to_contain_text("just now")


def test_failed_file_is_listed_and_can_be_retried(server: Server, page: Page) -> None:
    fill(server, "gb", 1)
    (server.roms / "gb" / "Broken.zip").write_bytes(b"junk")
    lib = add_library(server, "gb")
    job = httpx.post(f"{server.url}/api/jobs", json={"type": "scan", "library_ids": [lib]}).json()[
        "jobs"
    ][0]
    page.goto(f"{server.url}/jobs/{job['id']}")
    expect(page.get_by_role("heading", name="1 failed file")).to_be_visible(timeout=15000)
    expect(page.get_by_role("cell", name="Broken.zip", exact=True)).to_be_visible()
    expect(page.locator(".log")).to_contain_text("Finished")
    with zipfile.ZipFile(server.roms / "gb" / "Broken.zip", "w") as archive:
        archive.writestr("a.gb", b"fine")
    page.get_by_label("Select Broken.zip").check()
    page.get_by_role("button", name="Retry 1 selected").click()
    expect(page.get_by_role("heading", name="1 failed file")).to_be_hidden(timeout=15000)


def test_pause_cancel_and_reorder(server: Server, page: Page) -> None:
    fill(server, "large", 1, size=10)
    with open(server.roms / "large" / "Huge.iso", "wb") as fh:
        fh.truncate(40_000_000_000)  # sparse: takes far longer than this test
    ids = [add_library(server, "large")]
    for name in ("a", "b", "c"):
        fill(server, name, 1)
        ids.append(add_library(server, name))
    for lib in ids:
        httpx.post(f"{server.url}/api/jobs", json={"type": "scan", "library_ids": [lib]})
    page.goto(f"{server.url}/queue")
    big = page.locator(".job", has_text="Scan of large")
    expect(big).to_contain_text("Running")
    expect(page.get_by_role("button", name=re.compile("1 job running"))).to_be_visible()

    def waiting() -> list[str]:
        return page.locator(".jobs").nth(1).locator(".job-title a").all_inner_texts()

    assert waiting() == ["Scan of a", "Scan of b", "Scan of c"]
    handle = page.get_by_role("button", name=re.compile("Move Scan of c")).bounding_box()
    target = page.locator(".job", has_text="Scan of a").bounding_box()
    assert handle and target
    page.mouse.move(handle["x"] + 10, handle["y"] + 20)
    page.mouse.down()
    page.mouse.move(target["x"] + 20, target["y"] + 5, steps=8)
    page.mouse.up()
    expect(page.locator(".jobs").nth(1).locator(".job-title a").first).to_have_text("Scan of c")
    assert waiting() == ["Scan of c", "Scan of a", "Scan of b"]
    page.get_by_role("button", name=re.compile("Move Scan of b")).press("ArrowUp")
    expect(page.locator(".jobs").nth(1).locator(".job-title a").nth(1)).to_have_text("Scan of b")

    big.get_by_role("button", name="Pause Scan of large").click()
    # A paused job frees its slot, so the others run to the end.
    for name in "abc":
        done = page.locator(".job", has_text=f"Scan of {name}")
        expect(done).to_contain_text("Done", timeout=15000)
    big = page.locator(".job", has_text="Scan of large")
    expect(big).to_contain_text("Paused")
    page.reload()
    expect(big).to_contain_text("Paused")
    big.get_by_role("button", name="Resume Scan of large").click()
    expect(big).to_contain_text("Running", timeout=10000)
    big.get_by_role("button", name="Cancel Scan of large").click()
    expect(big).to_contain_text("Cancelled", timeout=10000)
    page.get_by_role("button", name="Clear finished").click()
    expect(page.locator(".job")).to_have_count(0)


def test_page_recovers_after_a_server_restart(server: Server, page: Page) -> None:
    expect(page.get_by_text("No jobs running")).to_be_visible()
    server.stop()
    expect(page.get_by_text("Can't reach the server")).to_be_visible(timeout=15000)
    server.start()
    expect(page.get_by_text("Can't reach the server")).to_be_hidden(timeout=20000)
    fill(server, "gb", 1)
    lib = add_library(server, "gb")
    httpx.post(f"{server.url}/api/jobs", json={"type": "scan", "library_ids": [lib]})
    expect(page.get_by_text("Scan of gb: 1 file found, 1 file read")).to_be_visible(timeout=15000)


def test_phone_layout_does_not_scroll_sideways(server: Server, page: Page) -> None:
    fill(server, "Nintendo - Super Nintendo Entertainment System (Parent-Clone) (20260101)", 1)
    add_library(server, "Nintendo - Super Nintendo Entertainment System (Parent-Clone) (20260101)")
    httpx.post(f"{server.url}/api/jobs", json={"type": "scan"})
    page.set_viewport_size({"width": 375, "height": 740})
    for path in ("/", "/queue", "/progress", "/jobs/1"):
        page.goto(server.url + path)
        page.wait_for_timeout(300)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), path
