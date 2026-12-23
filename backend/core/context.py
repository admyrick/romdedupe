"""What the scanning code needs from whoever runs it."""

from __future__ import annotations

import sqlite3
from contextlib import AbstractContextManager
from typing import Any, Protocol


class JobContext(Protocol):
    """Implemented by the queue worker, and by a small fake in the tests."""

    job_id: int
    checkpoint: dict[str, Any]
    """Survives restarts. Saved in the same transaction as the work it describes."""

    def tx(self) -> AbstractContextManager[sqlite3.Connection]:
        """Open a write transaction that also saves the checkpoint and pending log lines."""

    @property
    def conn(self) -> sqlite3.Connection: ...

    def check(self) -> None:
        """Raise ``StopRequested`` if the job should stop. Cheap, and safe from any thread."""

    def log(self, message: str, level: str = "info") -> None: ...

    def progress(self, **fields: Any) -> None:
        """Update progress. Publishing is throttled, so call this as often as is handy."""

    def fail_item(self, ref: str, error: str, file_id: int | None, retryable: bool) -> None: ...

    def resolve_failures(self, file_id: int) -> None:
        """Take a file that now reads fine off every job's failed list."""
