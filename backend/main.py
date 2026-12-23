"""Start the web server and keep the worker process running next to it."""

from __future__ import annotations

import logging
import subprocess
import sys
import threading
import time

import uvicorn

from backend.api.app import create_app
from backend.config import Config
from backend.db import migrate
from backend.logs import setup_logging

log = logging.getLogger("romdedupe")
WORKER_STOP_SECONDS = 25


class _WorkerSupervisor:
    """Restarts the worker if it dies. Interrupted jobs continue from their checkpoint."""

    def __init__(self) -> None:
        self._stopping = threading.Event()
        self._process: subprocess.Popen[bytes] | None = None
        self._thread = threading.Thread(target=self._run, name="worker-supervisor", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _run(self) -> None:
        delay = 1.0
        while not self._stopping.is_set():
            began = time.monotonic()
            self._process = subprocess.Popen([sys.executable, "-m", "backend.queue.worker"])
            code = self._process.wait()
            if self._stopping.is_set():
                return
            delay = 1.0 if time.monotonic() - began > 60 else min(delay * 2, 30)
            log.error("Worker stopped with code %s; restarting in %.0f s", code, delay)
            self._stopping.wait(delay)

    def stop(self) -> None:
        self._stopping.set()
        if self._process and self._process.poll() is None:
            self._process.terminate()
            try:
                self._process.wait(WORKER_STOP_SECONDS)
            except subprocess.TimeoutExpired:
                self._process.kill()


class _Server(uvicorn.Server):
    """Closes live-update streams first; otherwise open tabs would delay shutdown."""

    def handle_exit(self, sig: int, frame: object) -> None:
        broker = getattr(self.config.app.state, "broker", None)  # type: ignore[union-attr]
        if broker:
            broker.close_streams()
        super().handle_exit(sig, frame)  # type: ignore[arg-type]


def main() -> None:
    """Entry point of the container and of the ``romdedupe`` command."""
    config = Config.from_env()
    setup_logging(config.log_level)
    config.ensure_dirs()
    migrate(config.db_path)
    log.warning(
        "There is no login yet, so anyone who can reach port %s can use ROMDedupe. "
        "Keep it on your home network.",
        config.port,
    )
    supervisor = _WorkerSupervisor()
    supervisor.start()
    server = _Server(
        uvicorn.Config(
            create_app(config),
            host=config.host,
            port=config.port,
            log_config=None,
            timeout_graceful_shutdown=3,
        )
    )
    try:
        server.run()
    finally:
        supervisor.stop()


if __name__ == "__main__":
    main()
