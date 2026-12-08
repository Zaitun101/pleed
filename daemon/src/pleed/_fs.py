"""File-system helpers that behave the same on Windows as on POSIX."""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

__all__ = ["file_lock", "replace"]

REPLACE_RETRY_S = 2.0
_WINDOWS = os.name == "nt"


def replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
    """``os.replace``, retried for a moment on Windows while ``dst`` is open elsewhere.

    POSIX replaces a file that another process is reading. Windows refuses (``PermissionError``,
    access denied) while any handle on the target lacks delete sharing, which is every file Python,
    an editor or a virus scanner has open, if only for a few milliseconds: a reader of
    ``session.json`` in the daemon, ``pleed status`` reading the same file, Defender scanning a fresh
    transcript. The replace succeeds as soon as that handle is closed.
    """
    if not _WINDOWS:
        os.replace(src, dst)
        return
    deadline = time.monotonic() + REPLACE_RETRY_S
    delay = 0.002
    while True:
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 0.05)


@contextmanager
def file_lock(path: Path) -> Iterator[None]:
    """Exclusive cross-process lock on ``path`` (created if missing), held for the block.

    POSIX: ``flock``. Windows: ``msvcrt.locking`` on the file's first byte (a byte-range lock
    the OS drops when the handle closes or the process dies, like ``flock``), retried until free.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if os.name == "nt":
            _lock_windows(fd)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # closing the descriptor releases the lock


def _lock_windows(fd: int) -> None:
    """Block until this process holds the byte-range lock on byte 0 of ``fd``.

    ``LK_LOCK`` gives up after 10 one-second tries and raises; the holders here keep the lock for
    milliseconds, so a short non-blocking retry loop without a deadline is the closer match to
    ``flock``'s plain blocking wait.
    """
    import msvcrt

    while True:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return
        except OSError:
            time.sleep(0.01)
