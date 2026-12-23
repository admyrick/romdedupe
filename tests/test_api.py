from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app
from tests.conftest import Farm


@pytest.fixture
def client(farm: Farm) -> Iterator[TestClient]:
    with TestClient(create_app(farm.config)) as c:
        yield c


def add(client: TestClient, farm: Farm, *folders: str, scan: bool = False) -> list[int]:
    for folder in folders:
        (farm.roms / folder).mkdir(parents=True, exist_ok=True)
    body = {"libraries": [{"path": str(farm.roms / f)} for f in folders], "scan": scan}
    response = client.post("/api/libraries", json=body)
    assert response.status_code == 201, response.text
    return [lib["id"] for lib in response.json()["libraries"]]


def test_browse_lists_roots_then_folders(client: TestClient, farm: Farm) -> None:
    farm.write("snes/a.sfc")
    farm.write("@eaDir/x")
    os.symlink("/etc", farm.roms / "etc")
    roots = client.get("/api/browse").json()["folders"]
    assert roots[0]["path"] == str(farm.roms) and roots[0]["online"]
    page = client.get("/api/browse", params={"path": roots[0]["path"]}).json()
    assert [(f["name"], f["system"]) for f in page["folders"]] == [("snes", "snes")]
    assert page["parent"] is None


@pytest.mark.parametrize("path", ["/etc", "{roms}/../data", "{roms}/etc-link", "../x"])
def test_browse_refuses_to_leave_the_roots(client: TestClient, farm: Farm, path: str) -> None:
    os.symlink("/etc", farm.roms / "etc-link")
    assert (
        client.get("/api/browse", params={"path": path.format(roms=farm.roms)}).status_code == 403
    )


def test_add_scan_and_read_back(client: TestClient, farm: Farm) -> None:
    farm.write("gb/a.gb", b"a")
    farm.write("nes/a.nes", b"a")
    add(client, farm, "gb", "nes", scan=True)
    jobs = client.get("/api/jobs").json()["jobs"]
    assert len({j["run_id"] for j in jobs}) == 1 and len(jobs) == 2
    for job in jobs:
        farm.drive(job["id"])
    assert [lib["file_count"] for lib in client.get("/api/libraries").json()] == [1, 1]


def test_overlapping_libraries_are_refused(client: TestClient, farm: Farm) -> None:
    add(client, farm, "a/b")
    for clash in ("a", "a/b", "a/b/c"):
        (farm.roms / clash).mkdir(parents=True, exist_ok=True)
        body = {"libraries": [{"path": str(farm.roms / clash)}]}
        assert client.post("/api/libraries", json=body).status_code == 409
    add(client, farm, "a/bc")  # similar name, separate folder


def test_batch_add_is_all_or_nothing(client: TestClient, farm: Farm) -> None:
    (farm.roms / "ok").mkdir()
    body = {"libraries": [{"path": str(farm.roms / "ok")}, {"path": str(farm.roms / "nope")}]}
    assert client.post("/api/libraries", json=body).status_code == 400
    assert client.get("/api/libraries").json() == []


def test_edit_and_remove_library(client: TestClient, farm: Farm) -> None:
    path = farm.write("gb/a.gb")
    (lib,) = add(client, farm, "gb")
    url = f"/api/libraries/{lib}"
    changed = client.patch(
        url, json={"name": "Game Boy", "system": "gb", "exclude_patterns": ["hacks"]}
    )
    assert (changed.json()["name"], changed.json()["exclude_patterns"]) == ("Game Boy", ["hacks"])
    assert client.patch(url, json={"system": "atari9000"}).status_code == 422
    job = client.post("/api/jobs", json={"type": "scan"}).json()["jobs"][0]
    assert client.delete(url).status_code == 409
    farm.drive(job["id"])
    assert client.delete(url).status_code == 200
    assert client.get("/api/libraries").json() == [] and path.exists()
    add(client, farm, "gb")  # can be added again right away


def test_dry_run_changes_nothing(client: TestClient, farm: Farm) -> None:
    add(client, farm, "gb")
    response = client.post("/api/jobs?dry_run=true", json={"type": "scan"})
    assert response.json()["dry_run"] is True and len(response.json()["jobs"]) == 1
    assert client.get("/api/jobs").json()["jobs"] == []


def test_double_click_creates_one_job(client: TestClient, farm: Farm) -> None:
    add(client, farm, "gb")
    headers = {"Idempotency-Key": "abc"}
    first = client.post("/api/jobs", json={"type": "scan"}, headers=headers)
    second = client.post("/api/jobs", json={"type": "scan"}, headers=headers)
    assert first.json() == second.json() and second.status_code == 202
    assert second.headers["idempotent-replay"] == "true"
    assert len(client.get("/api/jobs").json()["jobs"]) == 1
    other = client.post("/api/jobs", json={"type": "scan", "full": True}, headers=headers)
    assert other.status_code == 422


def test_job_actions_and_errors(client: TestClient, farm: Farm) -> None:
    add(client, farm, "gb")
    job = client.post("/api/jobs", json={"type": "scan"}).json()["jobs"][0]
    url = f"/api/jobs/{job['id']}"
    assert job["allowed_actions"] == ["pause", "cancel"]
    assert client.post(f"{url}/pause").json()["state"] == "paused"
    refused = client.post(f"{url}/pause")
    assert refused.status_code == 409 and "paused" in refused.json()["detail"]
    assert client.post(f"{url}/dismiss").status_code == 409
    assert client.post(f"{url}/cancel").json()["state"] == "cancelled"
    assert client.post(f"{url}/explode").status_code == 422
    assert client.get("/api/jobs/999").status_code == 404
    assert client.post("/api/jobs/clear-finished").json()["hidden"] == [job["id"]]
    assert client.get("/api/jobs").json()["jobs"] == []


def test_retry_failed_files(client: TestClient, farm: Farm) -> None:
    farm.write("gb/bad1.zip", b"junk")
    farm.write("gb/bad2.zip", b"junk")
    add(client, farm, "gb", scan=True)
    source = farm.drive(client.get("/api/jobs").json()["jobs"][0]["id"])
    url = f"/api/jobs/{source['id']}"
    items = client.get(f"{url}/items").json()["items"]
    items.sort(key=lambda i: i["ref"])
    assert [i["ref"] for i in items] == ["bad1.zip", "bad2.zip"]
    farm.zip("gb/bad1.zip", {"a.gb": b"a"})
    queued = client.post(f"{url}/retry-items", json={"item_ids": [items[0]["id"]]})
    assert queued.status_code == 202 and queued.json()["files"] == 1
    assert farm.drive(queued.json()["job"]["id"])["result"]["hashed_files"] == 1
    assert [i["ref"] for i in client.get(f"{url}/items").json()["items"]] == ["bad2.zip"]
    assert client.get(url).json()["failed_items"] == 1


def test_finished_jobs_page(client: TestClient, farm: Farm) -> None:
    lib = farm.library()
    for _ in range(5):
        farm.scan(lib)
    first = client.get("/api/jobs?limit=2").json()
    assert [j["id"] for j in first["jobs"]] == [5, 4] and first["more"]
    rest = client.get("/api/jobs?limit=3&before=4").json()
    assert [j["id"] for j in rest["jobs"]] == [3, 2, 1] and not rest["more"]


def test_logs_page_backwards(client: TestClient, farm: Farm) -> None:
    job = farm.drive(farm.queue_scan(farm.library()))
    page = client.get(f"/api/jobs/{job['id']}/logs?limit=1").json()
    assert page["lines"][0]["message"] == "Finished" and page["more"]


def test_settings(client: TestClient) -> None:
    assert client.get("/api/settings").json()["max_concurrent_jobs"] == 1
    assert client.patch("/api/settings", json={"extensions": [".NES", "zip"]}).json()[
        "extensions"
    ] == [
        "nes",
        "zip",
    ]
    for bad in ({"max_concurrent_jobs": 99}, {"nope": 1}, {"extensions": []}):
        assert client.patch("/api/settings", json=bad).status_code == 422


def test_other_websites_cannot_send_changes(client: TestClient, farm: Farm) -> None:
    add(client, farm, "gb")
    evil = client.post(
        "/api/jobs", json={"type": "scan"}, headers={"Origin": "http://evil.example"}
    )
    assert evil.status_code == 403
    same = client.post("/api/jobs", json={"type": "scan"}, headers={"Origin": "http://testserver"})
    assert same.status_code == 202


def test_openapi_and_unknown_routes(client: TestClient) -> None:
    assert "/api/jobs" in client.get("/api/openapi.json").json()["paths"]
    assert client.get("/api/nope").status_code == 404


def test_health_reports_a_dead_worker(client: TestClient, farm: Farm) -> None:
    assert client.get("/api/health").status_code == 503
    farm.worker.tick()
    assert client.get("/api/health").status_code == 200
