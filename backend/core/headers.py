"""Detection of dumper headers that sit in front of the real ROM data.

DAT files usually list hashes of the data *without* these headers, so both versions
are stored.
"""

from __future__ import annotations

from typing import NamedTuple

HEAD_BYTES = 512
"""How much of a file must be buffered before :func:`detect` can decide."""

_SNES_EXTS = frozenset({"sfc", "smc", "swc", "fig"})


class Header(NamedTuple):
    kind: str
    size: int


def detect(head: bytes, total_size: int, ext: str) -> Header | None:
    """Return the header at the start of a ROM, if there is one.

    ``head`` holds the first :data:`HEAD_BYTES` bytes, or the whole file if shorter.
    """
    found: Header | None = None
    if head.startswith(b"NES\x1a"):
        found = Header("ines", 16)
    elif head.startswith(b"FDS\x1a"):
        found = Header("fds", 16)
    elif head.startswith(b"LYNX") and ext in ("lnx", "lyx"):
        found = Header("lynx", 64)
    elif head[1:10] == b"ATARI7800":
        found = Header("a7800", 128)
    elif ext in _SNES_EXTS and total_size % 1024 == 512:
        # Copier headers have no reliable magic. SNES ROMs are always whole kilobytes, so
        # 512 spare bytes are the accepted test.
        found = Header("snes_copier", 512)
    return found if found and total_size > found.size else None
