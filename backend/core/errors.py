"""Exceptions shared by the scanning code."""

from __future__ import annotations

import errno

_TRANSIENT_NAMES = (
    "EIO", "ESTALE", "ETIMEDOUT", "EHOSTDOWN", "EHOSTUNREACH", "ENETDOWN", "ENETUNREACH",
    "ENOTCONN", "ECONNRESET", "ECONNABORTED", "EAGAIN", "EBUSY", "ENODEV", "ENXIO", "EREMOTEIO",
)  # fmt: skip
TRANSIENT_ERRNOS = frozenset(getattr(errno, n) for n in _TRANSIENT_NAMES if hasattr(errno, n))


class StopRequested(Exception):
    """Raised at a safe point when a job was asked to pause, cancel or shut down."""


class LibraryOffline(Exception):
    """The drive or share behind a library is not reachable."""


class UnreadableFile(Exception):
    """The file was read, but its contents are damaged or unsupported. Retrying won't help."""


class FileChanged(Exception):
    """The file was modified while being hashed. Worth another try later."""


def is_transient(exc: BaseException) -> bool:
    """True for errors that often clear by themselves, such as a network share dropping."""
    if isinstance(exc, FileChanged | TimeoutError | ConnectionError):
        return True
    return isinstance(exc, OSError) and exc.errno in TRANSIENT_ERRNOS


def describe(exc: BaseException) -> str:
    """Turn an exception into one readable sentence."""
    if isinstance(exc, PermissionError):
        return "Permission denied. Check that PUID/PGID can read this file."
    if isinstance(exc, OSError) and exc.strerror:
        return f"Could not read the file: {exc.strerror}"
    return str(exc) or type(exc).__name__
