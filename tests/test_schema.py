# ruff: noqa: E501 - long SQL reads better on one line
from __future__ import annotations

from pathlib import Path

from backend.db import _statements, connect, migrate, write_tx

PLANNED = Path(__file__).parent.parent / "docs/planned_schema.sql"


def test_migrating_twice_is_harmless(tmp_path: Path) -> None:
    assert migrate(tmp_path / "a.db") == migrate(tmp_path / "a.db") == 1


def test_planned_schema_fits_the_current_one(tmp_path: Path) -> None:
    migrate(tmp_path / "a.db")
    conn = connect(tmp_path / "a.db")
    with write_tx(conn):
        for statement in _statements(PLANNED.read_text(encoding="utf-8")):
            conn.execute(statement)
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    conn.close()


def test_results_and_coverage_pages_use_their_indexes(tmp_path: Path) -> None:
    migrate(tmp_path / "a.db")
    conn = connect(tmp_path / "a.db")
    for statement in _statements(PLANNED.read_text(encoding="utf-8")):
        conn.execute(statement)
    pages = [
        "SELECT * FROM groups WHERE (reclaimable, id) < (100, 5) ORDER BY reclaimable DESC, id DESC LIMIT 100",
        "SELECT * FROM groups WHERE system='nes' ORDER BY reclaimable DESC, id LIMIT 100",
        "SELECT * FROM groups WHERE tier=2 AND review='pending' ORDER BY reclaimable DESC, id LIMIT 100",
        "SELECT * FROM coverage WHERE dat_id=1 AND status='missing' AND game_id>5 ORDER BY game_id LIMIT 100",
        "SELECT * FROM dat_roms WHERE sha1='x'",
        "SELECT * FROM dat_roms WHERE crc32='x' AND size=1",
    ]
    for sql in pages:
        plan = " ".join(r["detail"] for r in conn.execute("EXPLAIN QUERY PLAN " + sql))
        assert "USING INDEX" in plan and not plan.startswith("SCAN coverage"), (sql, plan)
    conn.close()
