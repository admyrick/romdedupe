"""Group multi-file games (bin/cue, GDI, m3u) so they are always handled as one unit."""

from __future__ import annotations

import json
import posixpath
import re
import sqlite3
from collections import defaultdict

from backend.core.paths import path_key

MAX_DESCRIPTOR_BYTES = 1024 * 1024
_CUE_FILE = re.compile(r'^\s*FILE\s+(?:"([^"]+)"|(\S+))', re.IGNORECASE)
_GDI_TRACK = re.compile(r'^\s*\d+\s+\d+\s+\d+\s+\d+\s+(?:"([^"]+)"|(\S+))\s+\d+')
_RANK = {"m3u": 0, "gdi": 1, "cue": 2}


def parse_references(ext: str, data: bytes) -> list[str]:
    """List the file names a cue, gdi or m3u file refers to, as written."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", "replace")
    found: list[str] = []
    for line in text.splitlines():
        if ext == "m3u":
            name = "" if line.lstrip().startswith("#") else line.strip()
        else:
            match = (_CUE_FILE if ext == "cue" else _GDI_TRACK).match(line)
            name = (match[1] or match[2]) if match else ""
        if name and name not in found:
            found.append(name)
    return found


def resolve_reference(descriptor: str, reference: str) -> str | None:
    """Turn a reference into a library-relative path, or None if it points elsewhere."""
    ref = reference.replace("\\", "/")
    if ref.startswith("/") or re.match(r"^[A-Za-z]:|^\w+://", ref):
        return None
    joined = posixpath.normpath(posixpath.join(posixpath.dirname(descriptor), ref))
    return None if joined == ".." or joined.startswith("../") else joined


def rebuild(conn: sqlite3.Connection, library_id: int) -> int:
    """Recompute every set in a library from stored references. Call inside a write tx."""
    rows = conn.execute(
        "SELECT id, rel_path, ext, refs FROM files "
        "WHERE library_id=? AND container='descriptor' AND presence='present' AND refs IS NOT NULL",
        (library_id,),
    ).fetchall()

    parent: dict[int, int] = {}

    def find(node: int) -> int:
        parent.setdefault(node, node)
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    missing: dict[int, list[str]] = {}
    for row in rows:
        lost = []
        root = find(row["id"])
        for reference in json.loads(row["refs"]):
            target = resolve_reference(row["rel_path"], reference)
            hit = (
                target
                and conn.execute(
                    "SELECT id FROM files WHERE library_id=? AND path_key=? AND presence='present' "
                    "ORDER BY rel_path=? DESC LIMIT 1",
                    (library_id, path_key(target), target),
                ).fetchone()
            )
            if hit:
                parent[find(hit["id"])] = root = find(row["id"])
            else:
                lost.append(reference)
        missing[row["id"]] = lost

    members: dict[int, list[int]] = defaultdict(list)
    for node in parent:
        members[find(node)].append(node)
    descriptors: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for row in rows:
        descriptors[find(row["id"])].append(row)

    conn.execute(
        "UPDATE files SET set_id=NULL "
        "WHERE set_id IN (SELECT id FROM file_sets WHERE library_id=?)",
        (library_id,),
    )
    conn.execute("DELETE FROM file_sets WHERE library_id=?", (library_id,))
    count = 0
    for root, sheets in descriptors.items():
        lead = min(sheets, key=lambda r: (_RANK[r["ext"]], r["rel_path"]))
        lost = [ref for sheet in sheets for ref in missing[sheet["id"]]]
        if len(members[root]) < 2 and not lost:
            continue  # an empty playlist
        set_id = conn.execute(
            "INSERT INTO file_sets(library_id, kind, primary_path, file_count, missing_refs) "
            "VALUES(?,?,?,?,?)",
            (library_id, lead["ext"], lead["rel_path"], len(members[root]), json.dumps(lost)),
        ).lastrowid
        conn.executemany(
            "UPDATE files SET set_id=? WHERE id=?", [(set_id, m) for m in members[root]]
        )
        count += 1
    return count
