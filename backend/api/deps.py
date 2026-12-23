"""Request helpers: database connections, dry runs and idempotency keys."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable, Iterator
from typing import Annotated, Any

from fastapi import Depends, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from backend.config import Config
from backend.db import connect


def get_config(request: Request) -> Config:
    return request.app.state.config


ConfigDep = Annotated[Config, Depends(get_config)]


def get_conn(config: ConfigDep) -> Iterator[sqlite3.Connection]:
    conn = connect(config.db_path)
    try:
        yield conn
    finally:
        conn.close()


Conn = Annotated[sqlite3.Connection, Depends(get_conn)]


class Mutation:
    """Runs a change in one transaction, with optional dry run and idempotency key.

    A dry run does the real work and then rolls it back, so what it reports is what would
    happen, including any error. With an ``Idempotency-Key``, repeating a request returns the
    first response instead of doing the work twice.
    """

    def __init__(
        self,
        request: Request,
        conn: Conn,
        dry_run: Annotated[
            bool, Query(description="Report what would happen without changing anything")
        ] = False,
        idempotency_key: Annotated[str | None, Header(max_length=200)] = None,
    ) -> None:
        self._request = request
        self._conn = conn
        self._dry_run = dry_run
        self._key = idempotency_key

    def run(
        self,
        change: Callable[[sqlite3.Connection], dict[str, Any]],
        body: BaseModel | None = None,
        status: int = 200,
    ) -> JSONResponse:
        """Apply ``change`` and return its result as the response."""
        conn = self._conn
        text = body.model_dump_json() if body else ""
        request = f"{self._request.method} {self._request.url.path} {text}"
        fingerprint = hashlib.sha256(request.encode()).hexdigest()
        conn.execute("BEGIN IMMEDIATE")
        try:
            if self._key and not self._dry_run:
                saved = conn.execute(
                    "SELECT * FROM idempotency_keys WHERE key=?", (self._key,)
                ).fetchone()
                if saved:
                    if saved["fingerprint"] != fingerprint:
                        raise HTTPException(
                            422, "This Idempotency-Key was already used for a different request"
                        )
                    conn.execute("ROLLBACK")
                    return JSONResponse(
                        json.loads(saved["response"]),
                        saved["status"],
                        headers={"Idempotent-Replay": "true"},
                    )
            result = change(conn)
            if self._dry_run:
                conn.execute("ROLLBACK")
                return JSONResponse({**result, "dry_run": True})
            if self._key:
                conn.execute(
                    "INSERT INTO idempotency_keys VALUES(?,?,?,?,?)",
                    (self._key, fingerprint, status, json.dumps(result), time.time()),
                )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        return JSONResponse(result, status)


MutationDep = Annotated[Mutation, Depends()]
