"""launchd service manager: plist content and launchctl calls (launchctl is always mocked)."""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys

import pytest

from pleed import paths, service
from pleed.queue import KILL_WAIT_S, STOP_GRACE_S
from pleed.service.base import ServiceError
from pleed.service.macos import EXIT_TIMEOUT_S, LABEL, LaunchdManager

EXE = [sys.executable, "-m", "pleed"]


class FakeLaunchctl:
    """Stands in for ``subprocess.run`` of the macOS module: records calls, answers from a script."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.answers: dict[str, list[subprocess.CompletedProcess]] = {}

    def answer(self, verb: str, *results: tuple[int, str, str]) -> None:
        self.answers[verb] = [subprocess.CompletedProcess([], rc, out, err) for rc, out, err in results]

    def __call__(self, argv, **kwargs):
        assert argv[0] == "launchctl", f"unexpected command {argv}"
        self.calls.append(list(argv[1:]))
        queue = self.answers.get(argv[1], [])
        if len(queue) > 1:
            return queue.pop(0)
        return queue[0] if queue else subprocess.CompletedProcess(argv, 0, "", "")

    def verbs(self) -> list[str]:
        return [c[0] for c in self.calls]


@pytest.fixture
def launchctl(monkeypatch) -> FakeLaunchctl:
    fake = FakeLaunchctl()
    monkeypatch.setattr("pleed.service.macos.subprocess.run", fake)
    return fake


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))  # Windows: what ~ means there
    return home


@pytest.fixture
def manager(launchctl, fake_home, monkeypatch) -> LaunchdManager:
    monkeypatch.setattr(os, "getuid", lambda: 501, raising=False)  # a test on Windows has no uid
    m = LaunchdManager()
    m._sleep = lambda s: None
    return m


def test_launchd_plist_content(manager, launchctl, fake_home):
    manager.install(EXE)

    plist_path = fake_home / "Library" / "LaunchAgents" / "io.github.pleed.plist"
    assert plist_path.is_file()
    plist = plistlib.loads(plist_path.read_bytes())
    assert plist["Label"] == "io.github.pleed" == LABEL
    assert plist["ProgramArguments"] == [sys.executable, "-m", "pleed", "serve"]
    assert plist["RunAtLoad"] is True
    assert plist["KeepAlive"] is True
    # launchd's SIGKILL deadline must outlast the daemon's bounded shutdown
    assert plist["ExitTimeOut"] == EXIT_TIMEOUT_S
    assert EXIT_TIMEOUT_S >= STOP_GRACE_S + KILL_WAIT_S + 10
    log = str(paths.data_dir() / "daemon.log")
    assert plist["StandardOutPath"] == log
    assert plist["StandardErrorPath"] == log
    assert paths.data_dir().is_dir()  # launchd does not create the log's directory
    uid = 501
    assert launchctl.calls == [
        ["bootout", f"gui/{uid}/{LABEL}"],
        ["bootstrap", f"gui/{uid}", str(plist_path)],
    ]


def test_plist_carries_pleed_home_to_the_service(manager, fake_home, monkeypatch):
    # the autouse fixture sets PLEED_HOME; the service must see the same directories
    manager.install(EXE)
    env = plistlib.loads(manager.plist_path().read_bytes())["EnvironmentVariables"]
    assert env["PLEED_HOME"] == os.environ["PLEED_HOME"]

    monkeypatch.delenv("PLEED_HOME")
    manager.install(EXE)
    assert "PLEED_HOME" not in plistlib.loads(manager.plist_path().read_bytes())["EnvironmentVariables"]


def test_plist_path_finds_homebrew_tools_under_launchd(manager, fake_home, monkeypatch):
    """launchd starts the agent with PATH=/usr/bin:/bin:/usr/sbin:/sbin: Homebrew's ffmpeg (GigaAM)
    and a run-command named without its folder would not be found. The service gets the installing
    shell's PATH plus the Homebrew prefixes and the system default."""
    monkeypatch.setenv("PATH", f"/custom/bin{os.pathsep}relative/bin{os.pathsep}/usr/bin")
    manager.install(EXE)
    path = plistlib.loads(manager.plist_path().read_bytes())["EnvironmentVariables"]["PATH"].split(":")
    assert path[0] == "/custom/bin"
    assert "relative/bin" not in path  # only absolute folders
    for folder in ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"):
        assert path.count(folder) == 1


def test_install_retries_bootstrap_until_launchd_lets_go(manager, launchctl):
    launchctl.answer("bootstrap", (5, "", "Bootstrap failed: 5: Input/output error"), (0, "", ""))
    manager.install(EXE)
    assert launchctl.verbs() == ["bootout", "bootstrap", "bootstrap"]


def test_install_reports_launchctl_error(manager, launchctl):
    launchctl.answer("bootstrap", (5, "", "Bootstrap failed: 5: Input/output error"))
    with pytest.raises(ServiceError, match="Input/output error"):
        manager.install(EXE)


def test_install_twice_replaces_the_plist(manager):
    manager.install(EXE)
    manager.install([*EXE, "--future-flag"])
    plist = plistlib.loads(manager.plist_path().read_bytes())
    assert plist["ProgramArguments"][-2:] == ["--future-flag", "serve"]
    assert list(manager.plist_path().parent.glob(".*.tmp")) == []


def test_uninstall_boots_out_and_removes_the_plist(manager, launchctl):
    manager.install(EXE)
    launchctl.calls.clear()
    manager.uninstall()
    assert launchctl.calls == [["bootout", f"gui/501/{LABEL}"]]
    assert not manager.plist_path().exists()


def test_uninstall_when_not_installed_is_quiet(manager, launchctl):
    launchctl.answer("bootout", (113, "", "Could not find service"))
    manager.uninstall()
    assert manager.status() == "not_installed"


def test_status_not_installed_without_plist(manager, launchctl):
    assert manager.status() == "not_installed"
    assert launchctl.calls == []


def test_status_running_when_launchd_reports_a_pid(manager, launchctl):
    manager.install(EXE)
    launchctl.answer("print", (0, "io.github.pleed = {\n\tstate = running\n\tpid = 4242\n}", ""))
    assert manager.status() == "running"


def test_status_stopped_when_loaded_without_pid_or_not_loaded(manager, launchctl):
    manager.install(EXE)
    launchctl.answer("print", (0, "io.github.pleed = {\n\tstate = not running\n}", ""))
    assert manager.status() == "stopped"
    launchctl.answer("print", (113, "", "Could not find service"))
    assert manager.status() == "stopped"


def test_launchctl_missing_is_a_service_error(manager, monkeypatch):
    def boom(*a, **k):
        raise FileNotFoundError("launchctl")

    monkeypatch.setattr("pleed.service.macos.subprocess.run", boom)
    with pytest.raises(ServiceError, match="launchctl"):
        manager.install(EXE)


def test_get_manager_picks_macos_and_defers_other_systems(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    assert isinstance(service.get_manager(), LaunchdManager)
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(NotImplementedError, match="macOS and Windows only"):
        service.get_manager()
    monkeypatch.setattr(sys, "platform", "win32")
    assert type(service.get_manager()).__name__ == "TaskSchedulerManager"
