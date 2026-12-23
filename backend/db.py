"""SQLite access: connections, write transactions and migrations."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

MIGRATIONS = Path(__file__).resolve().parent / "migrations"
BUSY_TIMEOUT_MS = 20_000


def connect(path: Path | str) -> sqlite3.Connection:
    """Open a connection with the pragmas every process relies on.

    ``check_same_thread`` is off because FastAPI may open and close a request's
    connection on different threads. A connection is still used by one thread at a time.
    """
    conn = sqlite3.connect(
        path, timeout=BUSY_TIMEOUT_MS / 1000, isolation_level=None, check_same_thread=False
    )
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.execute("PRAGMA cache_size=-16000")  # 16 MB
    return conn


@contextmanager
def write_tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Run a block in one write transaction.

    ``BEGIN IMMEDIATE`` takes the write lock up front. A transaction that starts with a
    read and upgrades later can fail with SQLITE_BUSY whatever the timeout.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def _statements(script: str) -> Iterator[str]:
    buffer = ""
    for line in script.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            yield buffer
            buffer = ""
    if buffer.strip():
        yield buffer


def migrate(path: Path | str) -> int:
    """Apply pending migrations, each in its own transaction. Returns the schema version."""
    conn = connect(path)
    try:
        mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        if mode != "wal":
            raise RuntimeError(
                f"SQLite could not enable WAL mode for {path} (got {mode!r}). The data folder "
                "must be on a local disk, not a network share."
            )
        for file in sorted(MIGRATIONS.glob("[0-9]*.sql")):
            number = int(file.name.split("_", 1)[0])
            with write_tx(conn):
                # Read inside the lock, so two processes starting together cannot both apply it.
                if conn.execute("PRAGMA user_version").fetchone()[0] >= number:
                    continue
                for statement in _statements(file.read_text(encoding="utf-8")):
                    conn.execute(statement)
                conn.execute(f"PRAGMA user_version={number}")
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()
