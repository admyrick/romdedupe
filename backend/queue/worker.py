"""The worker process: takes jobs from the queue and runs them, whoever is watching."""

from __future__ import annotations

import logging
import os
import signal
import sqlite3
import subprocess
import threading
import time
import traceback
from pathlib import Path
from typing import IO

from backend import settings
from backend.config import Config
from backend.core.errors import LibraryOffline, StopRequested, describe
from backend.db import connect, migrate, write_tx
from backend.logs import setup_logging
from backend.queue import states, store
from backend.queue.context import WorkerContext
from backend.queue.handlers import HANDLERS, params_of

log = logging.getLogger("romdedupe.worker")
POLL_SECONDS = 0.4
HEARTBEAT_SECONDS = 3.0
PRUNE_SECONDS = 600.0


class AlreadyRunning(RuntimeError):
    """Another worker holds the lock on this data folder."""


def lock_exclusive(path: Path) -> IO[str]:
    """Hold a lock for the life of the process, so two workers never share a queue."""
    handle = open(path, "a+", encoding="utf-8")  # noqa: SIM115 - held open on purpose
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)  # type: ignore[attr-defined]
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        raise AlreadyRunning("Another worker is already using this data folder") from exc
    return handle


def lower_priority(nice: int, ionice: str) -> None:
    """Give way to everything else on the machine. Threads started later inherit this."""
    if nice > 0 and hasattr(os, "nice"):
        try:
            os.nice(nice)
        except OSError as exc:
            log.warning("Could not lower CPU priority: %s", exc)
    name, _, level = ionice.partition(":")
    klass = {"idle": "3", "best-effort": "2"}.get(name)
    if klass:
        command = ["ionice", "-c", klass]
        if klass == "2":
            command += ["-n", level or "7"]
        try:
            subprocess.run([*command, "-p", str(os.getpid())], check=True, capture_output=True)
        except (OSError, subprocess.CalledProcessError):
            log.info("ionice is not available, so disk priority is unchanged")


class Running:
    """A job in progress on its own thread."""

    def __init__(self, config: Config, row: sqlite3.Row) -> None:
        self.job_id: int = row["id"]
        self.library_id: int | None = row["library_id"]
        self.stop = threading.Event()
        self._config = config
        self._row = row
        self.thread = threading.Thread(target=self._run, name=f"job-{self.job_id}", daemon=True)
        self.thread.start()

    def _run(self) -> None:
        ctx = WorkerContext(self._config.db_path, self._row, self.stop)
        try:
            state, error, result = self._execute(ctx)
            ctx.flush()
            self._finish(ctx.conn, state, error, result)
        except Exception:
            # Couldn't even record the outcome. The next start recovers it as "resuming".
            log.exception("Job %s could not be finalised", self.job_id)
        finally:
            ctx.close()

    def _execute(self, ctx: WorkerContext) -> tuple[str | None, str | None, dict | None]:
        try:
            handler = HANDLERS[self._row["type"]]
            return states.DONE, None, handler(ctx, params_of(self._row["params"]), self.library_id)
        except StopRequested:
            return None, None, None
        except (LibraryOffline, LookupError) as exc:
            ctx.log(describe(exc), "error")
            return states.FAILED, describe(exc), None
        except Exception as exc:
            log.exception("Job %s failed", self.job_id)
            ctx.log(traceback.format_exc(limit=-4), "error")
            return states.FAILED, f"{type(exc).__name__}: {describe(exc)}", None

    def _finish(
        self, conn: sqlite3.Connection, state: str | None, error: str | None, result: dict | None
    ) -> None:
        with write_tx(conn):
            if state is None:
                # Stopped at a safe point. The job's state says who asked for it.
                now = store.get_row(conn, self.job_id)["state"]
                state = {states.PAUSING: states.PAUSED, states.CANCELLING: states.CANCELLED}.get(
                    now, states.RESUMING
                )
            message = {
                states.DONE: "Finished",
                states.FAILED: f"Failed: {error}",
                states.PAUSED: "Paused",
                states.CANCELLED: "Cancelled",
                states.RESUMING: "Stopped for a restart; will continue",
            }[state]
            store.add_log(conn, self.job_id, "error" if state == states.FAILED else "info", message)
            store.trim_logs(conn, self.job_id)
            store.worker_move(conn, self.job_id, state, error=error, result=result)


class Worker:
    """Polls for work, starts jobs up to the limit, and relays pause and cancel requests."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.conn = connect(config.db_path)
        self.running: dict[int, Running] = {}
        self.shutdown = threading.Event()
        self._version = -1
        self._beat = 0.0
        self._pruned = 0.0

    def start(self) -> None:
        """Recover interrupted jobs. The caller must hold the worker lock."""
        with write_tx(self.conn):
            for job_id in store.recover(self.conn):
                log.info("Recovered job %s", job_id)

    def tick(self) -> None:
        """One pass of the main loop."""
        self._heartbeat()
        finished = [j for j in self.running.values() if not j.thread.is_alive()]
        for job in finished:
            del self.running[job.job_id]
            self._bury(job.job_id)
        # Changes made by other connections bump data_version. Checking it costs no disk access.
        version = self.conn.execute("PRAGMA data_version").fetchone()[0]
        if version == self._version and not finished:
            return
        self._version = version
        self._relay_stops()
        self._start_jobs()
        if time.monotonic() - self._pruned > PRUNE_SECONDS:
            self._pruned = time.monotonic()
            with write_tx(self.conn):
                store.prune(self.conn)

    def _bury(self, job_id: int) -> None:
        """Fail a job whose thread ended without recording why, such as on a full disk."""
        with write_tx(self.conn):
            row = self.conn.execute("SELECT state FROM jobs WHERE id=?", (job_id,)).fetchone()
            if row and row["state"] in states.ON_WORKER_START:
                message = "Stopped unexpectedly. Check the container log and free disk space."
                store.worker_move(self.conn, job_id, states.FAILED, error=message)

    def _relay_stops(self) -> None:
        for row in self.conn.execute(
            "SELECT id FROM jobs WHERE state IN ('pausing','cancelling')"
        ).fetchall():
            if job := self.running.get(row["id"]):
                job.stop.set()

    def _start_jobs(self) -> None:
        limit = settings.load(self.conn).max_concurrent_jobs
        while len(self.running) < limit and not self.shutdown.is_set():
            waiting = self.conn.execute(
                "SELECT 1 FROM jobs WHERE state IN ('queued','resuming') LIMIT 1"
            ).fetchone()
            if not waiting:
                return
            busy = {j.library_id for j in self.running.values() if j.library_id is not None}
            with write_tx(self.conn):
                row = store.claim_next(self.conn, busy)
            if row is None:
                return
            log.info("Starting job %s: %s", row["id"], row["title"])
            self.running[row["id"]] = Running(self.config, row)

    def _heartbeat(self) -> None:
        if time.monotonic() - self._beat >= HEARTBEAT_SECONDS:
            self._beat = time.monotonic()
            self.config.heartbeat_path.touch()

    def run_forever(self) -> None:
        while not self.shutdown.is_set():
            try:
                self.tick()
            except sqlite3.OperationalError as exc:
                log.warning("Database is busy, trying again: %s", exc)
            self.shutdown.wait(POLL_SECONDS)
        self.stop_all()

    def stop_all(self) -> None:
        """Stop every job at a safe point and leave it ready to continue."""
        for job in self.running.values():
            job.stop.set()
        for job in self.running.values():
            job.thread.join(timeout=20)


def main() -> None:
    """Entry point of the worker process."""
    config = Config.from_env()
    setup_logging(config.log_level)
    config.ensure_dirs()
    migrate(config.db_path)
    lock = lock_exclusive(config.data_dir / "worker.lock")
    lower_priority(config.nice, config.ionice)
    worker = Worker(config)
    worker.start()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: worker.shutdown.set())
    log.info("Worker ready")
    worker.run_forever()
    lock.close()


if __name__ == "__main__":
    main()
