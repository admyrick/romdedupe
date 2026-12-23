"""Shared helpers. ``Farm`` builds a small world: ROM folders, a database and a worker."""

from __future__ import annotations

import json
import os
import socket
import sqlite3
import struct
import subprocess
import sys
import time
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from backend.api.jobs import queue_scans
from backend.config import Config
from backend.db import connect, migrate, write_tx
from backend.queue import states, store
from backend.queue.worker import Worker


def nes_rom(body: bytes = b"\x01" * 16384) -> bytes:
    return b"NES\x1a" + bytes([1, 0]) + bytes(10) + body


def chd_v5(sha1: bytes, raw: bytes, logical: int = 1_000_000) -> bytes:
    return (
        b"MComprHD"
        + struct.pack(">II", 124, 5)
        + bytes(16)
        + struct.pack(">QQQII", logical, 124, 0, 19584, 2448)
        + raw
        + sha1
        + bytes(20)
    )


class Farm:
    def __init__(self, tmp: Path) -> None:
        self.roms = tmp / "roms"
        self.roms.mkdir()
        self.config = Config(
            data_dir=tmp / "data",
            config_dir=tmp / "config",
            roots=(self.roms,),
            runtime_dir=tmp / "run",
            nice=0,
        )
        self.config.ensure_dirs()
        migrate(self.config.db_path)
        self.conn = connect(self.config.db_path)
        self.worker = Worker(self.config)

    def write(self, rel: str, data: bytes = b"x") -> Path:
        path = self.roms / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def zip(self, rel: str, members: dict[str, bytes]) -> Path:
        path = self.roms / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, data in members.items():
                archive.writestr(name, data)
        return path

    def library(self, rel: str = "", **columns: Any) -> int:
        path = self.roms / rel if rel else self.roms
        path.mkdir(parents=True, exist_ok=True)
        with write_tx(self.conn):
            library_id = self.conn.execute(
                "INSERT INTO libraries(name, path, created_at) VALUES(?,?,?)",
                (rel or "roms", str(path.resolve()), time.time()),
            ).lastrowid
            for key, value in columns.items():
                value = json.dumps(value) if isinstance(value, list) else value
                self.conn.execute(f"UPDATE libraries SET {key}=? WHERE id=?", (value, library_id))
        assert library_id
        return library_id

    def queue_scan(self, library_id: int, **options: Any) -> int:
        with write_tx(self.conn):
            return queue_scans(self.conn, [library_id], **options)["jobs"][0]["id"]

    def drive(
        self, job_id: int, until: frozenset[str] = states.FINISHED, timeout: float = 30
    ) -> dict:
        """Run the worker loop until a job reaches one of the given states."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.worker.tick()
            job = store.get(self.conn, job_id)
            if job["state"] in until:
                return job
            time.sleep(0.01)
        raise AssertionError(f"Job {job_id} is stuck: {store.get(self.conn, job_id)}")

    def scan(self, library_id: int, **options: Any) -> dict:
        job = self.drive(self.queue_scan(library_id, **options))
        assert job["state"] == "done", job
        return job["result"]

    def file(self, rel: str) -> sqlite3.Row:
        row = self.conn.execute("SELECT * FROM files WHERE rel_path=?", (rel,)).fetchone()
        assert row is not None, f"{rel} is not in the database"
        return row

    def hashes(self, rel: str) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM hashes WHERE file_id=? ORDER BY member", (self.file(rel)["id"],)
        ).fetchall()

    def close(self) -> None:
        self.worker.stop_all()
        self.worker.conn.close()
        self.conn.close()


@pytest.fixture
def farm(tmp_path: Path) -> Iterator[Farm]:
    world = Farm(tmp_path)
    yield world
    world.close()


class Server:
    """The whole app, started the way the container starts it."""

    def __init__(self, tmp: Path, **env: str) -> None:
        self.roms = tmp / "roms"
        self.roms.mkdir(exist_ok=True)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.db_path = tmp / "data" / "romdedupe.db"
        self._env = {
            **os.environ,
            "ROMDEDUPE_DATA_DIR": str(tmp / "data"),
            "ROMDEDUPE_CONFIG_DIR": str(tmp / "config"),
            "ROMDEDUPE_RUNTIME_DIR": str(tmp / "run"),
            "ROMDEDUPE_ROOTS": str(self.roms),
            "ROMDEDUPE_HOST": "127.0.0.1",
            "ROMDEDUPE_PORT": str(self.port),
            "ROMDEDUPE_NICE": "0",
            **env,
        }
        self.log = tmp / "server.log"
        self.start()

    def start(self) -> None:
        with open(self.log, "ab") as out:
            self.process = subprocess.Popen(
                [sys.executable, "-m", "backend.main"], env=self._env, stdout=out, stderr=out
            )
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                if httpx.get(f"{self.url}/api/health").status_code == 200:
                    return
            except httpx.TransportError:
                pass
            time.sleep(0.1)
        raise AssertionError(self.log.read_text())

    def stop(self) -> float:
        began = time.monotonic()
        self.process.terminate()
        self.process.wait(30)
        return time.monotonic() - began


@pytest.fixture
def server(tmp_path: Path) -> Iterator[Server]:
    running = Server(tmp_path)
    yield running
    running.stop()
