"""Walk a library without following symlinks, coping with flaky network shares."""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from backend.core.errors import describe, is_transient
from backend.core.formats import extension
from backend.core.paths import PatternSet, is_system_junk


@dataclass(slots=True)
class Entry:
    """One file found on disk. ``rel_path`` always uses forward slashes."""

    rel_path: str
    name: str
    ext: str
    size: int
    mtime_ns: int
    dev: int
    inode: int


def _device(path: str) -> int:
    return os.stat(path, follow_symlinks=False).st_dev


@dataclass
class Walker:
    """Iterate over batches of matching files, noting everything that was left out."""

    root: Path
    extensions: frozenset[str]
    patterns: PatternSet
    stop: Callable[[], None]
    known_mounts: frozenset[str] = frozenset()
    device_of: Callable[[str], int] = _device
    batch_size: int = 500

    ignored: int = 0
    symlinks: int = 0
    failed_dirs: list[tuple[str, str]] = field(default_factory=list)
    """Folders that could not be listed. Their files are unknown, not missing."""
    bad_names: list[str] = field(default_factory=list)
    mounts: set[str] = field(default_factory=set)
    offline_mounts: set[str] = field(default_factory=set)

    def _list(self, rel_dir: str) -> list[os.DirEntry[str]]:
        path = os.path.join(self.root, rel_dir) if rel_dir else str(self.root)
        for attempt in range(3):
            try:
                with os.scandir(path) as entries:
                    return sorted(entries, key=lambda e: e.name)
            except OSError as exc:
                if attempt == 2 or not is_transient(exc):
                    raise
                self.stop()
                time.sleep(0.5 * 2**attempt)
        return []

    def __iter__(self) -> Iterator[list[Entry]]:
        batch: list[Entry] = []
        stack: list[tuple[str, int]] = [("", self.device_of(str(self.root)))]
        while stack:
            self.stop()
            rel_dir, parent_dev = stack.pop()
            try:
                entries = self._list(rel_dir)
                dev = self.device_of(os.path.join(self.root, rel_dir)) if rel_dir else parent_dev
            except OSError as exc:
                self.failed_dirs.append((rel_dir, describe(exc)))
                continue
            if rel_dir and dev != parent_dev:
                self.mounts.add(rel_dir)
            if rel_dir in self.known_mounts and (dev == parent_dev or not entries):
                # A drive was mounted here last time and now it is not.
                self.offline_mounts.add(rel_dir)
                self.mounts.add(rel_dir)
                continue
            subdirs = []
            for entry in entries:
                if is_system_junk(entry.name):
                    continue
                rel = f"{rel_dir}/{entry.name}" if rel_dir else entry.name
                try:
                    entry.name.encode("utf-8")
                except UnicodeEncodeError:
                    self.bad_names.append(rel.encode("utf-8", "replace").decode())
                    continue
                try:
                    if entry.is_symlink() or getattr(entry, "is_junction", bool)():
                        self.symlinks += 1
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if not self.patterns.excluded(rel):
                            subdirs.append((rel, dev))
                        continue
                    ext = extension(entry.name)
                    if ext not in self.extensions or not self.patterns.wants_file(rel):
                        self.ignored += 1
                        continue
                    st = entry.stat(follow_symlinks=False)
                except OSError as exc:
                    self.failed_dirs.append((rel, describe(exc)))
                    continue
                batch.append(
                    Entry(rel, entry.name, ext, st.st_size, st.st_mtime_ns, st.st_dev, st.st_ino)
                )
                if len(batch) >= self.batch_size:
                    yield batch
                    batch = []
                    self.stop()
            stack.extend(reversed(subdirs))
        # A mount whose folder vanished altogether is never visited above.
        for mount in self.known_mounts - self.mounts:
            if not os.path.isdir(os.path.join(self.root, mount)):
                self.offline_mounts.add(mount)
                self.mounts.add(mount)
        if batch:
            yield batch
