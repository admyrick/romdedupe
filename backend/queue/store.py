"""Reading and writing jobs, their logs and failed items, and the live-update outbox.

Functions that write expect to be called inside :func:`backend.db.write_tx`, so a state
change and the event announcing it always commit together.
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from collections.abc import Iterable
from typing import Any

from backend.queue import states

EVENTS_KEPT = 5_000
LOG_LINES_KEPT = 5_000
IDEMPOTENCY_HOURS = 48


class JobNotFound(LookupError):
    """No job has this id."""


def _now() -> float:
    return time.time()


def to_dict(row: sqlite3.Row) -> dict[str, Any]:
    """Shape a job row the way the API and the live stream send it."""
    active = row["active_secs"]
    return {
        "id": row["id"],
        "rev": row["rev"],
        "type": row["type"],
        "title": row["title"],
        "state": row["state"],
        "priority": row["priority"],
        "position": row["position"],
        "run_id": row["run_id"],
        "library_id": row["library_id"],
        "progress": json.loads(row["progress"]),
        "result": json.loads(row["result"]) if row["result"] else None,
        "error": row["error"],
        "attempts": row["attempts"],
        "failed_items": row["failed_items"],
        "created_at": row["created_at"],
        "started_at": row["started_at"],
        "running_since": row["running_since"],
        "active_secs": active,
        "finished_at": row["finished_at"],
        "allowed_actions": states.allowed_actions(row["state"]),
    }


def get_row(conn: sqlite3.Connection, job_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if row is None:
        raise JobNotFound(f"There is no job {job_id}")
    return row


def get(conn: sqlite3.Connection, job_id: int) -> dict[str, Any]:
    return to_dict(get_row(conn, job_id))


# --------------------------------------------------------------------------- events


def emit(conn: sqlite3.Connection, kind: str, payload: dict[str, Any], job_id: int | None) -> None:
    """Add a message to the outbox that the API streams to browsers."""
    conn.execute(
        "INSERT INTO events(ts, type, job_id, payload) VALUES(?,?,?,?)",
        (_now(), kind, job_id, json.dumps(payload, separators=(",", ":"))),
    )


def emit_job(conn: sqlite3.Connection, job_id: int) -> dict[str, Any]:
    """Announce a changed job, and return it."""
    conn.execute("UPDATE jobs SET rev=rev+1 WHERE id=?", (job_id,))
    job = get(conn, job_id)
    emit(conn, "job", job, job_id)
    return job


def last_event_id(conn: sqlite3.Connection) -> int:
    """Highest event id ever issued, even after pruning."""
    row = conn.execute("SELECT seq FROM sqlite_sequence WHERE name='events'").fetchone()
    return int(row[0]) if row else 0


def prune(conn: sqlite3.Connection) -> None:
    """Drop old events and idempotency keys so the database stays small."""
    conn.execute("DELETE FROM events WHERE id <= ?", (last_event_id(conn) - EVENTS_KEPT,))
    conn.execute(
        "DELETE FROM idempotency_keys WHERE created_at < ?", (_now() - IDEMPOTENCY_HOURS * 3600,)
    )


# --------------------------------------------------------------------------- create


def new_run_id() -> str:
    return uuid.uuid4().hex[:12]


def create(
    conn: sqlite3.Connection,
    type_: str,
    title: str,
    params: dict[str, Any] | None = None,
    *,
    library_id: int | None = None,
    priority: int = 0,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Add a job to the end of its priority group."""
    tail = conn.execute(
        "SELECT IFNULL(MAX(position), 0) FROM jobs WHERE priority=?", (priority,)
    ).fetchone()[0]
    job_id = conn.execute(
        "INSERT INTO jobs(type, title, state, priority, position, run_id, library_id, params, "
        "created_at) VALUES(?,?,?,?,?,?,?,?,?)",
        (type_, title, states.QUEUED, priority, tail + 1, run_id, library_id,
         json.dumps(params or {}), _now()),
    ).lastrowid  # fmt: skip
    assert job_id is not None
    return emit_job(conn, job_id)


def active_for_library(
    conn: sqlite3.Connection, library_id: int, types: Iterable[str] = ("scan", "retry")
) -> dict[str, Any] | None:
    """Return the unfinished job working on a library, if any."""
    types, active = list(types), sorted(states.ACTIVE)
    row = conn.execute(
        f"SELECT * FROM jobs WHERE library_id=? AND type IN ({','.join('?' * len(types))}) "
        f"AND state IN ({','.join('?' * len(active))}) ORDER BY id LIMIT 1",
        (library_id, *types, *active),
    ).fetchone()
    return to_dict(row) if row else None


# --------------------------------------------------------------------------- state changes


def _enter(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    state: str,
    *,
    error: str | None = None,
    result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    now = _now()
    active = row["active_secs"]
    holds_worker = state in (states.RUNNING, states.PAUSING, states.CANCELLING)
    since = row["running_since"]
    if holds_worker:
        since = since or now
    elif since:
        active, since = active + max(0.0, now - since), None
    conn.execute(
        "UPDATE jobs SET state=?, active_secs=?, running_since=?, error=?, result=?, "
        "started_at=CASE WHEN ? THEN IFNULL(started_at, ?) ELSE started_at END, "
        "attempts=attempts+?, finished_at=? WHERE id=?",
        (
            state,
            active,
            since,
            error,
            json.dumps(result) if result is not None else None,
            state == states.RUNNING,
            now,
            int(state == states.RUNNING),
            now if state in states.FINISHED else None,
            row["id"],
        ),
    )
    return emit_job(conn, row["id"])


def user_action(conn: sqlite3.Connection, job_id: int, action: str) -> dict[str, Any]:
    """Apply pause, resume, cancel or retry, or raise :class:`states.NotAllowed`."""
    row = get_row(conn, job_id)
    target = states.USER_ACTIONS[row["state"]].get(action)
    if target is None:
        raise states.NotAllowed(f"Can't {action} a job that is {row['state']}")
    if action == "retry":
        if row["library_id"] and (busy := active_for_library(conn, row["library_id"])):
            raise states.NotAllowed(f"Job {busy['id']} is already working on this library")
        conn.execute("UPDATE jobs SET hidden=0 WHERE id=?", (job_id,))
        if target == states.QUEUED:
            # A cancelled job starts over; a failed one continues from its checkpoint.
            conn.execute(
                "UPDATE jobs SET checkpoint='{}', progress='{}', failed_items=0, active_secs=0, "
                "started_at=NULL WHERE id=?",
                (job_id,),
            )
            conn.execute("DELETE FROM job_items WHERE job_id=?", (job_id,))
            row = get_row(conn, job_id)
    add_log(conn, job_id, "info", f"{action.capitalize()} requested")
    return _enter(conn, row, target)


def worker_move(
    conn: sqlite3.Connection,
    job_id: int,
    state: str,
    *,
    error: str | None = None,
    result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Record a state change confirmed by the worker."""
    row = get_row(conn, job_id)
    if state not in states.WORKER_MOVES.get(row["state"], frozenset()):
        raise states.NotAllowed(f"Worker can't move job {job_id} from {row['state']} to {state}")
    return _enter(conn, row, state, error=error, result=result)


def claim_next(conn: sqlite3.Connection, busy_libraries: Iterable[int]) -> sqlite3.Row | None:
    """Take the next waiting job. Jobs that share a library never run at the same time."""
    busy = list(busy_libraries)
    row = conn.execute(
        "SELECT id FROM jobs WHERE state IN ('resuming','queued') "
        f"AND (library_id IS NULL OR library_id NOT IN ({','.join('?' * len(busy))})) "
        "ORDER BY state='resuming' DESC, priority DESC, position, id LIMIT 1",
        busy,
    ).fetchone()
    if row is None:
        return None
    worker_move(conn, row["id"], states.RUNNING)
    return get_row(conn, row["id"])


def recover(conn: sqlite3.Connection) -> list[int]:
    """Settle jobs left behind by a worker that stopped. Only call while holding its lock."""
    touched = []
    for old, new in states.ON_WORKER_START.items():
        for row in conn.execute("SELECT * FROM jobs WHERE state=?", (old,)).fetchall():
            # Time between the crash and now was not spent working.
            conn.execute("UPDATE jobs SET running_since=NULL WHERE id=?", (row["id"],))
            note = (
                "Continuing after a restart" if new == states.RESUMING else "Stopped by a restart"
            )
            add_log(conn, row["id"], "warning", note)
            _enter(conn, get_row(conn, row["id"]), new)
            touched.append(row["id"])
    return touched


def move(
    conn: sqlite3.Connection, job_id: int, *, before_id: int | None, after_id: int | None
) -> dict[str, Any]:
    """Drop a waiting job between two others. It takes on its neighbour's priority."""
    row = get_row(conn, job_id)
    if row["state"] in states.FINISHED:
        raise states.NotAllowed("A finished job can't be reordered")
    anchor_id = after_id if after_id is not None else before_id
    if anchor_id is None or job_id in (before_id, after_id):
        raise ValueError("Give another job to place this one before or after")
    anchor = get_row(conn, anchor_id)
    priority, at = anchor["priority"], anchor["position"]
    if after_id is not None:
        edge = conn.execute(
            "SELECT MIN(position) FROM jobs WHERE priority=? AND position>? AND id<>?",
            (priority, at, job_id),
        ).fetchone()[0]
        position = at + 1 if edge is None else (at + edge) / 2
    else:
        edge = conn.execute(
            "SELECT MAX(position) FROM jobs WHERE priority=? AND position<? AND id<>?",
            (priority, at, job_id),
        ).fetchone()[0]
        position = at - 1 if edge is None else (at + edge) / 2
    if position in (at, edge):
        _renumber(conn, priority)  # halving ran out of precision
        return move(conn, job_id, before_id=before_id, after_id=after_id)
    conn.execute("UPDATE jobs SET priority=?, position=? WHERE id=?", (priority, position, job_id))
    return emit_job(conn, job_id)


def _renumber(conn: sqlite3.Connection, priority: int) -> None:
    ids = conn.execute(
        "SELECT id FROM jobs WHERE priority=? ORDER BY position, id", (priority,)
    ).fetchall()
    conn.executemany(
        "UPDATE jobs SET position=? WHERE id=?", [(i + 1, r["id"]) for i, r in enumerate(ids)]
    )


def set_priority(conn: sqlite3.Connection, job_id: int, priority: int) -> dict[str, Any]:
    """Change priority; the job goes to the end of its new group."""
    row = get_row(conn, job_id)
    if row["state"] in states.FINISHED:
        raise states.NotAllowed("A finished job can't be reprioritised")
    if row["priority"] != priority:
        tail = conn.execute(
            "SELECT IFNULL(MAX(position), 0) FROM jobs WHERE priority=?", (priority,)
        ).fetchone()[0]
        conn.execute(
            "UPDATE jobs SET priority=?, position=? WHERE id=?", (priority, tail + 1, job_id)
        )
    return emit_job(conn, job_id)


def hide_finished(conn: sqlite3.Connection) -> list[int]:
    """Hide completed and cancelled jobs. Failed jobs stay until dismissed one by one."""
    ids = [
        r["id"]
        for r in conn.execute(
            "SELECT id FROM jobs WHERE hidden=0 AND state IN ('done','cancelled')"
        ).fetchall()
    ]
    return hide(conn, ids)


def hide(conn: sqlite3.Connection, ids: list[int]) -> list[int]:
    conn.executemany("UPDATE jobs SET hidden=1 WHERE id=?", [(i,) for i in ids])
    if ids:
        emit(conn, "jobs_hidden", {"ids": ids}, None)
    return ids


# --------------------------------------------------------------------------- logs and items


def add_log(conn: sqlite3.Connection, job_id: int, level: str, message: str) -> None:
    ts = _now()
    log_id = conn.execute(
        "INSERT INTO job_logs(job_id, ts, level, message) VALUES(?,?,?,?)",
        (job_id, ts, level, message),
    ).lastrowid
    line = {"id": log_id, "job_id": job_id, "ts": ts, "level": level, "message": message}
    emit(conn, "log", line, job_id)


def add_item(
    conn: sqlite3.Connection,
    job_id: int,
    ref: str,
    error: str,
    file_id: int | None,
    retryable: bool,
) -> None:
    """Record one file or folder that failed. Failing twice in a job updates the same line."""
    conn.execute(
        "INSERT INTO job_items(job_id, file_id, ref, error, retryable, created_at) "
        "VALUES(?,?,?,?,?,?) ON CONFLICT(job_id, ref) DO UPDATE SET "
        "error=excluded.error, retryable=excluded.retryable, resolved=0",
        (job_id, file_id, ref, error, int(retryable), _now()),
    )
    count_failed(conn, job_id)


def count_failed(conn: sqlite3.Connection, job_id: int) -> None:
    """Refresh a job's number of unresolved failures."""
    conn.execute(
        "UPDATE jobs SET failed_items=(SELECT COUNT(*) FROM job_items "
        "WHERE job_id=? AND resolved=0) WHERE id=?",
        (job_id, job_id),
    )


def resolve_items(conn: sqlite3.Connection, file_ids: list[int]) -> None:
    """Mark failures of these files as fixed, and announce the jobs that listed them."""
    jobs: set[int] = set()
    for file_id in file_ids:
        rows = conn.execute(
            "UPDATE job_items SET resolved=1 WHERE file_id=? AND resolved=0 RETURNING job_id",
            (file_id,),
        ).fetchall()
        jobs.update(r["job_id"] for r in rows)
    for job_id in jobs:
        count_failed(conn, job_id)
        emit_job(conn, job_id)


def trim_logs(conn: sqlite3.Connection, job_id: int) -> None:
    conn.execute(
        "DELETE FROM job_logs WHERE job_id=? AND id <= IFNULL((SELECT id FROM job_logs "
        "WHERE job_id=? ORDER BY id DESC LIMIT 1 OFFSET ?), 0)",
        (job_id, job_id, LOG_LINES_KEPT),
    )
