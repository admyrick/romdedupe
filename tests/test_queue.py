from __future__ import annotations

import os
import signal
import subprocess
import sys
import time

import pytest

from backend.api.jobs import queue_scans
from backend.core import scanner
from backend.core.errors import StopRequested
from backend.db import connect, write_tx
from backend.queue import states, store
from backend.queue.worker import AlreadyRunning, Worker, lock_exclusive
from tests.conftest import Farm


@pytest.fixture
def slow(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every file take a moment, stoppable like the real thing."""
    real = scanner.hash_file

    def hash_slowly(path, ext, stop, sig=None):  # type: ignore[no-untyped-def]
        for _ in range(5):
            time.sleep(0.01)
            stop(0)
        return real(path, ext, stop, sig)

    monkeypatch.setattr(scanner, "hash_file", hash_slowly)
    monkeypatch.setattr(scanner, "COMMIT_SECONDS", 0.0)


def act(farm: Farm, job_id: int, action: str) -> dict:
    with write_tx(farm.conn):
        return store.user_action(farm.conn, job_id, action)


def hashed(farm: Farm) -> int:
    return farm.conn.execute("SELECT COUNT(*) FROM files WHERE hash_state='done'").fetchone()[0]


def run_until_hashed(farm: Farm, count: int) -> None:
    deadline = time.monotonic() + 20
    while hashed(farm) < count:
        assert time.monotonic() < deadline
        farm.worker.tick()
        time.sleep(0.005)


def test_every_state_has_actions_and_targets_are_real() -> None:
    assert set(states.USER_ACTIONS) == set(states.ALL)
    for moves in states.USER_ACTIONS.values():
        assert set(moves.values()) <= set(states.ALL)
    for state in states.WAITING:
        assert states.RUNNING in states.WORKER_MOVES[state]


def test_pause_is_confirmed_by_the_worker_then_resumes(farm: Farm, slow: None) -> None:
    for i in range(30):
        farm.write(f"{i:02}.gb", bytes([i]))
    job_id = farm.queue_scan(farm.library())
    run_until_hashed(farm, 3)
    assert act(farm, job_id, "pause")["state"] == "pausing"
    job = farm.drive(job_id, frozenset({"paused"}))
    done = hashed(farm)
    assert 3 <= done < 30 and job["running_since"] is None
    for _ in range(20):
        farm.worker.tick()
    assert hashed(farm) == done, "worked while paused"
    assert act(farm, job_id, "resume")["state"] == "resuming"
    job = farm.drive(job_id)
    assert (job["state"], job["result"]["hashed_files"], hashed(farm)) == ("done", 30, 30)


def test_cancel_goes_through_cancelling(farm: Farm, slow: None) -> None:
    for i in range(30):
        farm.write(f"{i:02}.gb", bytes([i]))
    job_id = farm.queue_scan(farm.library())
    run_until_hashed(farm, 2)
    assert act(farm, job_id, "cancel")["state"] == "cancelling"
    with pytest.raises(states.NotAllowed):
        act(farm, job_id, "pause")
    assert farm.drive(job_id)["state"] == "cancelled"
    assert hashed(farm) < 30


def test_waiting_jobs_change_state_at_once(farm: Farm) -> None:
    job_id = farm.queue_scan(farm.library())
    assert act(farm, job_id, "pause")["state"] == "paused"
    assert act(farm, job_id, "resume")["state"] == "resuming"
    assert act(farm, job_id, "cancel")["state"] == "cancelled"
    assert act(farm, job_id, "retry")["state"] == "queued"


def test_killed_worker_continues_from_last_commit(farm: Farm) -> None:
    """Kill a real worker process with SIGKILL, then let a new one finish the job."""
    for i in range(12):
        farm.write(f"{i:02}.gb", os.urandom(6_000_000))
    job_id = farm.queue_scan(farm.library())
    env = {
        **os.environ,
        "ROMDEDUPE_DATA_DIR": str(farm.config.data_dir),
        "ROMDEDUPE_CONFIG_DIR": str(farm.config.config_dir),
        "ROMDEDUPE_RUNTIME_DIR": str(farm.config.runtime_dir),
        "ROMDEDUPE_ROOTS": str(farm.roms),
        "ROMDEDUPE_NICE": "0",
    }
    code = (
        "from backend.core import scanner; import time; real = scanner.hash_file\n"
        "def slow(*a):\n    time.sleep(0.15); return real(*a)\n"
        "scanner.hash_file = slow; scanner.COMMIT_SECONDS = 0\n"
        "from backend.queue.worker import main; main()"
    )
    process = subprocess.Popen([sys.executable, "-c", code], env=env, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 30
        while hashed(farm) < 3:
            assert time.monotonic() < deadline and process.poll() is None
            time.sleep(0.02)
        with pytest.raises(AlreadyRunning):
            lock_exclusive(farm.config.data_dir / "worker.lock")
    finally:
        process.send_signal(signal.SIGKILL)
        process.wait()
    before = hashed(farm)
    stamps = dict(
        farm.conn.execute("SELECT id, hashed_at FROM files WHERE hash_state='done'").fetchall()
    )
    assert 3 <= before < 12
    assert store.get(farm.conn, job_id)["state"] == "running"

    farm.worker.start()
    assert store.get(farm.conn, job_id)["state"] == "resuming"
    job = farm.drive(job_id)
    assert (job["state"], job["result"]["hashed_files"], job["attempts"]) == ("done", 12, 2)
    after = dict(farm.conn.execute("SELECT id, hashed_at FROM files").fetchall())
    assert all(after[i] == t for i, t in stamps.items()), "a finished file was hashed again"


def test_stop_requests_survive_a_crash(farm: Farm) -> None:
    ids = [farm.queue_scan(farm.library(n)) for n in "abc"]
    with write_tx(farm.conn):
        for job_id, state in zip(ids, ("running", "pausing", "cancelling"), strict=True):
            farm.conn.execute("UPDATE jobs SET state=? WHERE id=?", (state, job_id))
        store.recover(farm.conn)
    assert [store.get(farm.conn, i)["state"] for i in ids] == ["resuming", "paused", "cancelled"]


def test_shutdown_leaves_jobs_ready_to_continue(farm: Farm, slow: None) -> None:
    for i in range(30):
        farm.write(f"{i:02}.gb", bytes([i]))
    job_id = farm.queue_scan(farm.library())
    run_until_hashed(farm, 2)
    farm.worker.stop_all()
    assert store.get(farm.conn, job_id)["state"] == "resuming"
    fresh = Worker(farm.config)
    farm.worker = fresh
    fresh.start()
    assert farm.drive(job_id)["state"] == "done"


def test_handler_crash_fails_only_that_job(farm: Farm, monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.queue import worker

    def explode(*_: object) -> dict:
        raise ZeroDivisionError("boom")

    monkeypatch.setitem(worker.HANDLERS, "purge", explode)
    with write_tx(farm.conn):
        bad = store.create(farm.conn, "purge", "x", {"library_id": 1})["id"]
    farm.write("a.gb")
    good = farm.queue_scan(farm.library())
    job = farm.drive(bad)
    assert job["state"] == "failed" and "boom" in job["error"]
    assert farm.drive(good)["state"] == "done"


def test_job_whose_outcome_cannot_be_saved_is_failed(
    farm: Farm, monkeypatch: pytest.MonkeyPatch
) -> None:
    from backend.queue.worker import Running

    def no_space(*_: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Running, "_finish", no_space)
    job = farm.drive(farm.queue_scan(farm.library()))
    assert job["state"] == "failed" and "disk space" in job["error"]


def test_priority_then_position_decides_order(farm: Farm) -> None:
    a, b, c, d = (farm.queue_scan(farm.library(n)) for n in "abcd")
    with write_tx(farm.conn):
        store.set_priority(farm.conn, d, 1)
        store.move(farm.conn, c, before_id=a, after_id=None)
    order = []
    with write_tx(farm.conn):
        while row := store.claim_next(farm.conn, []):
            order.append(row["id"])
    assert order == [d, c, a, b]


def test_moving_many_times_never_runs_out_of_room(farm: Farm) -> None:
    a, b, c = (farm.queue_scan(farm.library(n)) for n in "abc")
    with write_tx(farm.conn):
        for _ in range(200):
            store.move(farm.conn, c, before_id=None, after_id=a)
            store.move(farm.conn, b, before_id=None, after_id=a)
    rows = farm.conn.execute("SELECT id FROM jobs ORDER BY position").fetchall()
    assert [r["id"] for r in rows] == [a, b, c]


def test_one_library_is_never_scanned_twice_at_once(farm: Farm) -> None:
    lib = farm.library()
    farm.queue_scan(lib)
    with write_tx(farm.conn):
        again = queue_scans(farm.conn, [lib])
        assert not again["jobs"] and len(again["already_active"]) == 1
        assert store.claim_next(farm.conn, [lib]) is None


def test_two_libraries_can_run_side_by_side(farm: Farm, slow: None) -> None:
    for lib in "ab":
        for i in range(10):
            farm.write(f"{lib}/{i}.gb", bytes([i]))
    ids = [farm.queue_scan(farm.library(n)) for n in "ab"]
    from backend import settings

    with write_tx(farm.conn):
        settings.update(farm.conn, {"max_concurrent_jobs": 2})
    farm.worker.tick()
    assert [store.get(farm.conn, i)["state"] for i in ids] == ["running", "running"]
    assert all(farm.drive(i)["state"] == "done" for i in ids)


def test_events_are_pruned_but_ids_keep_growing(
    farm: Farm, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "EVENTS_KEPT", 10)
    with write_tx(farm.conn):
        for _ in range(50):
            store.emit(farm.conn, "x", {}, None)
        store.prune(farm.conn)
        farm.conn.execute("DELETE FROM events")
        store.emit(farm.conn, "x", {}, None)
    assert farm.conn.execute("SELECT MIN(id) FROM events").fetchone()[0] == 51


def test_removing_a_library_forgets_rows_but_not_files(farm: Farm) -> None:
    path = farm.write("a.gb", b"a")
    lib = farm.library()
    farm.scan(lib)
    with write_tx(farm.conn):
        farm.conn.execute("UPDATE libraries SET removed_at=1 WHERE id=?", (lib,))
        job = store.create(farm.conn, "purge", "x", {"library_id": lib})
    assert farm.drive(job["id"])["result"] == {"outcome": "forgotten", "files": 1}
    assert path.exists()
    for table in ("files", "hashes", "libraries"):
        assert farm.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def test_a_stop_is_noticed_inside_a_large_file(farm: Farm) -> None:
    path = farm.write("big.iso", bytes(8 * 1024 * 1024))
    calls = []

    def stop(_: int) -> None:
        calls.append(1)
        if len(calls) == 2:
            raise StopRequested

    with pytest.raises(StopRequested):
        scanner.hash_file(path, "iso", stop)


def test_connections_do_not_leak_transactions(farm: Farm) -> None:
    other = connect(farm.config.db_path)
    with pytest.raises(RuntimeError), write_tx(farm.conn):
        store.emit(farm.conn, "x", {}, None)
        raise RuntimeError
    with write_tx(other):  # would block if the lock were still held
        pass
    assert store.last_event_id(other) == 0
    other.close()
