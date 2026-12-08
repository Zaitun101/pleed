"""Child-process helpers shared by the queue (pipeline jobs), the hooks (run-command) and the
short helper commands the daemon runs.

POSIX: a long-lived child leads its own process group (``start_new_session``) and is killed with
the whole group. Windows has no process groups to signal: each such child is put in a Job Object
right after it starts, and killing it terminates the job, which holds everything it started (a
venv's ``python.exe`` is a launcher whose real interpreter is its child, so killing only the
launcher would leave the job running). Children never open a console window: the service runs
the daemon without one, and a console child would flash a window on the desktop.
"""

from __future__ import annotations

import contextlib
import logging
import os
import signal
import subprocess
import sys
import weakref
from pathlib import Path
from typing import Any

from pleed import _fs

__all__ = [
    "alive",
    "child_options",
    "kill_group_of_file",
    "kill_tree",
    "no_window",
    "python_child_env",
    "reap",
    "track",
    "write_pid_file",
]

log = logging.getLogger(__name__)

_WINDOWS = sys.platform == "win32"


def no_window() -> dict[str, Any]:
    """``subprocess`` keyword arguments for a short helper command: no console window on Windows."""
    if _WINDOWS:
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def python_child_env() -> dict[str, str]:
    """Environment for a pleed Python child whose output is read as UTF-8: on Windows a pipe
    otherwise uses the ANSI code page, which cannot carry every name or path (an emoji in a call
    title, Cyrillic on a Western system) and turns a print of one into a crash."""
    return {**os.environ, "PYTHONIOENCODING": "utf-8"}


def child_options() -> dict[str, Any]:
    """``Popen`` keyword arguments for a child that ``kill_tree`` may have to kill with its tree.
    Call ``track(proc)`` right after the start."""
    if _WINDOWS:
        return {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


# Windows: the Job Object of each tracked child, closed when the Popen object goes away.
_jobs: weakref.WeakKeyDictionary[subprocess.Popen, int] = weakref.WeakKeyDictionary()


def track(proc: subprocess.Popen) -> None:
    """Windows: put the child in a Job Object of its own, so ``kill_tree`` reaches everything it
    starts from now on. A no-op elsewhere (the process group does that)."""
    if not _WINDOWS:
        return
    job = _win.create_job()
    if not job:
        return
    if not _win.assign(job, int(proc._handle)):  # type: ignore[attr-defined]
        _win.close(job)
        return
    _jobs[proc] = job
    weakref.finalize(proc, _win.close, job)


def kill_tree(proc: subprocess.Popen) -> None:
    """Kill the child and everything it started: its process group on POSIX, its Job Object on
    Windows (only the child itself when it was never tracked)."""
    if not _WINDOWS:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        return
    job = _jobs.get(proc)
    if job:
        _win.terminate(job)
    with contextlib.suppress(OSError):
        proc.kill()


def reap(proc: subprocess.Popen) -> None:
    """Collect a killed child; a grandchild that left the group may hold the pipes open."""
    try:
        proc.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()


def kill_group_of_file(pid_file: Path) -> None:
    """Kill the process group whose leader's pid is written in ``pid_file`` (then remove the file).

    For a child that leads a group of its own, out of reach of the parent's kill (the hooks'
    run-command inside a pipeline process): whoever kills the parent calls this too. On Windows
    that child is inside the parent's Job Object (children join their parent's job), so killing
    the parent's tree already ended it; a pid alone is not safe to kill there (no group, and the
    pid may belong to an unrelated process by now), so only the file is removed.
    """
    try:
        pid = int(pid_file.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return
    pid_file.unlink(missing_ok=True)
    if os.name == "posix" and pid > 1:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pid, signal.SIGKILL)


def write_pid_file(pid_file: Path, pid: int) -> None:
    """Write ``pid`` for ``kill_group_of_file``, atomically (temp file + rename): a reader never sees
    an empty or half-written pid. A failure is not fatal: only the kill-on-stop loses its target."""
    tmp = pid_file.with_name(f".{pid_file.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(str(pid), encoding="utf-8")
        _fs.replace(tmp, pid_file)
    except OSError:
        log.warning("could not write %s", pid_file)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


def alive(pid: int) -> bool:
    """Whether a process with this pid exists (and, on Windows, has not exited yet)."""
    if pid <= 0:
        return False
    if _WINDOWS:
        return _win.alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class _Win:
    """The few kernel32 calls the helpers need, loaded on first use (Windows only)."""

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259

    def __init__(self) -> None:
        self._k32: Any = None

    @property
    def k32(self) -> Any:
        if self._k32 is None:
            import ctypes
            from ctypes import wintypes

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateJobObjectW.restype = wintypes.HANDLE
            k32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
            k32.AssignProcessToJobObject.restype = wintypes.BOOL
            k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            k32.TerminateJobObject.restype = wintypes.BOOL
            k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
            k32.CloseHandle.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.GetExitCodeProcess.restype = wintypes.BOOL
            k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            self._k32 = k32
        return self._k32

    def create_job(self) -> int:
        return self.k32.CreateJobObjectW(None, None) or 0

    def assign(self, job: int, process_handle: int) -> bool:
        return bool(self.k32.AssignProcessToJobObject(job, process_handle))

    def terminate(self, job: int) -> None:
        self.k32.TerminateJobObject(job, 1)

    def close(self, handle: int) -> None:
        self.k32.CloseHandle(handle)

    def alive(self, pid: int) -> bool:
        from ctypes import byref, wintypes

        handle = self.k32.OpenProcess(self.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False  # gone (or not ours to look at, which for our own children means gone)
        try:
            code = wintypes.DWORD()
            if not self.k32.GetExitCodeProcess(handle, byref(code)):
                return False
            return code.value == self.STILL_ACTIVE
        finally:
            self.k32.CloseHandle(handle)


_win = _Win()
