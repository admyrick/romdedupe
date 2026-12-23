"""Find out what kind of drive a folder is on, and whether it is really there."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import NamedTuple

_NETWORK_FS = {"nfs", "nfs4", "cifs", "smb3", "smbfs", "fuse.sshfs", "afpfs", "9p", "virtiofs"}


class Drive(NamedTuple):
    kind: str
    """``hdd``, ``ssd``, ``network`` or ``unknown``."""
    fs: str
    read_only: bool


def _unescape(field: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), field)


def _mount_for(path: Path) -> tuple[str, str, str, str] | None:
    """Return (device number, options, fs type, source) of the mount holding ``path``."""
    try:
        lines = Path("/proc/self/mountinfo").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    best: tuple[int, tuple[str, str, str, str]] | None = None
    for line in lines.splitlines():
        left, _, right = line.partition(" - ")
        lf, rf = left.split(" "), right.split(" ")
        if len(lf) < 6 or len(rf) < 2:
            continue
        point = _unescape(lf[4])
        if path.is_relative_to(point) and (best is None or len(point) >= best[0]):
            best = (len(point), (lf[2], lf[5], rf[0], rf[1]))
    return best[1] if best else None


def _rotational(device: str) -> bool | None:
    base = Path(f"/sys/dev/block/{device}")
    for candidate in (base / "queue/rotational", base / "../queue/rotational"):
        try:
            return candidate.read_text().strip() == "1"
        except OSError:
            continue
    return None


def inspect(path: Path) -> Drive:
    """Describe the drive behind an already resolved folder.

    Never raises, and never touches the folder itself, which could hang on a dead share.
    """
    mount = _mount_for(path)
    if mount is None:
        return Drive("unknown", sys.platform, not os.access(path, os.W_OK))
    device, options, fs, source = mount
    read_only = "ro" in options.split(",")
    if fs in _NETWORK_FS:
        return Drive("network", fs, read_only)
    spinning = _rotational(device)
    if spinning is None and source.startswith("/dev/"):
        # Btrfs, common on Synology, reports a made-up device number; follow its source instead.
        try:
            real = os.stat(source).st_rdev
            spinning = _rotational(f"{os.major(real)}:{os.minor(real)}")
        except OSError:
            pass
    kind = "unknown" if spinning is None else ("hdd" if spinning else "ssd")
    return Drive(kind, fs, read_only)


def reader_threads(drive: Drive, configured: int) -> int:
    """How many files to read at once. ``configured`` of 0 means decide from the drive."""
    if configured:
        return configured
    cores = os.cpu_count() or 1
    # One reader on a spinning disk: two would make the head seek between files.
    return {"hdd": 1, "network": 2, "ssd": min(4, cores)}.get(drive.kind, min(2, cores))


def is_online(root: Path, expect_files: bool) -> tuple[bool, str]:
    """Check that a library's drive is mounted. Returns (online, reason if not).

    Docker leaves an empty folder where an unplugged drive used to be, so a folder that
    held files and is now completely empty counts as offline, not as emptied.
    """
    try:
        with os.scandir(root) as entries:
            empty = next(entries, None) is None
    except FileNotFoundError:
        return False, "The folder is not there"
    except OSError as exc:
        return False, f"The folder can't be opened: {exc.strerror}"
    if empty and expect_files:
        return False, "The folder is empty, but it had files before. Is the drive connected?"
    return True, ""
