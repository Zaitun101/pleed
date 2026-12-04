"""The Windows branches of the small OS helpers, driven through fakes so they run on every OS:
the retried replace, the pairing-file lock, and the Job Objects behind ``track`` / ``kill_tree``."""

from __future__ import annotations

import gc
import os
import sys
import types

import pytest

from pleed import _fs, _proc
from pleed.server import auth

# ---- _fs.replace -------------------------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def windows_replace(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(_fs, "_WINDOWS", True)
    monkeypatch.setattr(_fs, "time", types.SimpleNamespace(monotonic=clock.monotonic, sleep=clock.sleep))

    def install(failures: int | None):
        calls: list[tuple[str, str]] = []

        def replace(src, dst):
            calls.append((str(src), str(dst)))
            if failures is None or len(calls) <= failures:
                raise PermissionError(13, "Access is denied", str(dst))

        monkeypatch.setattr(_fs.os, "replace", replace)
        return calls

    return clock, install


def test_replace_retries_while_the_target_is_open_elsewhere(windows_replace):
    clock, install = windows_replace
    calls = install(failures=3)
    _fs.replace("a.tmp", "a.json")
    assert len(calls) == 4
    assert calls[-1] == ("a.tmp", "a.json")
    assert clock.sleeps == sorted(clock.sleeps)  # backs off
    assert max(clock.sleeps) <= 0.05


def test_replace_gives_up_after_the_deadline_with_the_error(windows_replace):
    clock, install = windows_replace
    calls = install(failures=None)
    with pytest.raises(PermissionError):
        _fs.replace("a.tmp", "a.json")
    assert clock.now >= _fs.REPLACE_RETRY_S
    assert clock.now < _fs.REPLACE_RETRY_S + 0.1
    assert len(calls) > 3


def test_replace_does_not_retry_other_errors(windows_replace):
    _, install = windows_replace
    install(failures=0)

    def missing(src, dst):
        raise FileNotFoundError(2, "gone", str(src))

    _fs.os.replace = missing  # restored by monkeypatch (install replaced it first)
    with pytest.raises(FileNotFoundError):
        _fs.replace("a.tmp", "a.json")


def test_replace_off_windows_is_os_replace(tmp_path, monkeypatch):
    monkeypatch.setattr(_fs, "_WINDOWS", False)
    (tmp_path / "a").write_text("new", encoding="utf-8")
    (tmp_path / "b").write_text("old", encoding="utf-8")
    _fs.replace(tmp_path / "a", tmp_path / "b")
    assert (tmp_path / "b").read_text(encoding="utf-8") == "new"
    assert not (tmp_path / "a").exists()


# ---- the pairing-file lock on Windows ----------------------------------------------------------


def test_lock_windows_retries_until_byte_0_is_locked(tmp_path, monkeypatch):
    calls: list[tuple[int, int, int, int]] = []

    def locking(fd, mode, nbytes):
        calls.append((fd, mode, nbytes, os.lseek(fd, 0, os.SEEK_CUR)))
        if len(calls) < 3:
            raise OSError(36, "Resource deadlock avoided")  # another process holds it

    fake = types.SimpleNamespace(LK_NBLCK=2, locking=locking)
    monkeypatch.setitem(sys.modules, "msvcrt", fake)
    monkeypatch.setattr(auth.time, "sleep", lambda s: None)
    fd = os.open(tmp_path / "lock", os.O_RDWR | os.O_CREAT)
    try:
        os.write(fd, b"xyz")  # the position moved: the lock must still be on byte 0
        auth._lock_windows(fd)
    finally:
        os.close(fd)
    assert len(calls) == 3
    assert all(mode == fake.LK_NBLCK and nbytes == 1 and pos == 0 for _, mode, nbytes, pos in calls)


# ---- Job Objects: track / kill_tree ------------------------------------------------------------


class FakeWin:
    def __init__(self, *, job: int = 7, assign_ok: bool = True) -> None:
        self.job = job
        self.assign_ok = assign_ok
        self.assigned: list[tuple[int, int]] = []
        self.terminated: list[int] = []
        self.closed: list[int] = []

    def create_job(self) -> int:
        return self.job

    def assign(self, job: int, process_handle: int) -> bool:
        self.assigned.append((job, process_handle))
        return self.assign_ok

    def terminate(self, job: int) -> None:
        self.terminated.append(job)

    def close(self, handle: int) -> None:
        self.closed.append(handle)


class FakeProc:
    def __init__(self, handle: int = 501) -> None:
        self._handle = handle
        self.pid = 4000
        self.killed = 0

    def kill(self) -> None:
        self.killed += 1


@pytest.fixture
def win(monkeypatch) -> FakeWin:
    fake = FakeWin()
    monkeypatch.setattr(_proc, "_WINDOWS", True)
    monkeypatch.setattr(_proc, "_win", fake)
    return fake


def test_track_puts_the_child_in_a_job_and_kill_tree_ends_the_job(win):
    proc = FakeProc()
    _proc.track(proc)
    assert win.assigned == [(7, 501)]
    _proc.kill_tree(proc)
    assert win.terminated == [7]  # the whole tree: the venv launcher's interpreter too
    assert proc.killed == 1


def test_the_job_is_closed_with_the_child(win):
    proc = FakeProc()
    _proc.track(proc)
    del proc
    gc.collect()
    assert win.closed == [7]


def test_an_untracked_child_is_killed_alone(win):
    proc = FakeProc()
    _proc.kill_tree(proc)
    assert win.terminated == []
    assert proc.killed == 1


def test_no_job_when_it_cannot_be_created_or_assigned(win):
    win.job = 0
    proc = FakeProc()
    _proc.track(proc)
    assert win.assigned == []
    win.job, win.assign_ok = 9, False
    other = FakeProc(502)
    _proc.track(other)
    assert win.closed == [9]  # the unused job is not leaked
    _proc.kill_tree(other)
    assert win.terminated == []
    assert other.killed == 1


def test_kill_tree_tolerates_a_child_that_is_already_gone(win):
    proc = FakeProc()

    def gone() -> None:
        raise OSError(5, "Access is denied")

    proc.kill = gone
    _proc.kill_tree(proc)  # no error


def test_track_is_a_no_op_off_windows(monkeypatch):
    fake = FakeWin()
    monkeypatch.setattr(_proc, "_WINDOWS", False)
    monkeypatch.setattr(_proc, "_win", fake)
    _proc.track(FakeProc())
    assert fake.assigned == []


def test_alive_asks_the_process_table_on_windows(win, monkeypatch):
    seen: list[int] = []
    monkeypatch.setattr(win, "alive", lambda pid: seen.append(pid) or pid == 12, raising=False)
    assert _proc.alive(12)
    assert not _proc.alive(13)
    assert not _proc.alive(0)
    assert seen == [12, 13]
