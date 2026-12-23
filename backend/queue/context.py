"""The worker's side of :class:`backend.core.context.JobContext`."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from backend.core.errors import StopRequested
from backend.db import connect, write_tx
from backend.queue import store

PUBLISH_SECONDS = 1.0


class _Rate:
    """Smoothed rate that settles in about ten seconds and ignores time spent paused."""

    def __init__(self) -> None:
        self._last: tuple[float, float] | None = None
        self.value: float | None = None

    def update(self, amount: float) -> None:
        now = time.monotonic()
        if self._last is None or amount < self._last[1]:
            self._last = (now, amount)
            return
        elapsed = now - self._last[0]
        if elapsed < 0.5:
            return
        current = (amount - self._last[1]) / elapsed
        weight = min(1.0, elapsed / 10)
        self.value = current if self.value is None else self.value * (1 - weight) + current * weight
        self._last = (now, amount)


class WorkerContext:
    """Buffers progress and log lines, and saves them about once a second."""

    def __init__(self, db_path: Path, job: sqlite3.Row, stop: threading.Event) -> None:
        self.job_id: int = job["id"]
        self.checkpoint: dict[str, Any] = json.loads(job["checkpoint"])
        self._conn = connect(db_path)
        self._stop = stop
        self._progress: dict[str, Any] = {}
        self._dirty = False
        self._published = 0.0
        self._logs: list[tuple[str, str]] = []
        self._items: list[tuple[str, str, int | None, bool]] = []
        self._resolved: list[int] = []
        self._files = _Rate()
        self._bytes = _Rate()

    @property
    def conn(self) -> sqlite3.Connection:
        return self._conn

    def close(self) -> None:
        self._conn.close()

    def check(self) -> None:
        if self._stop.is_set():
            raise StopRequested

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with write_tx(self._conn) as conn:
            yield conn
            self._write_pending(conn)
            conn.execute(
                "UPDATE jobs SET checkpoint=? WHERE id=?",
                (json.dumps(self.checkpoint), self.job_id),
            )

    def _write_pending(self, conn: sqlite3.Connection) -> None:
        for level, message in self._logs:
            store.add_log(conn, self.job_id, level, message)
        for ref, error, file_id, retryable in self._items:
            store.add_item(conn, self.job_id, ref, error, file_id, retryable)
        store.resolve_items(conn, self._resolved)
        self._logs.clear()
        self._items.clear()
        self._resolved.clear()

    def log(self, message: str, level: str = "info") -> None:
        self._logs.append((level, message))

    def fail_item(self, ref: str, error: str, file_id: int | None, retryable: bool) -> None:
        self._items.append((ref, error, file_id, retryable))

    def resolve_failures(self, file_id: int) -> None:
        self._resolved.append(file_id)

    def progress(self, **fields: Any) -> None:
        new_phase = fields.get("phase") != self._progress.get("phase")
        self._progress = fields if new_phase else {**self._progress, **fields}
        if new_phase:
            self._files, self._bytes = _Rate(), _Rate()
        self._files.update(fields.get("done", fields.get("found", 0)) or 0)
        self._bytes.update(fields.get("bytes_done", 0) or 0)
        self._dirty = True
        if new_phase or time.monotonic() - self._published >= PUBLISH_SECONDS:
            self.flush()

    def _eta(self) -> float | None:
        p = self._progress
        # Bytes predict better than file counts when cartridges and discs are mixed.
        for rate, done, total in (
            (self._bytes.value, p.get("bytes_done"), p.get("bytes_total")),
            (self._files.value, p.get("done"), p.get("total")),
        ):
            if rate and done is not None and total:
                return round(max(0, total - done) / rate, 1)
        return None

    def flush(self) -> None:
        """Save buffered progress and log lines now."""
        if not (self._dirty or self._logs or self._items):
            return
        self._published = time.monotonic()
        snapshot = {
            **self._progress,
            "files_per_sec": round(self._files.value, 1) if self._files.value else None,
            "bytes_per_sec": round(self._bytes.value) if self._bytes.value else None,
            "eta": self._eta(),
        }
        with write_tx(self._conn) as conn:
            self._write_pending(conn)
            if self._dirty:
                conn.execute(
                    "UPDATE jobs SET progress=? WHERE id=?", (json.dumps(snapshot), self.job_id)
                )
                failed = store.get_row(conn, self.job_id)["failed_items"]
                store.emit(
                    conn,
                    "progress",
                    {"id": self.job_id, "progress": snapshot, "failed_items": failed},
                    self.job_id,
                )
        self._dirty = False
