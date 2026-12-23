"""Hash every file inside a zip, 7z or rar without writing anything to disk."""

from __future__ import annotations

import lzma
import zipfile
import zlib
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

import py7zr
import rarfile
from py7zr.io import Py7zIO, WriterFactory

from backend.core.errors import StopRequested, UnreadableFile
from backend.core.formats import extension
from backend.core.hashing import CHUNK, HashResult, StopCheck, StreamHasher, hash_open_file

_JUNK_NAMES = {".ds_store", "thumbs.db", "desktop.ini"}


def _is_junk(member: str) -> bool:
    parts = member.replace("\\", "/").split("/")
    return "__MACOSX" in parts or parts[-1].lower() in _JUNK_NAMES or parts[-1].startswith("._")


def _printable(name: str) -> str:
    """SQLite can't store lone surrogates, which badly encoded member names may contain."""
    return name.encode("utf-8", "replace").decode("utf-8")


def _unique_names(results: Iterable[HashResult]) -> list[HashResult]:
    """Archives may legally hold two members with one name; number the later ones."""
    seen: Counter[str] = Counter()
    out = []
    for result in results:
        seen[result.member] += 1
        if seen[result.member] > 1:
            result.member = f"{result.member}#{seen[result.member]}"
        out.append(result)
    return out


def hash_members(path: Path, kind: str, stop: StopCheck) -> list[HashResult]:
    """Hash each member of an archive. Raises :class:`UnreadableFile` if it is damaged."""
    reader = {"zip": _hash_zip, "7z": _hash_7z, "rar": _hash_rar}[kind]
    results = _unique_names(reader(path, stop))
    if not results:
        # Some readers accept a cut-off archive and simply list nothing.
        raise UnreadableFile("The archive is empty or cut short")
    return results


def _hash_zip(path: Path, stop: StopCheck) -> list[HashResult]:
    results = []
    try:
        with zipfile.ZipFile(path) as archive:
            for info in archive.infolist():
                if info.is_dir() or _is_junk(info.filename):
                    continue
                if info.flag_bits & 0x1:
                    raise UnreadableFile("Zip is password protected")
                hasher = StreamHasher(info.file_size, extension(info.filename))
                with archive.open(info) as member:
                    while chunk := member.read(CHUNK):
                        hasher.feed(chunk)
                        stop(len(chunk))
                results.append(hasher.finish(_printable(info.filename)))
    except NotImplementedError as exc:
        raise UnreadableFile(f"Zip uses a compression method that can't be read: {exc}") from exc
    except (zipfile.BadZipFile, zlib.error, lzma.LZMAError, EOFError) as exc:
        raise UnreadableFile(f"Zip is damaged: {exc}") from exc
    return results


class _HashSink(Py7zIO):
    """Receives one decompressed 7z member and keeps only its hashes."""

    def __init__(self, hasher: StreamHasher, stop: StopCheck) -> None:
        self.hasher = hasher
        self._stop = stop

    def write(self, s: bytes | bytearray) -> int:
        self.hasher.feed(s)
        self._stop(len(s))
        return len(s)

    def read(self, size: int | None = None) -> bytes:
        return b""

    def seek(self, offset: int, whence: int = 0) -> int:
        return 0

    def flush(self) -> None:
        return None

    def size(self) -> int:
        return self.hasher.seen


class _SinkFactory(WriterFactory):
    def __init__(self, sizes: dict[str, int], stop: StopCheck) -> None:
        self._sizes = sizes
        self._stop = stop
        self.sinks: list[tuple[str, _HashSink]] = []

    def create(self, filename: str) -> Py7zIO:
        sink = _HashSink(
            StreamHasher(self._sizes.get(filename, 0), extension(filename)), self._stop
        )
        self.sinks.append((filename, sink))
        return sink


def _hash_7z(path: Path, stop: StopCheck) -> list[HashResult]:
    try:
        with py7zr.SevenZipFile(path) as archive:
            if archive.needs_password():
                raise UnreadableFile("7z is password protected")
            members = [m for m in archive.list() if not m.is_directory]
            factory = _SinkFactory({m.filename: m.uncompressed for m in members}, stop)
            archive.extractall(factory=factory)
    except (StopRequested, UnreadableFile, MemoryError):
        raise
    except OSError as exc:
        if exc.errno is not None:
            raise  # a real disk or network error, not a damaged archive
        raise UnreadableFile(f"7z is damaged: {exc}") from exc
    except py7zr.UnsupportedCompressionMethodError as exc:
        raise UnreadableFile("7z uses a compression method that can't be read") from exc
    except Exception as exc:  # py7zr lets many internal errors escape on damaged input
        stop(0)  # a stop raised inside py7zr can surface as another exception type
        raise UnreadableFile(f"7z is damaged: {exc or type(exc).__name__}") from exc

    results = [
        sink.hasher.finish(_printable(name)) for name, sink in factory.sinks if not _is_junk(name)
    ]
    found = {name for name, _ in factory.sinks}
    for member in members:  # empty members never reach the factory
        if member.filename not in found and not _is_junk(member.filename):
            if member.uncompressed:
                raise UnreadableFile(f"7z member could not be read: {member.filename}")
            results.append(StreamHasher(0, "").finish(_printable(member.filename)))
    return results


def _hash_rar(path: Path, stop: StopCheck) -> list[HashResult]:
    results = []
    try:
        with rarfile.RarFile(path) as archive:
            for info in archive.infolist():
                if not info.is_file() or _is_junk(info.filename):
                    continue
                if info.needs_password():
                    raise UnreadableFile("RAR is password protected")
                hasher = StreamHasher(info.file_size, extension(info.filename))
                with archive.open(info) as member:
                    while chunk := member.read(CHUNK):
                        hasher.feed(chunk)
                        stop(len(chunk))
                results.append(hasher.finish(_printable(info.filename)))
    except rarfile.NeedFirstVolume:
        # Part 2 or later of a split archive. Its contents belong to part 1, so record the
        # part itself as an ordinary file.
        with open(path, "rb", buffering=0) as fh:
            return [hash_open_file(fh, path.stat().st_size, "rar", stop)]
    except rarfile.RarCannotExec as exc:
        raise UnreadableFile("Compressed RAR files need the 'unar' or 'unrar' program") from exc
    except rarfile.PasswordRequired as exc:
        raise UnreadableFile("RAR is password protected") from exc
    except rarfile.Error as exc:
        raise UnreadableFile(f"RAR is damaged: {exc}") from exc
    return results
