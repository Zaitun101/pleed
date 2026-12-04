"""Task Scheduler service manager: task XML and the schtasks/PowerShell calls (always faked), plus
the stop event on a real Windows machine."""

from __future__ import annotations

import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from pleed import paths
from pleed.queue import KILL_WAIT_S, STOP_GRACE_S
from pleed.service import windows
from pleed.service.base import ServiceError
from pleed.service.windows import EXIT_TIMEOUT_S, REPEAT, TASK_NAME, TaskSchedulerManager

EXE = [sys.executable, "-m", "pleed"]
NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}


class FakeOS:
    """Stands in for ``subprocess.run``: a task scheduler with one optional task."""

    def __init__(self, state: str | None = None) -> None:
        self.state = state  # None: no task; else Ready / Running / Disabled
        self.calls: list[list[str]] = []
        self.xml: str | None = None
        self.fail: dict[str, tuple[int, str]] = {}
        self.stop_after_queries: int | None = None  # a running task stops after this many queries

    def __call__(self, argv, **kwargs):
        assert kwargs.get("check") is False and kwargs.get("capture_output") is True
        exe = Path(argv[0]).name.lower()
        if exe == "powershell.exe":
            self.calls.append(["query"])
            if self.stop_after_queries is not None and self.state == "Running":
                self.stop_after_queries -= 1
                if self.stop_after_queries < 0:
                    self.state = "Ready"
            return subprocess.CompletedProcess(argv, 0, f"{self.state or 'NotInstalled'}\r\n", "")
        assert exe == "schtasks.exe", argv
        verb = argv[1].lstrip("/").lower()
        self.calls.append([verb, *argv[2:]])
        if verb in self.fail:
            rc, err = self.fail[verb]
            return subprocess.CompletedProcess(argv, rc, "", err)
        if verb == "create":
            self.xml = Path(argv[argv.index("/XML") + 1]).read_bytes().decode("utf-16")
            self.state = "Ready"
        elif verb == "run":
            self.state = "Running"
        elif verb == "end":
            if self.state == "Running":
                self.state = "Ready"
        elif verb == "delete":
            self.state = None
        return subprocess.CompletedProcess(argv, 0, "SUCCESS", "")

    def verbs(self) -> list[str]:
        return [c[0] for c in self.calls]


@pytest.fixture
def stops(monkeypatch) -> list[str]:
    asked: list[str] = []

    def request_stop(name=None):
        asked.append("stop")
        return True

    monkeypatch.setattr(windows, "request_stop", request_stop)
    return asked


def manager(fake: FakeOS) -> TaskSchedulerManager:
    return TaskSchedulerManager(run=fake, sleep=lambda s: None)


def task(fake: FakeOS) -> ET.Element:
    assert fake.xml is not None
    return ET.fromstring(fake.xml.split("?>", 1)[1])


def test_task_runs_the_daemon_at_logon_windowless_and_comes_back(stops, tmp_path, monkeypatch):
    monkeypatch.setenv("USERDOMAIN", "PC")  # Windows always sets both; CI on macOS and Linux does not
    monkeypatch.setenv("USERNAME", "sam")
    fake = FakeOS()
    exe_dir = tmp_path / "venv" / "Scripts"
    exe_dir.mkdir(parents=True)
    (exe_dir / "python.exe").write_bytes(b"")
    (exe_dir / "pythonw.exe").write_bytes(b"")
    manager(fake).install([str(exe_dir / "python.exe"), "-m", "pleed"])

    root = task(fake)
    command = root.find("t:Actions/t:Exec/t:Command", NS).text
    arguments = root.find("t:Actions/t:Exec/t:Arguments", NS).text
    assert command == str(exe_dir / "pythonw.exe")  # no console window
    log = str(paths.data_dir() / "daemon.log")
    assert arguments.startswith(f"-m pleed serve --log-file {subprocess.list2cmdline([log])}")
    trigger = root.find("t:Triggers/t:LogonTrigger", NS)
    assert trigger.find("t:UserId", NS).text  # this user only: no admin rights needed
    assert trigger.find("t:Repetition/t:Interval", NS).text == REPEAT
    settings = root.find("t:Settings", NS)
    assert settings.find("t:MultipleInstancesPolicy", NS).text == "IgnoreNew"
    assert settings.find("t:ExecutionTimeLimit", NS).text == "PT0S"  # default would kill it after 72 h
    assert settings.find("t:DisallowStartIfOnBatteries", NS).text == "false"
    assert settings.find("t:StopIfGoingOnBatteries", NS).text == "false"
    assert root.find("t:Principals/t:Principal/t:RunLevel", NS).text == "LeastPrivilege"
    assert fake.verbs() == ["query", "create", "run"]
    assert fake.calls[1][1:3] == ["/TN", TASK_NAME] and fake.calls[1][-1] == "/F"
    assert paths.data_dir().is_dir()
    assert stops == []  # nothing was running


def test_command_carries_pleed_home_and_quotes_spaces_and_cyrillic(monkeypatch):
    home = r"C:\Users\Ольга Петрова\pleed home"
    monkeypatch.setenv("PLEED_HOME", home)
    argv = TaskSchedulerManager().command([r"C:\no such\python.exe", "-m", "pleed"])
    assert argv[0] == r"C:\no such\python.exe"  # no pythonw next to it: kept as it is
    assert argv[-2:] == ["--home", home]
    line = subprocess.list2cmdline(argv[1:])
    assert f'"{home}"' in line
    monkeypatch.delenv("PLEED_HOME")
    assert "--home" not in TaskSchedulerManager().command(EXE)


def test_xml_escapes_the_paths(stops, monkeypatch, tmp_path):
    home = str(tmp_path / ("a&b's home" if os.name == "nt" else "a&b's <home>"))
    monkeypatch.setenv("PLEED_HOME", home)
    fake = FakeOS()
    manager(fake).install(EXE)
    arguments = task(fake).find("t:Actions/t:Exec/t:Arguments", NS).text
    assert home in arguments


def test_install_over_a_running_daemon_asks_it_to_stop_first(stops):
    fake = FakeOS("Running")
    fake.stop_after_queries = 2
    manager(fake).install(EXE)
    assert stops == ["stop"]
    assert "end" not in fake.verbs()  # it stopped by itself
    assert fake.verbs()[-2:] == ["create", "run"]


def test_a_daemon_that_does_not_stop_is_ended(stops):
    fake = FakeOS("Running")
    clock = iter(range(0, 10_000))
    m = manager(fake)
    m._clock = lambda: next(clock)
    m.uninstall()
    assert stops == ["stop"]
    assert fake.verbs()[-2:] == ["end", "delete"]
    assert fake.state is None
    assert EXIT_TIMEOUT_S >= STOP_GRACE_S + KILL_WAIT_S + 10


def test_uninstall_when_not_installed_is_quiet(stops):
    fake = FakeOS()
    manager(fake).uninstall()
    assert fake.verbs() == ["query"]


def test_status():
    assert manager(FakeOS()).status() == "not_installed"
    assert manager(FakeOS("Ready")).status() == "stopped"
    assert manager(FakeOS("Disabled")).status() == "stopped"
    assert manager(FakeOS("Running")).status() == "running"


def test_schtasks_error_is_a_service_error(stops):
    fake = FakeOS()
    fake.fail["create"] = (1, "ERROR: Access is denied.")
    with pytest.raises(ServiceError, match="Access is denied"):
        manager(fake).install(EXE)


def test_missing_tool_is_a_service_error():
    def run(argv, **kwargs):
        raise FileNotFoundError(2, "not found", argv[0])

    with pytest.raises(ServiceError, match="powershell"):
        TaskSchedulerManager(run=run).status()


def test_stop_event_names_differ_per_home(tmp_path):
    a = windows.stop_event_name(tmp_path / "a")
    assert a.startswith("Local\\pleed-stop-")
    assert a != windows.stop_event_name(tmp_path / "b")
    assert a == windows.stop_event_name(Path(str(tmp_path / "a").upper()))  # paths are case-blind


@pytest.mark.skipif(sys.platform != "win32", reason="Windows named events")
def test_stop_event_reaches_the_watcher():
    import threading

    name = f"Local\\pleed-test-{os.getpid()}"
    assert not windows.request_stop(name)  # nobody listens yet
    hit = threading.Event()
    close = windows.watch_stop_event(hit.set, name)
    try:
        assert windows.request_stop(name)
        assert hit.wait(5)
    finally:
        close()
    assert not windows.request_stop(name)  # closed with the watcher


# ---- keeping it alive after setup ------------------------------------------------------------


def test_a_time_trigger_repeats_from_setup_on(stops):
    # the logon trigger's repetition starts only at the next sign-in; /Run does not start it
    from datetime import datetime

    fake = FakeOS()
    m = manager(fake)
    m._now = lambda: datetime(2026, 12, 4, 16, 5, 7, 123456)
    m.install(EXE)
    trigger = task(fake).find("t:Triggers/t:TimeTrigger", NS)
    assert trigger is not None
    assert trigger.find("t:StartBoundary", NS).text == "2026-12-04T16:05:07"  # now, local time
    assert trigger.find("t:Enabled", NS).text == "true"
    assert trigger.find("t:Repetition/t:Interval", NS).text == REPEAT
    assert trigger.find("t:Repetition/t:StopAtDurationEnd", NS).text == "false"
    assert trigger.find("t:Repetition/t:Duration", NS) is None  # repeats for ever


# ---- the daemon's pid file and the forced stop (fakes: run on every OS) -----------------------


class FakeProcesses:
    """Processes by pid with creation times; ``terminate`` only hits the matching one."""

    def __init__(self, running: dict[int, int] | None = None) -> None:
        self.running = dict(running or {})
        self.terminated: list[int] = []

    def created(self, pid):
        return self.running.get(pid)

    def is_running(self, pid, created):
        return self.running.get(pid) == created

    def terminate(self, pid, created, *, wait_s):
        if self.running.get(pid) != created:
            return False
        del self.running[pid]
        self.terminated.append(pid)
        return True


@pytest.fixture
def on_windows(monkeypatch) -> FakeProcesses:
    procs = FakeProcesses()
    monkeypatch.setattr(windows, "_WINDOWS", True)
    monkeypatch.setattr(windows, "_processes", procs)
    return procs


def write_pid(pid, created):
    windows.pid_path().parent.mkdir(parents=True, exist_ok=True)
    windows.pid_path().write_text(f'{{"pid": {pid}, "created": {created}}}', encoding="utf-8")


def test_the_daemon_records_itself_and_forgets_only_its_own_file(on_windows):
    on_windows.running[os.getpid()] = 1234
    forget = windows.record_daemon()
    assert windows._read_pid_file() == (os.getpid(), 1234)
    write_pid(os.getpid(), 999)  # a later daemon (same pid reused) took the file over
    forget()
    assert windows.pid_path().exists()
    write_pid(os.getpid(), 1234)
    forget()
    assert not windows.pid_path().exists()


def test_record_daemon_is_a_no_op_off_windows(monkeypatch):
    monkeypatch.setattr(windows, "_WINDOWS", False)
    windows.record_daemon()()
    assert not windows.pid_path().exists()


@pytest.mark.parametrize(
    "content", ["", "not json", '{"pid": "1", "created": 2}', '{"pid": true, "created": 2}', "[]"]
)
def test_a_damaged_pid_file_names_no_daemon(on_windows, content):
    on_windows.running[7] = 2
    windows.pid_path().parent.mkdir(parents=True, exist_ok=True)
    windows.pid_path().write_text(content, encoding="utf-8")
    assert windows._recorded_daemon() is None


def test_a_daemon_that_ignores_the_stop_is_terminated_after_the_task_ends(stops, on_windows):
    # schtasks /End ends only the venv launcher: the interpreter in daemon.pid must be ended too
    on_windows.running[4242] = 77
    write_pid(4242, 77)
    fake = FakeOS("Running")
    clock = iter(range(0, 10_000))
    m = manager(fake)
    m._clock = lambda: next(clock)
    m.uninstall()
    assert stops == ["stop"]
    assert "end" in fake.verbs() and fake.verbs()[-1] == "delete"
    assert on_windows.terminated == [4242]
    assert not windows.pid_path().exists()


def test_a_leftover_daemon_is_terminated_even_when_the_task_is_not_running(stops, on_windows):
    on_windows.running[4242] = 77
    write_pid(4242, 77)
    fake = FakeOS("Ready")
    clock = iter(range(0, 10_000))
    m = manager(fake)
    m._clock = lambda: next(clock)
    m.uninstall()
    assert on_windows.terminated == [4242]
    assert "end" not in fake.verbs()


def test_a_daemon_that_stops_by_itself_is_not_terminated(stops, on_windows):
    on_windows.running[4242] = 77
    write_pid(4242, 77)
    fake = FakeOS("Running")

    def sleep(seconds):  # the daemon answers the stop request
        on_windows.running.pop(4242, None)
        fake.state = "Ready"

    TaskSchedulerManager(run=fake, sleep=sleep).uninstall()
    assert on_windows.terminated == []
    assert "end" not in fake.verbs()


def test_a_reused_pid_is_never_terminated(stops, on_windows):
    on_windows.running[4242] = 99  # another process got the pid since
    write_pid(4242, 77)
    fake = FakeOS("Ready")
    manager(fake).uninstall()
    assert on_windows.terminated == []
    assert stops == []  # nothing of ours runs: no stop request either


class FakeKernel32:
    def __init__(self) -> None:
        self.closed: list[int] = []

    def CreateEventW(self, attrs, manual, initial, name):
        return 11

    def CloseHandle(self, handle):
        self.closed.append(handle)
        return True

    def WaitForSingleObject(self, handle, ms):
        return windows._WAIT_OBJECT_0  # the event is set (left over from a stop request)


def test_a_second_daemon_does_not_obey_the_first_ones_stop_event(monkeypatch, caplog):
    k32 = FakeKernel32()
    monkeypatch.setattr(windows, "_WINDOWS", True)
    monkeypatch.setattr(windows, "_kernel32", lambda: k32)
    monkeypatch.setattr(windows, "_last_error", lambda: windows._ERROR_ALREADY_EXISTS)
    stopped = []
    with caplog.at_level("WARNING"):
        watch = windows.watch_stop_event(lambda: stopped.append(True), "pleed-test-event")
    assert watch.first is False
    assert stopped == []
    assert k32.closed == [11]
    assert any("already running" in r.getMessage() for r in caplog.records)
    watch()  # closing it is harmless


def test_the_first_daemon_obeys_its_stop_event(monkeypatch):
    import threading

    k32 = FakeKernel32()
    monkeypatch.setattr(windows, "_WINDOWS", True)
    monkeypatch.setattr(windows, "_kernel32", lambda: k32)
    monkeypatch.setattr(windows, "_last_error", lambda: 0)
    hit = threading.Event()
    watch = windows.watch_stop_event(hit.set, "pleed-test-event")
    assert watch.first is True
    assert hit.wait(5)
    watch()
    assert k32.closed == [11]
