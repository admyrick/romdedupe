"""Application factory: routes, error handling, security headers and the built frontend."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from backend import __version__, settings
from backend.api import events, jobs, libraries
from backend.api.deps import ConfigDep, Conn, MutationDep
from backend.config import Config
from backend.db import migrate
from backend.queue import states, store

WORKER_SILENT_SECONDS = 20
_CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
    "frame-ancestors 'self'; base-uri 'none'; form-action 'self'"
)

router = APIRouter()


def _worker_alive(config: Config) -> bool:
    try:
        age = time.time() - config.heartbeat_path.stat().st_mtime
    except OSError:
        return False
    return age < WORKER_SILENT_SECONDS


@router.get("/health", tags=["system"])
def health(config: ConfigDep, conn: Conn) -> JSONResponse:
    """Used by the Docker healthcheck. Returns 503 if the worker has stopped responding."""
    conn.execute("SELECT 1 FROM jobs LIMIT 1").fetchone()
    alive = _worker_alive(config)
    return JSONResponse({"ok": alive, "worker": alive}, 200 if alive else 503)


@router.get("/status", tags=["system"])
def status(config: ConfigDep) -> dict[str, Any]:
    """Version, configured folders, and whether the worker is alive."""
    return {
        "version": __version__,
        "worker": _worker_alive(config),
        "roots": [str(r) for r in config.roots],
        "auth": False,
    }


@router.get("/settings", tags=["system"])
def read_settings(conn: Conn) -> settings.Settings:
    """Settings that can be changed from the browser."""
    return settings.load(conn)


@router.patch("/settings", tags=["system"])
def change_settings(changes: dict[str, Any], mutation: MutationDep) -> JSONResponse:
    """Change one or more settings. Applies to jobs that start afterwards."""

    def change(conn: sqlite3.Connection) -> dict[str, Any]:
        return settings.update(conn, changes).model_dump()

    return mutation.run(change)


def _same_origin(request: Request, allowed: tuple[str, ...]) -> bool:
    """Reject changes sent by other websites open in the user's browser."""
    origin = request.headers.get("origin")
    if origin is None or origin.rstrip("/") in allowed:
        return True  # not a browser, or explicitly trusted
    host = urlsplit(origin).netloc
    return host in (request.headers.get("host"), request.headers.get("x-forwarded-host"))


def create_app(config: Config) -> FastAPI:
    """Build the app. The worker runs separately."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        config.ensure_dirs()
        migrate(config.db_path)
        app.state.broker = events.Broker(config.db_path)
        await app.state.broker.start()
        yield
        await app.state.broker.stop()

    app = FastAPI(
        title="ROMDedupe",
        version=__version__,
        lifespan=lifespan,
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    app.state.config = config

    @app.middleware("http")
    async def guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        safe = request.method in ("GET", "HEAD", "OPTIONS")
        if not safe and not _same_origin(request, config.allowed_origins):
            return JSONResponse(
                {
                    "detail": "This request came from another website, so it was refused. Behind "
                    "a reverse proxy, set ROMDEDUPE_ALLOWED_ORIGINS to this app's address."
                },
                403,
            )
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        if request.url.path != "/api/docs":  # Swagger UI loads from a CDN
            response.headers["Content-Security-Policy"] = _CSP
        return response

    def problem(status_code: int) -> Callable[[Request, Exception], JSONResponse]:
        return lambda _request, exc: JSONResponse({"detail": str(exc)}, status_code)

    app.add_exception_handler(store.JobNotFound, problem(404))
    app.add_exception_handler(states.NotAllowed, problem(409))
    app.add_exception_handler(ValueError, problem(422))

    @app.exception_handler(ValidationError)
    def invalid_settings(_request: Request, exc: ValidationError) -> JSONResponse:
        first = exc.errors()[0]
        field = ".".join(str(p) for p in first["loc"])
        return JSONResponse({"detail": f"{field}: {first['msg']}"}, 422)

    for part in (router, libraries.router, jobs.router, events.router):
        app.include_router(part, prefix="/api")

    @app.api_route("/api/{path:path}", methods=["GET", "POST"], include_in_schema=False)
    def unknown_api(path: str) -> JSONResponse:
        return JSONResponse({"detail": "Not found"}, 404)

    if config.static_dir:
        _serve_frontend(app, config.static_dir)
    return app


def _serve_frontend(app: FastAPI, static: Path) -> None:
    if (static / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=static / "assets"), name="assets")
    top_level = {p.name: p for p in static.iterdir() if p.is_file()}

    @app.get("/{path:path}", include_in_schema=False)
    def page(path: str) -> FileResponse:
        # Unknown paths are pages that the browser app routes itself.
        file = top_level.get(path, static / "index.html")
        return FileResponse(file, headers={"Cache-Control": "no-cache"})
