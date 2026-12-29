"""Path safety and comparison helpers. Every path the app touches goes through here."""

from __future__ import annotations

import os
import unicodedata
from collections.abc import Iterable
from fnmatch import fnmatchcase
from pathlib import Path

_SKIP_NAMES = {
    "@eadir", "#recycle", "#snapshot", "@tmp", "@sharebin", "$recycle.bin",
    "system volume information", "lost+found", ".trashes", ".trash-1000", ".spotlight-v100",
    ".fseventsd", ".temporaryitems", ".ds_store", "thumbs.db", "desktop.ini", ".git",
    ".romdedupe-quarantine",
}  # fmt: skip


class PathNotAllowed(ValueError):
    """The path is outside the folders this app may use."""


def is_system_junk(name: str) -> bool:
    """True for files and folders created by a NAS or operating system."""
    return name.lower() in _SKIP_NAMES or name.startswith("._")


def path_key(rel_path: str) -> str:
    """Comparison key that ignores case and macOS/Linux Unicode differences."""
    return unicodedata.normalize("NFC", rel_path).casefold()


def resolve_inside(path: str | os.PathLike[str], roots: Iterable[Path]) -> Path:
    """Resolve symlinks and ``..``, then insist the result is inside a configured root."""
    raw = os.fspath(path)
    if not raw or "\0" in raw:
        raise PathNotAllowed("Choose a folder")
    if not os.path.isabs(raw):
        raise PathNotAllowed("Use a full path")
    resolved = Path(os.path.realpath(raw))
    for root in roots:
        if resolved.is_relative_to(os.path.realpath(root)):
            return resolved
    raise PathNotAllowed(f"{raw} is outside the folders this app is allowed to use")


def overlaps(a: Path, b: Path) -> bool:
    """True if one path is the other, or contains it."""
    return a.is_relative_to(b) or b.is_relative_to(a)


def _identity(path: Path) -> tuple[int, int] | None:
    """Device and inode, which stay the same whichever path leads to a folder."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_dev, st.st_ino) if st.st_ino else None


def same_place(a: Path, b: Path, roots: Iterable[Path]) -> bool:
    """Like :func:`overlaps`, but also catches one folder mounted under two paths.

    NAS systems often show a drive in several places. Comparing only the text of the paths
    would let the same files in twice.
    """
    if overlaps(a, b):
        return True
    limits = [Path(os.path.realpath(r)) for r in roots]

    def chain(path: Path) -> list[Path]:
        # Stop below the root itself: every library shares that.
        return [
            p for p in (path, *path.parents) if any(p != r and p.is_relative_to(r) for r in limits)
        ]

    one, two = _identity(a), _identity(b)
    return (one is not None and one in map(_identity, chain(b))) or (
        two is not None and two in map(_identity, chain(a))
    )


class PatternSet:
    """Include and exclude patterns, matched without regard to case.

    A pattern without a slash is tested against every folder and file name in the path
    (``hacks``, ``*.sav``). A pattern with a slash is tested against the path from the
    library root (``psx/demos/*``).
    """

    def __init__(self, include: Iterable[str] = (), exclude: Iterable[str] = ()) -> None:
        self._include = [path_key(p.strip().strip("/")) for p in include if p.strip(" /")]
        self._exclude = [path_key(p.strip().strip("/")) for p in exclude if p.strip(" /")]

    @staticmethod
    def _hit(patterns: list[str], key: str) -> bool:
        names = key.split("/")
        for pattern in patterns:
            if "/" in pattern:
                if fnmatchcase(key, pattern) or key.startswith(pattern + "/"):
                    return True
            elif any(fnmatchcase(name, pattern) for name in names):
                return True
        return False

    def excluded(self, rel_path: str) -> bool:
        """True if a file or folder should be skipped."""
        return bool(self._exclude) and self._hit(self._exclude, path_key(rel_path))

    def wants_file(self, rel_path: str) -> bool:
        """True if a file passes both lists."""
        if self.excluded(rel_path):
            return False
        return not self._include or self._hit(self._include, path_key(rel_path))
