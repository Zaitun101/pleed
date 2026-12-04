"""Windows: a per-user Task Scheduler task (``\\pleed``) that runs the daemon at logon.

Why a scheduled task: it needs no administrator rights (registered from XML with a logon trigger
for the current user only), it runs without a console window (``pythonw.exe``), and Task Scheduler
can bring a dead daemon back. A Startup-folder shortcut or the ``Run`` registry key also start at
logon without rights, but nothing would restart the daemon after a crash.

Keeping it alive: Task Scheduler's ``RestartOnFailure`` only covers a task that fails to *start*;
a process that exits with an error is not restarted (tried on Windows 11 23H2). So the logon
trigger repeats every 5 minutes for ever, and ``MultipleInstancesPolicy=IgnoreNew`` makes each
repetition a no-op while the daemon runs; a daemon that died is back within 5 minutes. The
extension's outbox keeps everything meanwhile.

Stopping: Task Scheduler's «End» is a hard kill. Before that, the manager asks the daemon to stop
by setting a named event (``stop_event_name``) the daemon waits on (``watch_stop_event``); the
daemon then shuts down as on SIGTERM (queue stopped, jobs killed and retried at the next start)
and the manager waits up to ``EXIT_TIMEOUT_S`` for the task to finish before ending it.

There is no per-task environment in Task Scheduler: ``PLEED_HOME`` (when set) and the log file
are passed as hidden options of ``pleed serve``. The task gets the user's normal environment,
so ``PATH`` is the one a new terminal has (ffmpeg installed with winget is found).
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from xml.sax.saxutils import escape

from pleed import paths
from pleed._proc import no_window
from pleed.service.base import SERVE_ARGS, ServiceError, ServiceStatus

__all__ = [
    "EXIT_TIMEOUT_S",
    "REPEAT",
    "TASK_NAME",
    "TaskSchedulerManager",
    "request_stop",
    "stop_event_name",
    "watch_stop_event",
    "windowless",
]

TASK_NAME = "pleed"
REPEAT = "PT5M"  # how often a dead daemon is started again
# How long a stop request may take before the task is ended by force. The daemon's own shutdown
# (queue.STOP_GRACE_S + queue.KILL_WAIT_S at most, plus the HTTP server) fits well inside it.
EXIT_TIMEOUT_S = 30
_POLL_S = 0.25

Runner = Callable[..., subprocess.CompletedProcess]


def windowless(exe: list[str]) -> list[str]:
    """The same command without a console: ``python.exe`` becomes the ``pythonw.exe`` next to it."""
    if not exe:
        return exe
    first = Path(exe[0])
    if first.name.lower() == "python.exe":
        candidate = first.with_name("pythonw.exe")
        if candidate.is_file():
            return [str(candidate), *exe[1:]]
    return list(exe)


def stop_event_name(config_dir: Path | None = None) -> str:
    """The named event that asks the daemon of this config directory to stop (one per
    ``PLEED_HOME``, so a test daemon never stops the real one)."""
    where = str(config_dir or paths.config_dir()).lower()
    return "Local\\pleed-stop-" + hashlib.sha256(where.encode("utf-8")).hexdigest()[:16]


def _command_line(argv: list[str]) -> str:
    return subprocess.list2cmdline(argv)


class TaskSchedulerManager:
    def __init__(self, run: Runner | None = None, *, sleep: Callable[[float], None] = time.sleep) -> None:
        self._run = run or subprocess.run  # test seam
        self._sleep = sleep
        self._clock = time.monotonic

    # ---- paths -----------------------------------------------------------------------------

    @staticmethod
    def log_path() -> Path:
        return paths.data_dir() / "daemon.log"

    # ---- ServiceManager --------------------------------------------------------------------

    def command(self, exe: list[str]) -> list[str]:
        argv = [*windowless(exe), *SERVE_ARGS, "--log-file", str(self.log_path())]
        home = os.environ.get("PLEED_HOME")
        if home:  # the service must see the same directories as the shell that installed it
            argv += ["--home", home]
        return argv

    def render(self, exe: list[str]) -> str:
        argv = self.command(exe)
        user = _current_user()
        return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>pleed: receives call recordings from the browser and writes transcripts.</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>{escape(user)}</UserId>
      <Repetition>
        <Interval>{REPEAT}</Interval>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{escape(user)}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(argv[0])}</Command>
      <Arguments>{escape(_command_line(argv[1:]))}</Arguments>
    </Exec>
  </Actions>
</Task>
"""

    def install(self, exe: list[str]) -> None:
        self.log_path().parent.mkdir(parents=True, exist_ok=True)
        xml = self.render(exe)
        self._stop()  # replace a running older copy: its files may be the ones being replaced
        fd, tmp = tempfile.mkstemp(dir=paths.data_dir(), prefix=".pleed-task-", suffix=".xml")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(xml.encode("utf-16"))  # with a BOM, as schtasks expects for UTF-16
            self._schtasks("create", "/Create", "/TN", TASK_NAME, "/XML", tmp, "/F")
        finally:
            Path(tmp).unlink(missing_ok=True)
        self._schtasks("run", "/Run", "/TN", TASK_NAME)

    def uninstall(self) -> None:
        if not self._exists():
            return
        self._stop()
        self._schtasks("delete", "/Delete", "/TN", TASK_NAME, "/F")

    def status(self) -> ServiceStatus:
        state = self._state()
        if state is None:
            return "not_installed"
        return "running" if state == "Running" else "stopped"

    # ---- internals -------------------------------------------------------------------------

    def _exists(self) -> bool:
        return self._state() is not None

    def _state(self) -> str | None:
        """The task's state as Task Scheduler's API names it (``Ready``, ``Running``,
        ``Disabled``, ...); None when there is no such task. Read through PowerShell's
        ``Get-ScheduledTask``, whose state is an enum: ``schtasks /Query`` prints it in the
        system's language."""
        script = (
            f"$t = Get-ScheduledTask -TaskPath '\\' -TaskName '{TASK_NAME}' -ErrorAction SilentlyContinue; "
            "if ($t) { [string]$t.State } else { 'NotInstalled' }"
        )
        result = self._call(
            "query", ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script]
        )
        if result.returncode != 0:
            raise ServiceError(f"cannot read the scheduled task: {_message(result)}")
        state = (result.stdout or "").strip().splitlines()
        value = state[-1].strip() if state else ""
        if not value:
            raise ServiceError("cannot read the scheduled task: no answer from PowerShell")
        return None if value == "NotInstalled" else value

    def _stop(self) -> None:
        """Ask a running daemon to stop, wait for it, then end the task if it is still running."""
        try:
            running = self._state() == "Running"
        except ServiceError:
            running = True  # unknown: still try to end it below
        if not running:
            return
        if request_stop():
            deadline = self._clock() + EXIT_TIMEOUT_S
            while self._clock() < deadline:
                self._sleep(_POLL_S)
                with contextlib.suppress(ServiceError):
                    if self._state() != "Running":
                        return
        self._call("end", ["schtasks.exe", "/End", "/TN", TASK_NAME])  # not running any more is fine

    def _schtasks(self, verb: str, *args: str) -> None:
        result = self._call(verb, ["schtasks.exe", *args])
        if result.returncode != 0:
            raise ServiceError(f"schtasks {args[0].lstrip('/').lower()} failed: {_message(result)}")

    def _call(self, verb: str, argv: list[str]) -> subprocess.CompletedProcess:
        try:
            return self._run(
                argv,
                check=False,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=60,
                stdin=subprocess.DEVNULL,
                **no_window(),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ServiceError(f"{argv[0]} {verb} failed: {exc}") from exc


def _message(result: subprocess.CompletedProcess) -> str:
    return (result.stderr or result.stdout or "").strip() or f"exit code {result.returncode}"


def _current_user() -> str:
    """``DOMAIN\\user`` of this process (the task runs only for this user)."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        size = wintypes.ULONG(0)
        secur32 = ctypes.WinDLL("secur32", use_last_error=True)
        secur32.GetUserNameExW.argtypes = [ctypes.c_int, wintypes.LPWSTR, ctypes.POINTER(wintypes.ULONG)]
        secur32.GetUserNameExW.restype = wintypes.BOOLEAN
        name_sam_compatible = 2
        secur32.GetUserNameExW(name_sam_compatible, None, ctypes.byref(size))
        if size.value:
            buffer = ctypes.create_unicode_buffer(size.value + 1)
            if secur32.GetUserNameExW(name_sam_compatible, buffer, ctypes.byref(size)):
                return buffer.value
    domain = os.environ.get("USERDOMAIN", "")
    user = os.environ.get("USERNAME", "")
    return f"{domain}\\{user}" if domain else user


# ---- the stop request (daemon side and manager side) -------------------------------------------

_EVENT_MODIFY_STATE = 0x0002
_SYNCHRONIZE = 0x00100000
_WAIT_OBJECT_0 = 0


def _kernel32():  # pragma: no cover - Windows only
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateEventW.restype = wintypes.HANDLE
    k32.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    k32.OpenEventW.restype = wintypes.HANDLE
    k32.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    k32.SetEvent.restype = wintypes.BOOL
    k32.SetEvent.argtypes = [wintypes.HANDLE]
    k32.WaitForSingleObject.restype = wintypes.DWORD
    k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    return k32


def request_stop(name: str | None = None) -> bool:
    """Set the stop event of the daemon (of this ``PLEED_HOME``); False when no daemon listens."""
    if sys.platform != "win32":
        return False
    k32 = _kernel32()
    handle = k32.OpenEventW(_EVENT_MODIFY_STATE, False, name or stop_event_name())
    if not handle:
        return False
    try:
        return bool(k32.SetEvent(handle))
    finally:
        k32.CloseHandle(handle)


def watch_stop_event(on_stop: Callable[[], None], name: str | None = None) -> Callable[[], None]:
    """Daemon side: call ``on_stop`` once the stop event is set. Returns a function that ends the
    watch (and closes the event). A no-op off Windows."""
    if sys.platform != "win32":
        return lambda: None
    import threading

    k32 = _kernel32()
    handle = k32.CreateEventW(None, True, False, name or stop_event_name())  # manual reset, not set
    if not handle:
        return lambda: None
    k32_close = k32.CloseHandle
    done = threading.Event()

    def wait() -> None:
        while not done.is_set():
            if k32.WaitForSingleObject(handle, 500) == _WAIT_OBJECT_0:
                if not done.is_set():
                    on_stop()
                return

    thread = threading.Thread(target=wait, name="pleed-stop-event", daemon=True)
    thread.start()

    def close() -> None:
        if done.is_set():
            return
        done.set()
        thread.join(2)
        k32_close(handle)

    return close
