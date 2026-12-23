"""Read hashes from a CHD header without decompressing it.

The SHA1 in the header describes the CHD's whole logical image. For a CD that image
includes subchannel data and padding, so it never equals the per-track hashes that
Redump lists. It does match MAME's CHD entries, and ``raw_sha1`` matches a plain ISO for
images made with ``createdvd``.
"""

from __future__ import annotations

import struct
from typing import NamedTuple

from backend.core.errors import UnreadableFile

_MAGIC = b"MComprHD"
_NONE = bytes(20)


class ChdInfo(NamedTuple):
    version: int
    logical_bytes: int
    sha1: str
    raw_sha1: str | None
    parent_sha1: str | None


def read_header(head: bytes) -> ChdInfo:
    """Parse the first 124 bytes of a CHD file, versions 3 to 5."""
    if not head.startswith(_MAGIC) or len(head) < 16:
        raise UnreadableFile("Not a valid CHD file: the header is missing")
    version = struct.unpack_from(">I", head, 12)[0]
    layout = {  # version: (size field, sha1, raw sha1, parent sha1)
        3: (28, 80, None, 100),
        4: (28, 48, 88, 68),
        5: (32, 84, 64, 104),
    }.get(version)
    if layout is None:
        raise UnreadableFile(f"CHD version {version} is not supported; convert it with chdman")
    if len(head) < 124 and len(head) < max(o for o in layout if o) + 20:
        raise UnreadableFile("CHD header is cut short")
    size_at, sha_at, raw_at, parent_at = layout

    def digest(offset: int | None) -> str | None:
        if offset is None:
            return None
        value = head[offset : offset + 20]
        return None if value == _NONE else value.hex()

    sha1 = digest(sha_at)
    if sha1 is None:
        raise UnreadableFile("CHD header has no SHA1; it may be an unfinished conversion")
    return ChdInfo(
        version=version,
        logical_bytes=struct.unpack_from(">Q", head, size_at)[0],
        sha1=sha1,
        raw_sha1=digest(raw_at),
        parent_sha1=digest(parent_at),
    )
