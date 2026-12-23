"""Jobs: create, control, reorder, and read their logs and failed items."""

from __future__ import annotations

import sqlite3
import time
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from backend.api.deps import Conn, MutationDep
from backend.queue import states, store

router = APIRouter(tags=["jobs"])
Action = Literal["pause", "resume", "cancel", "retry"]


class NewJob(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["scan"]
    library_ids: Annotated[list[int], Field(max_length=500)] = Field(
        default=[], description="Empty means every library"
    )
    full: bool = Field(False, description="Hash everything again, not just changed files")
    accept_empty: bool = Field(
        False, description="Treat an empty folder as emptied, not as an unplugged drive"
    )
    priority: Annotated[int, Field(ge=-1, le=1)] = 0


class Move(BaseModel):
    model_config = ConfigDict(extra="forbid")

    before_id: int | None = None
    after_id: int | None = None


class JobChanges(BaseModel):
    model_config = ConfigDict(extra="forbid")

    priority: Annotated[int, Field(ge=-1, le=1)]


class RetryItems(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_ids: Annotated[list[int], Field(max_length=5000)] = Field(
        default=[], description="Empty means every file that can be retried"
    )


def queue_scans(
    conn: sqlite3.Connection,
    library_ids: list[int],
    *,
    full: bool = False,
    accept_empty: bool = False,
    priority: int = 0,
) -> dict[str, Any]:
    """Queue one scan per library, tied together by a run id.

    A library that is already being scanned is reported under ``already_active``, not
    queued twice.
    """
    marks = ",".join("?" * len(library_ids))
    where = f"AND id IN ({marks})" if library_ids else ""
    rows = conn.execute(
        f"SELECT id, name FROM libraries WHERE removed_at IS NULL {where} "
        "ORDER BY name COLLATE NOCASE, id",
        library_ids,
    ).fetchall()
    if gone := set(library_ids) - {r["id"] for r in rows}:
        raise HTTPException(404, f"Library {min(gone)} no longer exists")
    if not rows:
        raise HTTPException(400, "Add a library before scanning")
    run_id = store.new_run_id()
    jobs, active = [], []
    for row in rows:
        if running := store.active_for_library(conn, row["id"]):
            active.append(running)
            continue
        jobs.append(
            store.create(
                conn,
                "scan",
                f"{'Full scan' if full else 'Scan'} of {row['name']}",
                {"full": full, "accept_empty": accept_empty},
                library_id=row["id"],
                priority=priority,
                run_id=run_id,
            )
        )
    return {"run_id": run_id if jobs else None, "jobs": jobs, "already_active": active}


@router.get("/jobs")
def list_jobs(
    conn: Conn,
    run_id: str | None = None,
    include_hidden: bool = False,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
    before: Annotated[int | None, Query(description="Page back from this job id")] = None,
) -> dict[str, Any]:
    """Unfinished jobs in the order they will run, then finished ones, newest first."""
    where, args = [], []
    if run_id:
        where.append("run_id=?")
        args.append(run_id)
    elif not include_hidden:
        where.append("hidden=0")
    base = " AND ".join(where) or "1"
    finished = ",".join(f"'{s}'" for s in sorted(states.FINISHED))
    # One read transaction, so last_event_id matches the rows.
    conn.execute("BEGIN")
    last = store.last_event_id(conn)
    active = conn.execute(
        f"SELECT * FROM jobs WHERE {base} AND state NOT IN ({finished}) "
        "ORDER BY running_since IS NULL, priority DESC, position, id",
        args,
    ).fetchall()
    done = conn.execute(
        f"SELECT * FROM jobs WHERE {base} AND state IN ({finished}) AND id<? "
        "ORDER BY id DESC LIMIT ?",
        [*args, before or 2**62, limit + 1],
    ).fetchall()
    conn.execute("COMMIT")
    return {
        "last_event_id": last,
        "server_time": time.time(),
        "jobs": [store.to_dict(r) for r in (*active, *done[:limit])],
        "more": len(done) > limit,
    }


@router.post("/jobs", status_code=202)
def create_job(body: NewJob, mutation: MutationDep) -> JSONResponse:
    """Queue work and return at once. The worker runs it whether or not a browser is open."""

    def change(conn: sqlite3.Connection) -> dict[str, Any]:
        return queue_scans(
            conn,
            body.library_ids,
            full=body.full,
            accept_empty=body.accept_empty,
            priority=body.priority,
        )

    return mutation.run(change, body, status=202)


@router.post("/jobs/clear-finished")
def clear_finished(mutation: MutationDep) -> JSONResponse:
    """Hide completed and cancelled jobs. Failed ones stay until dismissed."""
    return mutation.run(lambda conn: {"hidden": store.hide_finished(conn)})


@router.get("/jobs/{job_id}")
def get_job(job_id: int, conn: Conn) -> dict[str, Any]:
    """One job."""
    return store.get(conn, job_id)


@router.patch("/jobs/{job_id}")
def change_priority(job_id: int, body: JobChanges, mutation: MutationDep) -> JSONResponse:
    """Set priority: 1 high, 0 normal, -1 low."""
    return mutation.run(lambda conn: store.set_priority(conn, job_id, body.priority), body)


@router.post("/jobs/{job_id}/move")
def move_job(job_id: int, body: Move, mutation: MutationDep) -> JSONResponse:
    """Place a waiting job before or after another one."""
    return mutation.run(
        lambda conn: store.move(conn, job_id, before_id=body.before_id, after_id=body.after_id),
        body,
    )


@router.post("/jobs/{job_id}/dismiss")
def dismiss(job_id: int, mutation: MutationDep) -> JSONResponse:
    """Hide one finished job, including a failed one."""

    def change(conn: sqlite3.Connection) -> dict[str, Any]:
        if store.get_row(conn, job_id)["state"] not in states.FINISHED:
            raise states.NotAllowed("This job hasn't finished yet")
        return {"hidden": store.hide(conn, [job_id])}

    return mutation.run(change)


@router.post("/jobs/{job_id}/retry-items", status_code=202)
def retry_items(job_id: int, body: RetryItems, mutation: MutationDep) -> JSONResponse:
    """Queue a new job for files that failed in this one."""

    def change(conn: sqlite3.Connection) -> dict[str, Any]:
        source = store.get_row(conn, job_id)
        library_id = source["library_id"]
        if library_id is None:
            raise HTTPException(409, "The library this job used has been removed")
        if busy := store.active_for_library(conn, library_id):
            raise HTTPException(409, f"Wait for job {busy['id']}; it is using this library")
        name = conn.execute("SELECT name FROM libraries WHERE id=?", (library_id,)).fetchone()[0]
        job = store.create(
            conn,
            "retry",
            f"Retry failed files in {name}",
            {"source_job": job_id},
            library_id=library_id,
        )
        marks = ",".join("?" * len(body.item_ids))
        chosen = f"AND i.id IN ({marks})" if body.item_ids else ""
        count = conn.execute(
            "INSERT INTO job_targets(job_id, file_id) SELECT ?, i.file_id FROM job_items i "
            "JOIN files f ON f.id=i.file_id WHERE i.job_id=? AND i.resolved=0 AND i.retryable=1 "
            f"{chosen} GROUP BY i.file_id",
            [job["id"], job_id, *body.item_ids],
        ).rowcount
        if not count:
            raise HTTPException(409, "None of these can be retried")
        conn.execute(
            "UPDATE files SET hash_state='pending', quick_sig=NULL "
            "WHERE id IN (SELECT file_id FROM job_targets WHERE job_id=?)",
            (job["id"],),
        )
        return {"job": job, "files": count}

    return mutation.run(change, body, status=202)


@router.post("/jobs/{job_id}/{action}")
def act_on_job(job_id: int, action: Action, mutation: MutationDep) -> JSONResponse:
    """Pause, resume, cancel or retry.

    A running job answers ``pausing`` or ``cancelling`` first, and changes to ``paused`` or
    ``cancelled`` once the worker has stopped at a safe point.
    """
    return mutation.run(lambda conn: store.user_action(conn, job_id, action))


@router.get("/jobs/{job_id}/logs")
def job_logs(
    job_id: int,
    conn: Conn,
    before: int | None = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
) -> dict[str, Any]:
    """Log lines, oldest first. Page back with ``before``."""
    store.get_row(conn, job_id)
    rows = conn.execute(
        "SELECT id, job_id, ts, level, message FROM job_logs WHERE job_id=? AND id<? "
        "ORDER BY id DESC LIMIT ?",
        (job_id, before or 2**62, limit + 1),
    ).fetchall()
    return {"lines": [dict(r) for r in reversed(rows[:limit])], "more": len(rows) > limit}


@router.get("/jobs/{job_id}/items")
def job_items(
    job_id: int,
    conn: Conn,
    after: int = 0,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
) -> dict[str, Any]:
    """Files and folders that failed and haven't been fixed by a later retry."""
    store.get_row(conn, job_id)
    rows = conn.execute(
        "SELECT id, ref, error, retryable AND file_id IS NOT NULL AS retryable, created_at "
        "FROM job_items WHERE job_id=? AND resolved=0 AND id>? ORDER BY id LIMIT ?",
        (job_id, after, limit + 1),
    ).fetchall()
    return {
        "items": [{**dict(r), "retryable": bool(r["retryable"])} for r in rows[:limit]],
        "more": len(rows) > limit,
    }
