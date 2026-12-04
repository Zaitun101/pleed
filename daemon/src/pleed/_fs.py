"""File-system helpers that behave the same on Windows as on POSIX."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

__all__ = ["read_text", "replace"]

REPLACE_RETRY_S = 2.0
_WINDOWS = os.name == "nt"
_T = TypeVar("_T")


def replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
    """``os.replace``, retried for a moment on Windows while ``dst`` is open elsewhere.

    POSIX replaces a file that another process is reading. Windows refuses (``PermissionError``,
    access denied) while any handle on the target lacks delete sharing, which is every file Python,
    an editor or a virus scanner has open, if only for a few milliseconds: a reader of
    ``session.json`` in the daemon, ``pleed status`` reading the same file, Defender scanning a fresh
    transcript. The replace succeeds as soon as that handle is closed.
    """
    _retry_access(lambda: os.replace(src, dst))


def read_text(path: Path, *, encoding: str) -> str:
    """Read metadata through a brief Windows sharing violation during an atomic replace."""
    return _retry_access(lambda: path.read_text(encoding=encoding))


def _retry_access(operation: Callable[[], _T]) -> _T:
    if not _WINDOWS:
        return operation()
    deadline = time.monotonic() + REPLACE_RETRY_S
    delay = 0.002
    while True:
        try:
            return operation()
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 0.05)
