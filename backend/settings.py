"""User settings stored in the database, with defaults and validation."""

from __future__ import annotations

import json
import sqlite3
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.core.formats import DEFAULT_EXTENSIONS


class Settings(BaseModel):
    """Everything a user can change from the browser in this milestone."""

    model_config = ConfigDict(extra="forbid")

    max_concurrent_jobs: Annotated[int, Field(ge=1, le=8)] = 1
    hash_threads: Annotated[int, Field(ge=0, le=16)] = 0
    """0 picks a number from the kind of drive: spinning disks slow down with more readers."""
    trust_quick_check: bool = True
    """When only a file's modified time changed, compare three samples instead of rehashing."""
    extensions: list[str] = Field(default_factory=lambda: sorted(DEFAULT_EXTENSIONS))

    @field_validator("extensions")
    @classmethod
    def _clean(cls, value: list[str]) -> list[str]:
        cleaned = sorted({v.strip().lower().lstrip(".") for v in value if v.strip(" .")})
        if not cleaned:
            raise ValueError("Keep at least one file extension")
        return cleaned


def load(conn: sqlite3.Connection) -> Settings:
    """Read settings, falling back to defaults for anything never changed."""
    rows = conn.execute("SELECT key, value FROM settings")
    known = {r["key"]: json.loads(r["value"]) for r in rows if r["key"] in Settings.model_fields}
    return Settings(**known)


def update(conn: sqlite3.Connection, changes: dict[str, Any]) -> Settings:
    """Validate and store a partial change. Call inside a write transaction."""
    merged = Settings(**{**load(conn).model_dump(), **changes})
    data = merged.model_dump()
    conn.executemany(
        "INSERT INTO settings(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        [(k, json.dumps(data[k])) for k in changes],
    )
    return merged
