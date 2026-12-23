"""Scan a library: find files, hash what changed, then group multi-file sets.

A scan runs in three phases, and each can be interrupted:

* **discover** lists the library and marks new or changed files as pending. If stopped,
  it starts over, because listing is cheap next to hashing.
* **hash** works through pending files and commits as it goes, so a restart continues
  from the last committed file.
* **finish** rebuilds bin/cue, GDI and m3u sets and the library's totals.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from collections.abc import Iterable, Iterator
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import astuple, dataclass, field, fields
from pathlib import Path
from typing import Any

from backend.core import archives, chd, sets, storage, systems
from backend.core.context import JobContext
from backend.core.errors import (
    FileChanged,
    LibraryOffline,
    StopRequested,
    describe,
    is_transient,
)
from backend.core.formats import DESCRIPTORS, container_for
from backend.core.hashing import HashResult, StopCheck, drop_cache, hash_open_file, quick_signature
from backend.core.paths import PatternSet, path_key
from backend.core.walker import Entry, Walker

MTIME_TOLERANCE_NS = 2_000_000_000
_HOUR_NS = 3_600_000_000_000
COMMIT_SECONDS = 1.0
COMMIT_FILES = 200
RETRY_DELAYS = (1.0, 3.0, 8.0)
DEAD_DRIVE_FAILURES = 8
"""Read errors in a row, each already retried, that mean the drive is gone rather than a file."""
_HASH_COLUMNS = [f.name for f in fields(HashResult)]
_INSERT_HASH = (
    f"INSERT INTO hashes(file_id, {', '.join(_HASH_COLUMNS)}) "
    f"VALUES({', '.join('?' * (len(_HASH_COLUMNS) + 1))})"
)


@dataclass(frozen=True)
class ScanOptions:
    extensions: frozenset[str]
    hash_threads: int = 0
    trust_quick_check: bool = True
    full: bool = False
    """Hash everything again, even files that look unchanged."""
    accept_empty: bool = False
    """The user confirmed that an empty folder really is empty, not an unplugged drive."""


@dataclass(frozen=True)
class Library:
    id: int
    name: str
    path: Path
    system: str | None
    patterns: PatternSet
    mounts: frozenset[str]

    @classmethod
    def load(cls, conn: sqlite3.Connection, library_id: int) -> Library:
        row = conn.execute(
            "SELECT * FROM libraries WHERE id=? AND removed_at IS NULL", (library_id,)
        ).fetchone()
        if row is None:
            raise LookupError("This library has been removed")
        return cls(
            id=row["id"],
            name=row["name"],
            path=Path(row["path"]),
            system=row["system"],
            patterns=PatternSet(
                json.loads(row["include_patterns"]), json.loads(row["exclude_patterns"])
            ),
            mounts=frozenset(json.loads(row["mounts"])),
        )


@dataclass
class Hashed:
    """Outcome of reading one file on a worker thread."""

    size: int
    mtime_ns: int
    quick_sig: str | None
    results: list[HashResult] = field(default_factory=list)
    refs: list[str] | None = None
    unchanged: bool = False
    """The quick check matched, so the stored hashes still stand."""


def same_mtime(old: int, new: int) -> bool:
    """Allow for coarse timestamps and for FAT drives that shift by an hour with DST."""
    diff = abs(old - new)
    return diff <= MTIME_TOLERANCE_NS or abs(diff - _HOUR_NS) <= MTIME_TOLERANCE_NS


def hash_file(path: Path, ext: str, stop: StopCheck, expect_sig: str | None = None) -> Hashed:
    """Hash one file, choosing the reader from its extension. Runs on a worker thread."""
    container = container_for(ext)
    with open(path, "rb", buffering=0) as fh:
        before = os.fstat(fh.fileno())
        size = before.st_size
        signature = quick_signature(fh, size)
        out = Hashed(size=size, mtime_ns=before.st_mtime_ns, quick_sig=signature)
        if expect_sig is not None and expect_sig == signature:
            out.unchanged = True
            return out
        if container == "chd":
            fh.seek(0)
            info = chd.read_header(fh.read(124))
            out.results = [
                HashResult(
                    size=info.logical_bytes,
                    crc32=None,
                    md5=None,
                    sha1=info.sha1,
                    source="chd_header",
                    chd_raw_sha1=info.raw_sha1,
                )
            ]
        elif container in ("zip", "7z", "rar"):
            out.results = archives.hash_members(path, container, stop)
        else:
            out.results = [hash_open_file(fh, size, ext, stop)]
            if ext in DESCRIPTORS:
                fh.seek(0)
                out.refs = sets.parse_references(ext, fh.read(sets.MAX_DESCRIPTOR_BYTES))
        after = os.stat(path)
        if (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
            raise FileChanged("The file changed while it was being read")
        drop_cache(fh)
    return out


def _hash_with_retry(
    path: Path, ext: str, stop: StopCheck, expect_sig: str | None, halted: threading.Event
) -> Hashed:
    for delay in (*RETRY_DELAYS, None):
        try:
            return hash_file(path, ext, stop, expect_sig)
        except Exception as exc:
            if delay is None or not is_transient(exc):
                raise
            if halted.wait(delay):
                raise StopRequested from exc
    raise AssertionError("unreachable")


# --------------------------------------------------------------------------- discover


def _under(prefix: str) -> tuple[str, str]:
    """Bounds that select everything below a folder. '0' is the character after '/'."""
    return prefix + "/", prefix + "0"


def _record_batch(
    conn: sqlite3.Connection,
    library: Library,
    batch: list[Entry],
    job_id: int,
    options: ScanOptions,
    had_files: bool,
    stats: dict[str, int],
) -> None:
    marks = ",".join("?" * len(batch))
    known = {
        r["rel_path"]: r
        for r in conn.execute(
            "SELECT id, rel_path, size, mtime_ns, hash_state, presence, system FROM files "
            f"WHERE library_id=? AND rel_path IN ({marks})",
            (library.id, *(e.rel_path for e in batch)),
        )
    }
    now = time.time()
    for entry in batch:
        system = library.system or systems.detect(entry.rel_path, entry.ext, library.name)
        row = known.get(entry.rel_path)
        if row is None and had_files:
            row = _renormalised(conn, library, entry, job_id)
        if row is None:
            stats["new"] += 1
            conn.execute(
                "INSERT INTO files(library_id, rel_path, path_key, name, ext, size, mtime_ns, dev, "
                "inode, system, container, last_seen_job, first_seen_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (library.id, entry.rel_path, path_key(entry.rel_path), entry.name, entry.ext,
                 entry.size, entry.mtime_ns, entry.dev, str(entry.inode), system,
                 container_for(entry.ext), job_id, now),
            )  # fmt: skip
            continue
        resized = row["size"] != entry.size
        touched = not same_mtime(row["mtime_ns"], entry.mtime_ns)
        pending = options.full or resized or touched or row["hash_state"] == "pending"
        # Without a signature the hash phase can't take the shortcut, so it reads everything.
        drop_signature = options.full or resized or not options.trust_quick_check
        stats["changed" if resized or touched else "unchanged"] += 1
        conn.execute(
            "UPDATE files SET size=?, mtime_ns=?, dev=?, inode=?, system=?, presence='present', "
            "last_seen_job=?, hash_state=CASE WHEN ? THEN 'pending' ELSE hash_state END, "
            "quick_sig=CASE WHEN ? THEN NULL ELSE quick_sig END WHERE id=?",
            (entry.size, entry.mtime_ns, entry.dev, str(entry.inode), system, job_id, pending,
             pending and drop_signature, row["id"]),
        )  # fmt: skip


def _renormalised(
    conn: sqlite3.Connection, library: Library, entry: Entry, job_id: int
) -> sqlite3.Row | None:
    """Find a row for the same file listed under another Unicode form or letter case.

    macOS and some SMB servers return decomposed names, so remounting a share can change
    how "Pokémon" is spelled in bytes.
    """
    for row in conn.execute(
        "SELECT id, rel_path, size, mtime_ns, hash_state, presence, system FROM files "
        "WHERE library_id=? AND path_key=? AND IFNULL(last_seen_job, 0)<>?",
        (library.id, path_key(entry.rel_path), job_id),
    ).fetchall():
        old = library.path / row["rel_path"]
        try:
            st = os.lstat(old)
            gone = (st.st_dev, st.st_ino) == (entry.dev, entry.inode) and entry.inode != 0
        except OSError:
            gone = True
        if gone:
            conn.execute(
                "UPDATE files SET rel_path=?, name=? WHERE id=?",
                (entry.rel_path, entry.name, row["id"]),
            )
            return row
    return None


def discover(ctx: JobContext, library: Library, options: ScanOptions) -> dict[str, int]:
    """List the library, update ``files``, and mark what is gone or offline."""
    had_files = bool(
        ctx.conn.execute(
            "SELECT 1 FROM files WHERE library_id=? AND presence<>'missing' LIMIT 1", (library.id,)
        ).fetchone()
    )
    online, reason = storage.is_online(library.path, had_files and not options.accept_empty)
    if not online:
        raise LibraryOffline(reason)

    stats = dict.fromkeys(("new", "changed", "unchanged", "missing", "offline"), 0)
    walker = Walker(
        root=library.path,
        extensions=options.extensions,
        patterns=library.patterns,
        stop=ctx.check,
        known_mounts=library.mounts if not options.accept_empty else frozenset(),
    )
    found = 0
    for batch in walker:
        with ctx.tx() as conn:
            _record_batch(conn, library, batch, ctx.job_id, options, had_files, stats)
        found += len(batch)
        ctx.progress(phase="discover", found=found, current=batch[-1].rel_path)

    online, reason = storage.is_online(library.path, had_files and not options.accept_empty)
    if not online:
        raise LibraryOffline(reason)

    for rel_dir, error in walker.failed_dirs:
        ctx.log(f"Could not list {rel_dir or 'the library folder'}: {error}", "warning")
        ctx.fail_item(rel_dir or ".", error, None, retryable=False)
    for name in walker.bad_names:
        ctx.fail_item(name, "The file name is not valid UTF-8. Rename it.", None, retryable=False)
    for mount in sorted(walker.offline_mounts):
        ctx.log(
            f"The drive at {mount} is not connected, so its files were left as they are", "warning"
        )
    if walker.symlinks:
        ctx.log(f"Skipped {walker.symlinks:,} symbolic links")

    with ctx.tx() as conn:
        for mount in walker.offline_mounts:
            stats["offline"] += conn.execute(
                "UPDATE files SET presence='offline', last_seen_job=? "
                "WHERE library_id=? AND rel_path>=? AND rel_path<?",
                (ctx.job_id, library.id, *_under(mount)),
            ).rowcount
        for rel_dir, _ in walker.failed_dirs:
            if not rel_dir:
                raise LibraryOffline("The library folder could not be listed")
            conn.execute(
                "UPDATE files SET last_seen_job=? "
                "WHERE library_id=? AND (rel_path=? OR (rel_path>=? AND rel_path<?))",
                (ctx.job_id, library.id, rel_dir, *_under(rel_dir)),
            )
        stats["missing"] = conn.execute(
            "UPDATE files SET presence='missing' "
            "WHERE library_id=? AND presence<>'missing' AND IFNULL(last_seen_job, 0)<>?",
            (library.id, ctx.job_id),
        ).rowcount
        partial = bool(walker.offline_mounts or walker.failed_dirs)
        conn.execute(
            "UPDATE libraries SET availability=?, availability_note=?, mounts=? WHERE id=?",
            (
                "partial" if partial else "online",
                "Some folders could not be read" if partial else None,
                json.dumps(sorted(walker.mounts)),
                library.id,
            ),
        )
        stats["found"] = found
        stats["ignored"] = walker.ignored
        ctx.checkpoint["stats"] = stats
        ctx.checkpoint["phase"] = "hash"
    ctx.log(
        f"Found {found:,} files: {stats['new']:,} new, {stats['changed']:,} changed, "
        f"{stats['missing']:,} gone. Ignored {walker.ignored:,} other files."
    )
    return stats


# --------------------------------------------------------------------------- hash


@dataclass(frozen=True)
class Pending:
    id: int
    rel_path: str
    ext: str
    size: int
    quick_sig: str | None


def _pending_in_library(conn: sqlite3.Connection, library_id: int) -> Iterator[Pending]:
    """Page through pending files in path order, which keeps disk seeks short."""
    cursor = ""
    while True:
        rows = conn.execute(
            "SELECT id, rel_path, ext, size, quick_sig FROM files WHERE library_id=? "
            "AND hash_state='pending' AND presence='present' AND rel_path>? "
            "ORDER BY rel_path LIMIT 200",
            (library_id, cursor),
        ).fetchall()
        if not rows:
            return
        cursor = rows[-1]["rel_path"]
        for row in rows:
            yield Pending(*row)


def _pending_by_id(conn: sqlite3.Connection, library_id: int, job_id: int) -> Iterator[Pending]:
    """Files picked by "Retry", which are listed in the job's own items."""
    cursor = 0
    while True:
        rows = conn.execute(
            "SELECT f.id, f.rel_path, f.ext, f.size, f.quick_sig FROM job_targets t "
            "JOIN files f ON f.id=t.file_id WHERE t.job_id=? AND f.library_id=? AND f.id>? "
            "AND f.hash_state='pending' ORDER BY f.id LIMIT 200",
            (job_id, library_id, cursor),
        ).fetchall()
        if not rows:
            return
        cursor = rows[-1]["id"]
        for row in rows:
            yield Pending(*row)


def _save(conn: sqlite3.Connection, item: Pending, hashed: Hashed) -> None:
    conn.execute(
        "UPDATE files SET hash_state='done', error=NULL, size=?, mtime_ns=?, quick_sig=?, "
        "refs=COALESCE(?, refs), hashed_at=? WHERE id=?",
        (
            hashed.size,
            hashed.mtime_ns,
            hashed.quick_sig,
            json.dumps(hashed.refs) if hashed.refs is not None else None,
            time.time(),
            item.id,
        ),
    )
    if not hashed.unchanged:
        conn.execute("DELETE FROM hashes WHERE file_id=?", (item.id,))
        conn.executemany(_INSERT_HASH, [(item.id, *astuple(r)) for r in hashed.results])


def new_hash_stats() -> dict[str, int]:
    """Running totals. The ``again`` ones cover files that failed but are still pending."""
    keys = ("files", "bytes", "quick", "errors", "again_files", "again_bytes")
    return dict.fromkeys(keys, 0)


def forget_retryable(stats: dict[str, int]) -> None:
    """Before continuing, take back failures that are about to be tried again."""
    stats["errors"] -= stats["again_files"]
    stats["bytes"] -= stats["again_bytes"]
    stats["again_files"] = stats["again_bytes"] = 0


def hash_pending(
    ctx: JobContext,
    library: Library,
    options: ScanOptions,
    items: Iterable[Pending],
    total_files: int,
    total_bytes: int,
) -> None:
    """Hash files on a small thread pool and commit results in order of completion."""
    drive = storage.inspect(library.path)
    threads = storage.reader_threads(drive, options.hash_threads)
    ctx.log(f"Reading {threads} file{'s' if threads > 1 else ''} at a time ({drive.kind} drive)")

    stats = ctx.checkpoint.setdefault("hash", new_hash_stats())
    halted = threading.Event()
    reading: dict[int, int] = {}
    """Bytes read so far of files still in progress, so one huge file doesn't look stuck."""

    def meter(item: Pending) -> StopCheck:
        reading[item.id] = 0

        def stop(count: int) -> None:
            if halted.is_set():
                raise StopRequested
            ctx.check()
            # Archives report unpacked bytes, which can exceed the file's own size.
            reading[item.id] = min(item.size, reading[item.id] + count)

        return stop

    running: dict[Future[Hashed], Pending] = {}
    finished: list[tuple[Pending, Hashed | BaseException]] = []
    last_commit = time.monotonic()
    failures_in_a_row = 0
    source = iter(items)
    exhausted = False

    def commit() -> None:
        nonlocal last_commit
        if finished:
            with ctx.tx() as conn:
                for item, outcome in finished:
                    _settle(ctx, conn, item, outcome, stats)
            finished.clear()
        last_commit = time.monotonic()

    def report() -> None:
        ctx.progress(
            phase="hash",
            done=stats["files"] + stats["errors"],
            total=total_files,
            bytes_done=min(
                total_bytes,
                stats["bytes"] + sum(item.size for item, _ in finished) + sum(reading.values()),
            ),
            bytes_total=total_bytes,
            current=next(iter(running.values())).rel_path if running else None,
        )

    with ThreadPoolExecutor(max_workers=threads, thread_name_prefix="hash") as pool:
        try:
            while True:
                ctx.check()
                while not exhausted and len(running) < threads + 2:
                    item = next(source, None)
                    if item is None:
                        exhausted = True
                        break
                    path = library.path / item.rel_path
                    future = pool.submit(
                        _hash_with_retry, path, item.ext, meter(item), item.quick_sig, halted
                    )
                    running[future] = item
                if not running:
                    break
                done, _ = wait(running, timeout=0.5, return_when=FIRST_COMPLETED)
                for future in done:
                    item = running.pop(future)
                    reading.pop(item.id)
                    exc = future.exception()
                    if isinstance(exc, StopRequested):
                        raise exc
                    if isinstance(exc, OSError):
                        _require_online(library, item)
                    finished.append((item, exc if exc is not None else future.result()))
                    # Linux can go on listing a pulled USB drive from memory, so the check above
                    # passes while every read fails.
                    dead = isinstance(exc, OSError) and is_transient(exc)
                    failures_in_a_row = failures_in_a_row + 1 if dead else 0
                    if failures_in_a_row >= DEAD_DRIVE_FAILURES:
                        raise LibraryOffline("The drive stopped responding")
                if len(finished) >= COMMIT_FILES or (
                    finished and time.monotonic() - last_commit >= COMMIT_SECONDS
                ):
                    commit()
                report()
        finally:
            # Leave abandoned files pending, but keep everything already finished.
            halted.set()
            for future in running:
                future.cancel()
            commit()
    report()


def _require_online(library: Library, item: Pending) -> None:
    online, reason = storage.is_online(library.path, expect_files=True)
    if not online:
        raise LibraryOffline(reason)
    for mount in library.mounts:
        if item.rel_path.startswith(mount + "/"):
            online, reason = storage.is_online(library.path / mount, expect_files=True)
            if not online:
                raise LibraryOffline(f"{mount}: {reason}")


def _settle(
    ctx: JobContext,
    conn: sqlite3.Connection,
    item: Pending,
    outcome: Hashed | BaseException,
    stats: dict[str, int],
) -> None:
    if isinstance(outcome, Hashed):
        _save(conn, item, outcome)
        ctx.resolve_failures(item.id)
        stats["files"] += 1
        stats["bytes"] += item.size
        stats["quick"] += outcome.unchanged
        return
    stats["errors"] += 1
    stats["bytes"] += item.size
    if isinstance(outcome, FileNotFoundError):
        conn.execute("UPDATE files SET presence='missing' WHERE id=?", (item.id,))
        ctx.fail_item(
            item.rel_path, "The file disappeared during the scan", item.id, retryable=False
        )
        return
    error = describe(outcome)
    # Permission problems and dropped shares can be fixed, so leave those files pending and the
    # next scan tries again. Damaged files stay marked until they change.
    retryable = is_transient(outcome) or isinstance(outcome, OSError)
    conn.execute(
        "UPDATE files SET hash_state=?, error=?, quick_sig=NULL WHERE id=?",
        ("pending" if retryable else "error", error, item.id),
    )
    if retryable:
        stats["again_files"] += 1
        stats["again_bytes"] += item.size
    else:
        conn.execute("DELETE FROM hashes WHERE file_id=?", (item.id,))
    ctx.fail_item(item.rel_path, error, item.id, retryable=True)
    ctx.log(f"{item.rel_path}: {error}", "error")


# --------------------------------------------------------------------------- finish


def refresh_library(conn: sqlite3.Connection, library_id: int, job_id: int | None) -> None:
    """Update a library's stored totals. Call inside a write transaction."""
    conn.execute(
        "UPDATE libraries SET (file_count, total_bytes, error_count) = ("
        " SELECT COUNT(*), IFNULL(SUM(size), 0), IFNULL(SUM(error IS NOT NULL), 0) FROM files"
        " WHERE library_id=libraries.id AND presence<>'missing'),"
        " last_scan_at=CASE WHEN ? IS NULL THEN last_scan_at ELSE ? END,"
        " last_scan_job=IFNULL(?, last_scan_job) WHERE id=?",
        (job_id, time.time(), job_id, library_id),
    )


def _outstanding(conn: sqlite3.Connection, library_id: int) -> tuple[int, int]:
    row = conn.execute(
        "SELECT COUNT(*), IFNULL(SUM(size), 0) FROM files "
        "WHERE library_id=? AND hash_state='pending' AND presence='present'",
        (library_id,),
    ).fetchone()
    return int(row[0]), int(row[1])


def run_scan(ctx: JobContext, library_id: int, options: ScanOptions) -> dict[str, Any]:
    """Run or continue a scan. Returns the summary shown when it finishes."""
    library = Library.load(ctx.conn, library_id)
    try:
        if ctx.checkpoint.get("phase") != "hash":
            discover(ctx, library, options)
            library = Library.load(ctx.conn, library_id)  # mounts may have been learned
        files, size = _outstanding(ctx.conn, library_id)
        done = ctx.checkpoint.setdefault("hash", new_hash_stats())
        forget_retryable(done)
        total = files + done["files"] + done["errors"]
        hash_pending(
            ctx,
            library,
            options,
            _pending_in_library(ctx.conn, library_id),
            total_files=total,
            total_bytes=size + done["bytes"],
        )
    except LibraryOffline as exc:
        with ctx.tx() as conn:
            conn.execute(
                "UPDATE libraries SET availability='unavailable', availability_note=? WHERE id=?",
                (str(exc), library_id),
            )
        if ctx.checkpoint.get("phase") == "hash":
            raise  # it dropped part way, so let the job fail and be retried from here
        ctx.log(f"Skipped: {exc}", "warning")
        return {"outcome": "unavailable", "reason": str(exc)}

    ctx.progress(phase="finish", current=None, done=total, total=total)
    with ctx.tx() as conn:
        set_count = sets.rebuild(conn, library_id)
        refresh_library(conn, library_id, ctx.job_id)
    summary = {
        "outcome": "scanned",
        **ctx.checkpoint["stats"],
        **_hash_summary(ctx),
        "sets": set_count,
    }
    return summary


def _hash_summary(ctx: JobContext) -> dict[str, int]:
    return {f"hashed_{k}": ctx.checkpoint["hash"][k] for k in ("files", "bytes", "quick", "errors")}


def run_retry(ctx: JobContext, library_id: int, options: ScanOptions) -> dict[str, Any]:
    """Hash only the files chosen with "Retry" from an earlier job's failed list."""
    library = Library.load(ctx.conn, library_id)
    online, reason = storage.is_online(library.path, expect_files=True)
    if not online:
        raise LibraryOffline(reason)
    row = ctx.conn.execute(
        "SELECT COUNT(*), IFNULL(SUM(f.size), 0) FROM job_targets t JOIN files f ON f.id=t.file_id "
        "WHERE t.job_id=?",
        (ctx.job_id,),
    ).fetchone()
    forget_retryable(ctx.checkpoint.setdefault("hash", new_hash_stats()))
    items = _pending_by_id(ctx.conn, library_id, ctx.job_id)
    hash_pending(ctx, library, options, items, total_files=row[0], total_bytes=row[1])
    with ctx.tx() as conn:
        set_count = sets.rebuild(conn, library_id)
        refresh_library(conn, library_id, None)
    return {"outcome": "retried", **_hash_summary(ctx), "sets": set_count}
