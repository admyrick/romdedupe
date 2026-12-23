"""One function per job type. Each may be called again after a pause or a crash."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from backend import settings
from backend.core.context import JobContext
from backend.core.scanner import ScanOptions, run_retry, run_scan

Handler = Callable[[JobContext, dict[str, Any], int | None], dict[str, Any]]
PURGE_CHUNK = 1000


def _options(ctx: JobContext, params: dict[str, Any]) -> ScanOptions:
    current = settings.load(ctx.conn)
    return ScanOptions(
        extensions=frozenset(current.extensions),
        hash_threads=current.hash_threads,
        trust_quick_check=current.trust_quick_check,
        full=bool(params.get("full")),
        accept_empty=bool(params.get("accept_empty")),
    )


def scan(ctx: JobContext, params: dict[str, Any], library_id: int | None) -> dict[str, Any]:
    """Scan one library."""
    if library_id is None:
        raise LookupError("This library has been removed")
    return run_scan(ctx, library_id, _options(ctx, params))


def retry(ctx: JobContext, params: dict[str, Any], library_id: int | None) -> dict[str, Any]:
    """Hash files that failed in an earlier job."""
    if library_id is None:
        raise LookupError("This library has been removed")
    return run_retry(ctx, library_id, _options(ctx, params))


def purge(ctx: JobContext, params: dict[str, Any], library_id: int | None) -> dict[str, Any]:
    """Forget a removed library in small steps. Never touches files on disk."""
    target = params["library_id"]
    total = ctx.conn.execute("SELECT COUNT(*) FROM files WHERE library_id=?", (target,)).fetchone()
    before = ctx.checkpoint.get("removed", 0)
    total_rows = before + total[0]
    while True:
        ctx.check()
        with ctx.tx() as conn:
            count = conn.execute(
                "DELETE FROM files WHERE id IN (SELECT id FROM files WHERE library_id=? LIMIT ?)",
                (target, PURGE_CHUNK),
            ).rowcount
            ctx.checkpoint["removed"] = ctx.checkpoint.get("removed", 0) + count
        ctx.progress(phase="purge", done=ctx.checkpoint["removed"], total=total_rows)
        if count < PURGE_CHUNK:
            break
    with ctx.tx() as conn:
        conn.execute("DELETE FROM libraries WHERE id=? AND removed_at IS NOT NULL", (target,))
    return {"outcome": "forgotten", "files": ctx.checkpoint["removed"]}


HANDLERS: dict[str, Handler] = {"scan": scan, "retry": retry, "purge": purge}


def params_of(raw: str) -> dict[str, Any]:
    return json.loads(raw)
