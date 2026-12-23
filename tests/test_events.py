"""Live updates, tested against the real server because the streams never end."""

from __future__ import annotations

import json
import os
import signal
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import httpx

from backend.db import connect, write_tx
from tests.conftest import Server

Event = tuple[int, str, Any]


@contextmanager
def listen(server: Server, since: int | None = None, **headers: str) -> Iterator[Iterator[Event]]:
    params = {} if since is None else {"since": since}
    names = {k.replace("_", "-"): v for k, v in headers.items()}
    with httpx.stream(
        "GET", f"{server.url}/api/events", params=params, headers=names, timeout=20
    ) as response:
        assert response.headers["content-type"].startswith("text/event-stream")

        def read() -> Iterator[Event]:
            fields: dict[str, str] = {}
            for line in response.iter_lines():
                if not line:
                    if "data" in fields:
                        yield int(fields["id"]), fields["event"], json.loads(fields["data"])
                    fields = {}
                elif not line.startswith(":"):
                    key, _, value = line.partition(": ")
                    fields[key] = value

        yield read()


def start_scan(server: Server, files: int = 3) -> dict:
    (server.roms / "gb").mkdir(exist_ok=True)
    for i in range(files):
        (server.roms / "gb" / f"{i}.gb").write_bytes(bytes([i]))
    body = {"libraries": [{"path": str(server.roms / "gb")}], "scan": True}
    return httpx.post(f"{server.url}/api/libraries", json=body).json()["scans"]["jobs"][0]


def until_done(events: Iterator[Event], job_id: int) -> list[Event]:
    seen = []
    for event in events:
        seen.append(event)
        if event[1] == "job" and event[2]["id"] == job_id and event[2]["state"] == "done":
            return seen
    raise AssertionError("stream ended early")


def test_stream_follows_a_job(server: Server) -> None:
    with listen(server) as events:
        next_id = httpx.get(f"{server.url}/api/jobs").json()["last_event_id"]
        job = start_scan(server)
        seen = until_done(events, job["id"])
    states = [e[2]["state"] for e in seen if e[1] == "job"]
    assert states == ["queued", "running", "done"]
    assert {"progress", "log"} <= {e[1] for e in seen}
    ids = [e[0] for e in seen]
    assert ids == list(range(next_id + 1, next_id + 1 + len(ids))), "gap or repeat in the stream"


def test_reconnecting_replays_exactly_what_was_missed(server: Server) -> None:
    job = start_scan(server)
    with listen(server, since=0) as events:
        everything = until_done(events, job["id"])
    cut = everything[2][0]
    # Last-Event-ID, sent by a reconnecting browser, wins over the original address.
    with listen(server, since=0, Last_Event_ID=str(cut)) as events:
        assert until_done(events, job["id"]) == everything[3:]


def test_gap_too_large_sends_reset(server: Server) -> None:
    job = start_scan(server)
    with listen(server, since=0) as events:
        until_done(events, job["id"])
    conn = connect(server.db_path)
    with write_tx(conn):
        conn.execute("DELETE FROM events WHERE id <= 3")
    conn.close()
    with listen(server, since=1) as events:
        assert next(events)[1] == "reset"
    with listen(server, since=10_000) as events:
        assert next(events)[1] == "reset"


def test_open_streams_do_not_delay_shutdown(server: Server) -> None:
    with listen(server) as events:
        start_scan(server)
        next(events)
        assert server.stop() < 6


def test_worker_is_restarted_if_it_dies(server: Server) -> None:
    children = f"/proc/{server.process.pid}/task/{server.process.pid}/children"
    # The supervisor thread is the parent, so look at every thread.
    pids: list[int] = []
    for tid in os.listdir(f"/proc/{server.process.pid}/task"):
        with open(children.replace(f"task/{server.process.pid}", f"task/{tid}")) as fh:
            pids += [int(p) for p in fh.read().split()]
    assert len(pids) == 1
    os.kill(pids[0], signal.SIGKILL)
    job = start_scan(server)
    deadline = time.monotonic() + 20
    while httpx.get(f"{server.url}/api/jobs/{job['id']}").json()["state"] != "done":
        assert time.monotonic() < deadline
        time.sleep(0.1)


def test_state_survives_a_full_restart(server: Server) -> None:
    job = start_scan(server)
    with listen(server, since=0) as events:
        until_done(events, job["id"])
    server.stop()
    server.start()
    assert httpx.get(f"{server.url}/api/jobs/{job['id']}").json()["state"] == "done"
    assert httpx.get(f"{server.url}/api/libraries").json()[0]["file_count"] == 3
