"""Process configuration, read once from environment variables.

Anything a user changes from the browser lives in the ``settings`` table instead
(see :mod:`backend.settings`). Environment variables cover only what must be known
before the database opens, or what must not be editable from a browser, such as the
folders the app is allowed to touch.
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path


def _default_runtime_dir() -> Path:
    """Prefer a RAM-backed directory, so an idle app never wakes sleeping disks."""
    shm = Path("/dev/shm")
    base = shm if shm.is_dir() and os.access(shm, os.W_OK) else Path(tempfile.gettempdir())
    return base / "romdedupe"


def _split_roots(raw: str) -> tuple[Path, ...]:
    # os.pathsep is ":" on Linux and macOS and ";" on Windows, so "C:\\ROMs" survives.
    return tuple(Path(p.strip()) for p in raw.split(os.pathsep) if p.strip())


@dataclass(frozen=True)
class Config:
    """Immutable process settings."""

    data_dir: Path
    config_dir: Path
    roots: tuple[Path, ...]
    host: str = "0.0.0.0"
    port: int = 8787
    nice: int = 10
    ionice: str = "best-effort:7"
    log_level: str = "INFO"
    static_dir: Path | None = None
    allowed_origins: tuple[str, ...] = ()
    runtime_dir: Path = field(default_factory=_default_runtime_dir)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "romdedupe.db"

    @property
    def heartbeat_path(self) -> Path:
        return self.runtime_dir / "worker.heartbeat"

    @classmethod
    def from_env(cls) -> Config:
        """Build the configuration from ``ROMDEDUPE_*`` variables."""
        env = os.environ
        here = Path(__file__).resolve().parent
        static = Path(env.get("ROMDEDUPE_STATIC_DIR", here / "static"))
        if not static.is_dir():
            static = here.parent / "frontend" / "dist"
        runtime = env.get("ROMDEDUPE_RUNTIME_DIR")
        return cls(
            data_dir=Path(env.get("ROMDEDUPE_DATA_DIR", "./data")).resolve(),
            config_dir=Path(env.get("ROMDEDUPE_CONFIG_DIR", "./config")).resolve(),
            roots=_split_roots(env.get("ROMDEDUPE_ROOTS", "/roms")),
            host=env.get("ROMDEDUPE_HOST", "0.0.0.0"),
            port=int(env.get("ROMDEDUPE_PORT", "8787")),
            nice=int(env.get("ROMDEDUPE_NICE", "10")),
            ionice=env.get("ROMDEDUPE_IONICE", "best-effort:7"),
            log_level=env.get("ROMDEDUPE_LOG_LEVEL", "INFO").upper(),
            static_dir=static if static.is_dir() else None,
            allowed_origins=tuple(
                o.strip().rstrip("/")
                for o in env.get("ROMDEDUPE_ALLOWED_ORIGINS", "").split(",")
                if o.strip()
            ),
            runtime_dir=Path(runtime) if runtime else _default_runtime_dir(),
        )

    def ensure_dirs(self) -> None:
        """Create writable directories, failing early with a readable message."""
        for path in (self.data_dir, self.config_dir, self.runtime_dir):
            try:
                path.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise SystemExit(f"Cannot create {path}: {exc.strerror}") from exc
            if not os.access(path, os.W_OK):
                raise SystemExit(
                    f"{path} is not writable. Check the volume, and that PUID/PGID match "
                    "a user who can write to it."
                )
