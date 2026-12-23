from __future__ import annotations

import hashlib
import json
import os
import shutil
import unicodedata

import pytest

from backend.core import scanner
from backend.core.walker import Walker
from backend.db import write_tx
from tests.conftest import Farm, chd_v5, nes_rom

HOUR = 3600


def sha1(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


def test_first_scan_hashes_everything_and_skips_nas_junk(farm: Farm) -> None:
    farm.write("nes/Game.nes", nes_rom())
    farm.zip("snes/Other.zip", {"Other.sfc": b"s" * 1024, "readme.txt": b"hi"})
    farm.write("psx/Disc.chd", chd_v5(b"\x01" * 20, b"\x02" * 20))
    farm.write("nes/@eaDir/Game.nes/SYNOPHOTO.nes")
    farm.write("#recycle/Old.nes")
    farm.write("nes/._Game.nes")
    farm.write("nes/cover.png")
    lib = farm.library()
    result = farm.scan(lib)
    assert (result["found"], result["new"], result["hashed_files"], result["ignored"]) == (
        3,
        3,
        3,
        1,
    )
    assert farm.hashes("nes/Game.nes")[0]["header_kind"] == "ines"
    assert [h["member"] for h in farm.hashes("snes/Other.zip")] == ["Other.sfc", "readme.txt"]
    disc = farm.hashes("psx/Disc.chd")[0]
    assert (disc["source"], disc["sha1"], disc["chd_raw_sha1"]) == (
        "chd_header",
        "01" * 20,
        "02" * 20,
    )
    assert [farm.file(p)["system"] for p in ("nes/Game.nes", "snes/Other.zip")] == ["nes", "snes"]
    row = farm.conn.execute("SELECT * FROM libraries WHERE id=?", (lib,)).fetchone()
    assert (row["file_count"], row["availability"]) == (3, "online")


def test_unchanged_files_are_not_read_again(farm: Farm, monkeypatch: pytest.MonkeyPatch) -> None:
    farm.write("a.nes", nes_rom())
    lib = farm.library()
    farm.scan(lib)
    monkeypatch.setattr(scanner, "hash_file", lambda *a: pytest.fail("read an unchanged file"))
    assert farm.scan(lib)["unchanged"] == 1


@pytest.mark.parametrize("shift", [1.5, HOUR, -HOUR])
def test_harmless_mtime_shifts_are_ignored(farm: Farm, shift: float) -> None:
    path = farm.write("a.nes", nes_rom())
    os.utime(path, (1_700_000_000, 1_700_000_000))
    lib = farm.library()
    farm.scan(lib)
    os.utime(path, (1_700_000_000 + shift,) * 2)
    result = farm.scan(lib)
    assert (result["changed"], result["hashed_files"]) == (0, 0)


def test_touched_file_gets_a_quick_check_only(farm: Farm) -> None:
    path = farm.write("a.nes", nes_rom())
    lib = farm.library()
    farm.scan(lib)
    before = farm.hashes("a.nes")[0]["id"]
    os.utime(path, (1, 1))
    assert farm.scan(lib)["hashed_quick"] == 1
    assert farm.hashes("a.nes")[0]["id"] == before


def test_same_size_edit_is_noticed(farm: Farm) -> None:
    path = farm.write("a.gba", b"a" * 1000)
    lib = farm.library()
    farm.scan(lib)
    path.write_bytes(b"b" * 1000)
    os.utime(path, (1, 1))
    farm.scan(lib)
    assert farm.hashes("a.gba")[0]["sha1"] == sha1(b"b" * 1000)


def test_full_scan_reads_everything(farm: Farm) -> None:
    farm.write("a.gba", b"a")
    lib = farm.library()
    farm.scan(lib)
    result = farm.scan(lib, full=True)
    assert (result["hashed_files"], result["hashed_quick"]) == (1, 0)


def test_deleted_file_is_missing_and_keeps_its_hashes_if_it_returns(farm: Farm) -> None:
    path = farm.write("a.gba", b"a")
    farm.write("b.gba", b"b")
    lib = farm.library()
    farm.scan(lib)
    path.rename(farm.config.data_dir / "a.gba")
    assert farm.scan(lib)["missing"] == 1
    assert farm.file("a.gba")["presence"] == "missing"
    (farm.config.data_dir / "a.gba").rename(path)
    result = farm.scan(lib)
    assert farm.file("a.gba")["presence"] == "present" and result["hashed_files"] == 0


@pytest.mark.parametrize("how", ["folder gone", "empty mount point"])
def test_unplugged_drive_is_unavailable_not_deleted(farm: Farm, how: str) -> None:
    farm.write("usb/a.gba", b"a")
    lib = farm.library("usb")
    farm.scan(lib)
    shutil.rmtree(farm.roms / "usb")
    if how == "empty mount point":
        (farm.roms / "usb").mkdir()
    assert farm.scan(lib)["outcome"] == "unavailable"
    assert farm.file("a.gba")["presence"] == "present"
    row = farm.conn.execute("SELECT * FROM libraries WHERE id=?", (lib,)).fetchone()
    assert (row["availability"], row["file_count"]) == ("unavailable", 1)


def test_user_can_confirm_that_an_empty_folder_is_really_empty(farm: Farm) -> None:
    path = farm.write("usb/a.gba", b"a")
    lib = farm.library("usb")
    farm.scan(lib)
    path.unlink()
    assert farm.scan(lib, accept_empty=True)["missing"] == 1


def test_drive_mounted_inside_a_library_goes_offline(farm: Farm) -> None:
    """A second drive can be mounted in a subfolder. Pretend with fake device numbers."""
    farm.write("nes/a.nes")
    farm.write("usb/b.nes")
    lib = farm.library()

    class FakeMounts(Walker):
        plugged_in = True

        def __init__(self, **kwargs: object) -> None:
            super().__init__(**kwargs)  # type: ignore[arg-type]
            self.device_of = lambda p: 2 if self.plugged_in and "/usb" in p else 1

    original, scanner.Walker = scanner.Walker, FakeMounts  # type: ignore[misc]
    try:
        farm.scan(lib)
        FakeMounts.plugged_in = False
        shutil.rmtree(farm.roms / "usb")
        (farm.roms / "usb").mkdir()
        result = farm.scan(lib)
        assert (result["offline"], result["missing"]) == (1, 0)
        assert farm.file("usb/b.nes")["presence"] == "offline"
        farm.write("usb/b.nes")
        FakeMounts.plugged_in = True
        farm.scan(lib)
        assert farm.file("usb/b.nes")["presence"] == "present"
    finally:
        scanner.Walker = original  # type: ignore[misc]


def test_unreadable_folder_does_not_mark_its_files_missing(
    farm: Farm, monkeypatch: pytest.MonkeyPatch
) -> None:
    farm.write("ok/a.nes")
    farm.write("bad/b.nes")
    lib = farm.library()
    farm.scan(lib)
    real = os.scandir

    def scandir(path: str):  # type: ignore[no-untyped-def]
        if str(path).endswith("/bad"):
            raise PermissionError(13, "Permission denied")
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    job = farm.drive(farm.queue_scan(lib))
    assert job["result"]["missing"] == 0 and job["failed_items"] == 1
    assert farm.file("bad/b.nes")["presence"] == "present"


def test_unicode_form_change_keeps_the_same_row(farm: Farm) -> None:
    name = "Pok\u00e9mon.gb"
    path = farm.write(name, b"p")
    lib = farm.library()
    farm.scan(lib)
    file_id = farm.file(name)["id"]
    path.rename(path.with_name(unicodedata.normalize("NFD", name)))
    result = farm.scan(lib)
    assert (result["new"], result["missing"], result["hashed_files"]) == (0, 0, 0)
    assert farm.file(unicodedata.normalize("NFD", name))["id"] == file_id


def test_names_differing_only_in_case_stay_separate(farm: Farm) -> None:
    farm.write("Game.gb", b"1")
    farm.write("game.gb", b"2")
    if len(list(farm.roms.iterdir())) < 2:
        pytest.skip("case-insensitive filesystem")
    lib = farm.library()
    farm.scan(lib)
    farm.scan(lib)
    assert farm.conn.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 2


def test_symlinks_are_skipped(farm: Farm) -> None:
    farm.write("real/a.gb")
    os.symlink(farm.roms / "real", farm.roms / "loop")
    os.symlink(farm.roms / "real/a.gb", farm.roms / "b.gb")
    assert farm.scan(farm.library())["found"] == 1


def test_undecodable_name_is_reported(farm: Farm) -> None:
    farm.write("ok.gb")
    with open(os.fsencode(farm.roms) + b"/bad\xff.gb", "wb") as fh:
        fh.write(b"x")
    job = farm.drive(farm.queue_scan(farm.library()))
    assert job["state"] == "done" and job["failed_items"] == 1


def test_damaged_archive_is_reported_and_not_retried_every_scan(farm: Farm) -> None:
    farm.write("bad.zip", b"PK not really")
    farm.write("ok.gb")
    lib = farm.library()
    job = farm.drive(farm.queue_scan(lib))
    assert (job["result"]["hashed_errors"], job["failed_items"]) == (1, 1)
    assert farm.file("bad.zip")["hash_state"] == "error"
    assert farm.scan(lib)["hashed_errors"] == 0
    farm.zip("bad.zip", {"a.gb": b"fixed"})
    farm.scan(lib)
    assert farm.file("bad.zip")["error"] is None
    assert (
        farm.conn.execute("SELECT failed_items FROM jobs WHERE id=?", (job["id"],)).fetchone()[0]
        == 0
    )


def test_dropped_share_is_retried(farm: Farm, monkeypatch: pytest.MonkeyPatch) -> None:
    farm.write("a.gb", b"a")
    monkeypatch.setattr(scanner, "RETRY_DELAYS", (0.01, 0.01))
    real, calls = scanner.hash_file, []

    def flaky(*args):  # type: ignore[no-untyped-def]
        calls.append(1)
        if len(calls) < 3:
            raise OSError(5, "Input/output error")
        return real(*args)

    monkeypatch.setattr(scanner, "hash_file", flaky)
    result = farm.scan(farm.library())
    assert (len(calls), result["hashed_files"], result["hashed_errors"]) == (3, 1, 0)


def test_drive_lost_during_hashing_fails_then_continues(
    farm: Farm, monkeypatch: pytest.MonkeyPatch
) -> None:
    for i in range(6):
        farm.write(f"usb/{i}.gb", bytes([i]))
    lib = farm.library("usb")
    monkeypatch.setattr(scanner, "RETRY_DELAYS", ())
    monkeypatch.setattr(scanner.storage, "reader_threads", lambda *_: 1)
    away = farm.config.data_dir / "usb"
    real, count = scanner.hash_file, []

    def unplug(path, *args):  # type: ignore[no-untyped-def]
        count.append(path)
        if len(count) == 4:
            (farm.roms / "usb").rename(away)
        return real(path, *args)

    monkeypatch.setattr(scanner, "hash_file", unplug)
    job_id = farm.queue_scan(lib)
    job = farm.drive(job_id)
    assert job["state"] == "failed" and "not there" in job["error"]
    done = farm.conn.execute("SELECT COUNT(*) FROM files WHERE hash_state='done'").fetchone()[0]
    assert done == 3
    away.rename(farm.roms / "usb")
    monkeypatch.setattr(scanner, "hash_file", real)
    from backend.queue import store

    with write_tx(farm.conn):
        store.user_action(farm.conn, job_id, "retry")
    job = farm.drive(job_id)
    assert (job["state"], job["result"]["hashed_files"]) == ("done", 6)
    assert job["progress"]["done"] == job["progress"]["total"] == 6


def test_pulled_drive_that_still_lists_files_stops_the_scan(
    farm: Farm, monkeypatch: pytest.MonkeyPatch
) -> None:
    for i in range(50):
        farm.write(f"{i:02}.gb", bytes([i]))
    monkeypatch.setattr(scanner, "RETRY_DELAYS", ())

    def dead(*_: object) -> None:
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(scanner, "hash_file", dead)
    job = farm.drive(farm.queue_scan(farm.library()))
    assert job["state"] == "failed" and "stopped responding" in job["error"]
    assert job["failed_items"] == scanner.DEAD_DRIVE_FAILURES
    missing = farm.conn.execute("SELECT COUNT(*) FROM files WHERE presence='missing'").fetchone()
    assert missing[0] == 0


def test_multi_file_sets(farm: Farm) -> None:
    farm.write(
        "psx/G (Disc 1).cue", b'FILE "G (Disc 1) (Track 1).bin" BINARY\nFILE "t2.BIN" BINARY'
    )
    farm.write("psx/G (Disc 1) (Track 1).bin", b"1")
    farm.write("psx/T2.bin", b"2")  # wrong case in the cue, as is common
    farm.write("psx/G (Disc 2).chd", chd_v5(b"\x01" * 20, b"\x02" * 20))
    farm.write("psx/G.m3u", b"G (Disc 1).cue\nG (Disc 2).chd\nG (Disc 3).chd\n")
    farm.write("psx/loose.bin", b"3")
    lib = farm.library()
    farm.scan(lib)
    row = farm.conn.execute("SELECT * FROM file_sets").fetchone()
    assert (row["kind"], row["file_count"], row["primary_path"]) == ("m3u", 5, "psx/G.m3u")
    assert json.loads(row["missing_refs"]) == ["G (Disc 3).chd"]
    assert farm.file("psx/loose.bin")["set_id"] is None
    farm.scan(lib)  # rebuilding must not pile up
    assert farm.conn.execute("SELECT COUNT(*) FROM file_sets").fetchone()[0] == 1


def test_progress_moves_during_one_large_file(farm: Farm, monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.queue.context import WorkerContext

    farm.write("big.iso", bytes(64 * 1024 * 1024))
    monkeypatch.setattr(scanner, "wait", lambda f, **k: _wait(f, timeout=0.001, **_only_when(k)))
    seen: list[int] = []
    real = WorkerContext.progress

    def record(self: WorkerContext, **fields: object) -> None:
        if fields.get("phase") == "hash":
            seen.append(fields["bytes_done"])  # type: ignore[arg-type]
        real(self, **fields)

    monkeypatch.setattr(WorkerContext, "progress", record)
    farm.scan(farm.library())
    assert any(0 < n < 64 * 1024 * 1024 for n in seen)
    assert seen == sorted(seen) and seen[-1] == 64 * 1024 * 1024


def _wait(futures, timeout, return_when):  # type: ignore[no-untyped-def]
    from concurrent.futures import wait

    return wait(futures, timeout=timeout, return_when=return_when)


def _only_when(options: dict) -> dict:
    return {"return_when": options["return_when"]}
