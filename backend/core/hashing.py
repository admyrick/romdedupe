"""CRC32, MD5 and SHA1 in a single pass, with and without a dumper header."""

from __future__ import annotations

import hashlib
import os
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from backend.core import headers

CHUNK = 1024 * 1024
_SAMPLE = 64 * 1024

StopCheck = Callable[[int], None]
"""Called between chunks with the bytes just read. Raises ``StopRequested`` to give up the file."""


@dataclass(slots=True)
class HashResult:
    """One row for the ``hashes`` table."""

    size: int
    crc32: str | None
    md5: str | None
    sha1: str | None
    member: str = ""
    source: str = "content"
    chd_raw_sha1: str | None = None
    header_kind: str | None = None
    header_size: int = 0
    nh_crc32: str | None = None
    nh_md5: str | None = None
    nh_sha1: str | None = None


class _Triple:
    __slots__ = ("crc", "md5", "sha1")

    def __init__(self) -> None:
        self.crc = 0
        self.md5 = hashlib.md5(usedforsecurity=False)
        self.sha1 = hashlib.sha1(usedforsecurity=False)

    def update(self, data: Any) -> None:
        self.crc = zlib.crc32(data, self.crc)
        self.md5.update(data)
        self.sha1.update(data)

    def digests(self) -> tuple[str, str, str]:
        return f"{self.crc:08x}", self.md5.hexdigest(), self.sha1.hexdigest()


class StreamHasher:
    """Feed it a ROM in chunks of any size, then call :meth:`finish`.

    The full size must be known up front, because it is the only way to recognise a SNES
    copier header. Archives list it in their directory.
    """

    def __init__(self, total_size: int, ext: str) -> None:
        self._total = total_size
        self._ext = ext
        self._full = _Triple()
        self._bare: _Triple | None = None
        self._header: headers.Header | None = None
        self._head: bytearray | None = bytearray()
        self.seen = 0

    def feed(self, data: Any) -> None:
        self.seen += len(data)
        self._full.update(data)
        if self._head is None:
            if self._bare:
                self._bare.update(data)
            return
        self._head += data
        if len(self._head) >= headers.HEAD_BYTES:
            self._decide()

    def _decide(self) -> None:
        head, self._head = self._head or bytearray(), None
        first = bytes(head[: headers.HEAD_BYTES])
        self._header = headers.detect(first, self._total, self._ext)
        if self._header:
            self._bare = _Triple()
            self._bare.update(memoryview(head)[self._header.size :])

    def finish(self, member: str = "") -> HashResult:
        if self._head is not None:
            self._decide()
        crc, md5, sha1 = self._full.digests()
        result = HashResult(size=self.seen, crc32=crc, md5=md5, sha1=sha1, member=member)
        if self._header and self._bare:
            result.header_kind, result.header_size = self._header
            result.nh_crc32, result.nh_md5, result.nh_sha1 = self._bare.digests()
        return result


def hash_open_file(fh: Any, size: int, ext: str, stop: StopCheck) -> HashResult:
    """Hash an open, unbuffered binary file from its start."""
    hasher = StreamHasher(size, ext)
    buffer = bytearray(min(CHUNK, max(size, 1)))
    view = memoryview(buffer)
    fh.seek(0)
    while count := fh.readinto(buffer):
        hasher.feed(view[:count])
        stop(count)
    return hasher.finish()


def quick_signature(fh: Any, size: int) -> str:
    """Hash three 64 KB samples plus the size.

    Used only to tell "the NAS touched the modified time" from "the file changed". Never
    used as evidence that two files are duplicates.
    """
    digest = hashlib.sha1(str(size).encode(), usedforsecurity=False)
    for offset in sorted({0, max(0, size // 2 - _SAMPLE // 2), max(0, size - _SAMPLE)}):
        fh.seek(offset)
        digest.update(fh.read(_SAMPLE))
    return digest.hexdigest()


def drop_cache(fh: Any) -> None:
    """Tell Linux we're done with these pages, so a scan doesn't evict the NAS's own cache."""
    if hasattr(os, "posix_fadvise"):
        try:
            os.posix_fadvise(fh.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        except OSError:
            pass
