"""Folder browser and libraries."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.api.deps import ConfigDep, Conn, MutationDep
from backend.api.jobs import queue_scans
from backend.core import storage, systems
from backend.core.paths import PathNotAllowed, is_system_junk, overlaps, resolve_inside, same_place
from backend.queue import store

router = APIRouter(tags=["libraries"])
MAX_FOLDERS = 2000
Patterns = Annotated[list[Annotated[str, Field(max_length=300)]], Field(max_length=200)]


def _check_system(value: str | None) -> str | None:
    if value is not None and value not in systems.BY_KEY:
        raise ValueError(f"Unknown system: {value}")
    return value


class NewLibrary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    name: str | None = Field(None, max_length=120, description="Defaults to the folder name")
    system: str | None = Field(None, description="Leave empty to detect per folder")
    include_patterns: Patterns = []
    exclude_patterns: Patterns = []

    _system = field_validator("system")(_check_system)


class NewLibraries(BaseModel):
    model_config = ConfigDict(extra="forbid")

    libraries: Annotated[list[NewLibrary], Field(min_length=1, max_length=200)]
    scan: bool = Field(False, description="Queue a scan of each new library")


class LibraryChanges(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(None, min_length=1, max_length=120)
    system: str | None = None
    include_patterns: Patterns | None = None
    exclude_patterns: Patterns | None = None

    _system = field_validator("system")(_check_system)


def _to_dict(row: sqlite3.Row) -> dict[str, Any]:
    drive = storage.inspect(Path(row["path"]))
    return {
        **{
            k: row[k]
            for k in (
                "id", "name", "path", "system", "availability", "availability_note",
                "file_count", "total_bytes", "error_count", "last_scan_at", "last_scan_job",
            )
        },
        "include_patterns": json.loads(row["include_patterns"]),
        "exclude_patterns": json.loads(row["exclude_patterns"]),
        "drive": drive._asdict(),
    }  # fmt: skip


def _active(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM libraries WHERE removed_at IS NULL ORDER BY name COLLATE NOCASE, id"
    ).fetchall()


def _find(conn: sqlite3.Connection, library_id: int) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM libraries WHERE id=? AND removed_at IS NULL", (library_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(404, "This library no longer exists")
    return row


@router.get("/systems")
def list_systems() -> list[dict[str, str]]:
    """Systems a library can be tagged with."""
    return sorted(
        ({"key": s.key, "name": s.name} for s in systems.SYSTEMS), key=lambda s: s["name"].lower()
    )


@router.get("/browse")
def browse(
    config: ConfigDep,
    conn: Conn,
    path: Annotated[str | None, Query(description="Empty lists the configured roots")] = None,
) -> dict[str, Any]:
    """List folders on the server. Never leaves the configured roots."""
    libraries = [(r["id"], Path(r["path"])) for r in _active(conn)]

    def folder(full: Path, name: str) -> dict[str, Any]:
        same = next((i for i, p in libraries if p == full), None)
        clash = next((i for i, p in libraries if overlaps(p, full)), None)
        return {
            "name": name,
            "path": str(full),
            "system": systems.from_folder(name),
            "library_id": same,
            "overlaps_library_id": clash,
        }

    if path is None:
        roots = []
        for root in config.roots:
            real = Path(os.path.realpath(root))
            online, reason = storage.is_online(real, expect_files=False)
            drive = storage.inspect(real)
            entry = folder(real, str(root))
            roots.append({**entry, "online": online, "note": reason, "drive": drive._asdict()})
        return {"path": None, "parent": None, "folders": roots, "truncated": False}

    try:
        here = resolve_inside(path, config.roots)
        with os.scandir(here) as entries:
            names = [
                e.name
                for e in entries
                if e.is_dir(follow_symlinks=False)
                and not e.is_symlink()
                and not is_system_junk(e.name)
                and not e.name.startswith(".")
                and e.name.isprintable()
            ]
    except PathNotAllowed as exc:
        raise HTTPException(403, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, "That folder is not there any more") from exc
    except OSError as exc:
        raise HTTPException(400, f"Can't open that folder: {exc.strerror}") from exc
    names.sort(key=str.casefold)
    at_root = any(here == Path(os.path.realpath(r)) for r in config.roots)
    return {
        "path": str(here),
        "parent": None if at_root else str(here.parent),
        "folders": [folder(here / n, n) for n in names[:MAX_FOLDERS]],
        "truncated": len(names) > MAX_FOLDERS,
    }


@router.get("/libraries")
def list_libraries(conn: Conn) -> list[dict[str, Any]]:
    """All libraries with totals from their last scan."""
    return [_to_dict(r) for r in _active(conn)]


@router.post("/libraries", status_code=201)
def add_libraries(body: NewLibraries, config: ConfigDep, mutation: MutationDep) -> JSONResponse:
    """Add one or more folders. Folders inside each other are refused.

    If two libraries shared files, one file would look like a duplicate of itself.
    """

    def change(conn: sqlite3.Connection) -> dict[str, Any]:
        taken = [(r["name"], Path(r["path"])) for r in _active(conn)]
        ids = []
        for item in body.libraries:
            try:
                real = resolve_inside(item.path, config.roots)
            except PathNotAllowed as exc:
                raise HTTPException(403, str(exc)) from exc
            if not real.is_dir():
                raise HTTPException(400, f"{item.path} is not a folder")
            for name, other in taken:
                if same_place(real, other, config.roots):
                    raise HTTPException(
                        409, f"{real} shares files with the library “{name}” ({other})"
                    )
            name = (item.name or "").strip() or real.name or str(real)
            taken.append((name, real))
            ids.append(
                conn.execute(
                    "INSERT INTO libraries(name, path, system, include_patterns, "
                    "exclude_patterns, created_at) VALUES(?,?,?,?,?,?)",
                    (name, str(real), item.system, json.dumps(item.include_patterns),
                     json.dumps(item.exclude_patterns), time.time()),
                ).lastrowid
            )  # fmt: skip
        added = [_to_dict(_find(conn, i)) for i in ids if i is not None]
        scans = queue_scans(conn, [a["id"] for a in added]) if body.scan else None
        return {"libraries": added, "scans": scans}

    return mutation.run(change, body, status=201)


@router.patch("/libraries/{library_id}")
def edit_library(library_id: int, body: LibraryChanges, mutation: MutationDep) -> JSONResponse:
    """Change a library's name, system tag or patterns. Applies from the next scan."""

    def change(conn: sqlite3.Connection) -> dict[str, Any]:
        _find(conn, library_id)
        changes = body.model_dump(exclude_unset=True)
        for key, value in changes.items():
            if value is None and key != "system":
                raise HTTPException(422, f"{key} can't be empty")
            stored = json.dumps(value) if isinstance(value, list) else value
            conn.execute(f"UPDATE libraries SET {key}=? WHERE id=?", (stored, library_id))
        return _to_dict(_find(conn, library_id))

    return mutation.run(change, body)


@router.delete("/libraries/{library_id}")
def remove_library(library_id: int, mutation: MutationDep) -> JSONResponse:
    """Forget a library. The files on disk are not touched."""

    def change(conn: sqlite3.Connection) -> dict[str, Any]:
        row = _find(conn, library_id)
        if job := store.active_for_library(conn, library_id):
            raise HTTPException(409, f"Cancel job {job['id']} first; it is using this library")
        conn.execute("UPDATE libraries SET removed_at=? WHERE id=?", (time.time(), library_id))
        job = store.create(
            conn, "purge", f"Forget {row['name']}", {"library_id": library_id}, priority=1
        )
        return {"removed": library_id, "files_forgotten": row["file_count"], "job": job}

    return mutation.run(change)
