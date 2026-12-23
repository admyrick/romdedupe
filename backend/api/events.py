"""Server-sent events, fed from the ``events`` table the worker writes to."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import StreamingResponse

from backend.db import connect
from backend.queue import store

log = logging.getLogger("romdedupe.events")
POLL_SECONDS = 0.25
KEEPALIVE_SECONDS = 15.0
PAGE = 500

Message = tuple[int, str, str]
"""Event id, type and JSON payload."""

router = APIRouter(tags=["live updates"])


class Broker:
    """Polls the outbox once for all browsers and fans new events out to them."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._conn: sqlite3.Connection | None = None
        self._queues: set[asyncio.Queue[Message | None]] = set()
        self._task: asyncio.Task[None] | None = None
        self._wake = asyncio.Event()
        self._version = -1
        self.last_id = 0

    async def start(self) -> None:
        self._conn = connect(self._db_path)
        self.last_id = store.last_event_id(self._conn)
        self._task = asyncio.create_task(self._pump())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        self.close_streams()
        if self._conn:
            self._conn.close()

    def close_streams(self) -> None:
        for queue in list(self._queues):
            self._drop(queue)

    def _drop(self, queue: asyncio.Queue[Message | None]) -> None:
        self._queues.discard(queue)
        while queue.full():
            queue.get_nowait()
        queue.put_nowait(None)

    def _read(self) -> list[Message]:
        assert self._conn
        version = self._conn.execute("PRAGMA data_version").fetchone()[0]
        if version == self._version:
            return []
        rows = fetch(self._conn, self.last_id)
        if len(rows) < PAGE:
            self._version = version
        return rows

    async def _pump(self) -> None:
        while True:
            if not self._queues:
                self._wake.clear()
                await self._wake.wait()
            try:
                messages = await asyncio.to_thread(self._read)
            except sqlite3.Error as exc:
                log.warning("Could not read events: %s", exc)
                messages = []
            for message in messages:
                self.last_id = message[0]
                for queue in list(self._queues):
                    if queue.full():
                        self._drop(queue)  # too slow; its browser reconnects and catches up
                    else:
                        queue.put_nowait(message)
            await asyncio.sleep(POLL_SECONDS)

    def subscribe(self, newest: int) -> asyncio.Queue[Message | None]:
        """Start receiving events after ``newest``, the latest id the caller has seen."""
        if not self._queues:
            # Nobody was listening, so skip what piled up; the caller replays it if needed.
            self.last_id = max(self.last_id, newest)
        queue: asyncio.Queue[Message | None] = asyncio.Queue(maxsize=2000)
        self._queues.add(queue)
        self._wake.set()
        return queue

    def unsubscribe(self, queue: asyncio.Queue[Message | None]) -> None:
        self._queues.discard(queue)


def fetch(conn: sqlite3.Connection, after: int) -> list[Message]:
    return [
        (r["id"], r["type"], r["payload"])
        for r in conn.execute(
            "SELECT id, type, payload FROM events WHERE id>? ORDER BY id LIMIT ?", (after, PAGE)
        )
    ]


def _frame(message: Message) -> str:
    event_id, kind, payload = message
    return f"id: {event_id}\nevent: {kind}\ndata: {payload}\n\n"


async def stream(broker: Broker, db_path: Path, since: int | None) -> AsyncIterator[str]:
    """Replay what the browser missed, then follow live events.

    Sends ``reset`` when the gap can't be filled, telling the browser to reload its lists.
    """
    conn = connect(db_path)
    newest = store.last_event_id(conn)
    queue = broker.subscribe(newest)  # before replaying, so nothing falls in between
    try:
        yield "retry: 2000\n\n"
        sent = newest if since is None else since
        oldest = conn.execute("SELECT MIN(id) FROM events").fetchone()[0]
        if sent > newest or (sent < newest and (oldest is None or sent < oldest - 1)):
            sent = newest
            yield _frame((newest, "reset", json.dumps({"last_event_id": newest})))
        while messages := await asyncio.to_thread(fetch, conn, sent):
            for message in messages:
                yield _frame(message)
                sent = message[0]
        while True:
            try:
                live = await asyncio.wait_for(queue.get(), KEEPALIVE_SECONDS)
            except TimeoutError:
                yield ": keep-alive\n\n"
                continue
            if live is None:
                return
            if live[0] > sent:
                yield _frame(live)
                sent = live[0]
    finally:
        broker.unsubscribe(queue)
        conn.close()


@router.get("/events", response_class=StreamingResponse)
async def events(
    request: Request,
    since: Annotated[int | None, Query(ge=0, description="Start after this event id")] = None,
    last_event_id: Annotated[str | None, Header()] = None,
) -> StreamingResponse:
    """Stream job changes, progress and log lines.

    Fetch ``/api/jobs`` first and pass its ``last_event_id`` as ``since``, so nothing is
    missed in between. Reconnecting browsers send ``Last-Event-ID`` by themselves, and it
    takes precedence.
    """
    start = int(last_event_id) if last_event_id and last_event_id.isdigit() else since
    app = request.app
    return StreamingResponse(
        stream(app.state.broker, app.state.config.db_path, start),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
