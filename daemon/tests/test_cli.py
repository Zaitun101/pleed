"""The command line: every command through typer's runner, with the daemon, the service manager and
the keychain replaced or absent."""

from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import keyring
import pytest
from typer.testing import CliRunner

import pleed
from pleed import cli as cli_module
from pleed import client, config, engines, paths, secrets, service
from pleed._proc import alive
from pleed.cli import app
from pleed.engines.base import EngineInfo
from pleed.queue import JobQueue, RunResult
from pleed.server.auth import PairingManager
from pleed.service.base import ServiceError
from pleed.store import SessionStore
from pleed.wizard import SetupError
from pleed.wizard_system import EXE, RealSystem

NOW = 1_800_000_000_000
SID = "meet-20261203T101530-k3x7"
SID2 = "meet-20261203T102130-bbbb"
runner = CliRunner()


def invoke(*args, input=None):
    return runner.invoke(app, list(args), input=input)


def start_event(sid, started_at=NOW - 5000):
    return {
        "type": "session_start",
        "protocol": 1,
        "session": sid,
        "platform": "meet",
        "meeting_code": f"code-{sid[-4:]}",
        "title": f"Call {sid[-4:]}",
        "url": "https://meet.example.test/x",
        "started_at": started_at,
        "ext_version": "0.1.0",
        "browser": "chrome/120",
    }


def make_session(sid, state="done", started_at=NOW - 5000, **meta):
    store = SessionStore()
    store.append_events(sid, [start_event(sid, started_at)], now_ms=NOW)
    store.set_state(sid, state, **meta)
    return store


def add_audio(store, sid):
    streams = store.session_dir(sid) / "streams"
    streams.mkdir(exist_ok=True)
    (streams / "lane0.webm").write_bytes(b"AUDIO")


class FakeManager:
    def __init__(self, *, install_error=None, unsupported=False):
        self.installed: list[list[str]] = []
        self.uninstalled = 0
        self.install_error = install_error
        self.unsupported = unsupported

    def install(self, exe):
        if self.unsupported:
            raise NotImplementedError("planned: step 6")
        if self.install_error:
            raise self.install_error
        self.installed.append(exe)

    def uninstall(self):
        if self.unsupported:
            raise NotImplementedError("planned: step 6")
        self.uninstalled += 1

    def status(self):
        return "running"


@pytest.fixture
def manager(monkeypatch) -> FakeManager:
    fake = FakeManager()
    monkeypatch.setattr(service, "get_manager", lambda: fake)
    return fake


@pytest.fixture
def no_daemon(monkeypatch):
    monkeypatch.setattr(client, "health", lambda *a, **k: None)


class Daemon:
    """A stand-in for the running daemon: ``client.call`` is recorded and answered."""

    def __init__(self):
        self.calls: list[tuple[str, str]] = []
        self.answers: dict[str, object] = {}

    def __call__(self, method, path, **kwargs):
        self.calls.append((method, path))
        answer = self.answers.get(path, {"ok": True})
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def daemon(monkeypatch) -> Daemon:
    fake = Daemon()
    monkeypatch.setattr(client, "health", lambda *a, **k: {"ok": True, "version": "0.1.0", "protocol": 1})
    monkeypatch.setattr(client, "call", fake)
    return fake


class StubEngine:
    info = EngineInfo(name="stub", kind="local", languages="*", platforms=["any"])
    prepared = 0

    def __init__(self, options=None):
        pass

    def available(self):
        return True, ""

    def model_cached(self):
        return False

    def prepare(self, progress):
        progress(None, None, "checking cache")
        progress(5_000_000, 10_000_000, "downloading stub")
        progress(10_000_000, 10_000_000, "downloading stub")
        StubEngine.prepared += 1

    def transcribe(self, audio, language):
        return "ok"


@pytest.fixture
def stub_engine(monkeypatch):
    StubEngine.prepared = 0
    monkeypatch.setitem(engines.registry, "stub", StubEngine)


# ---- help, pairing ---------------------------------------------------------------------


def test_cli_help_lists_commands():
    result = invoke("--help")
    assert result.exit_code == 0
    for command in (
        "serve", "setup", "pair", "status", "sessions", "process", "retry", "settings", "engines",
        "doctor", "uninstall",
    ):  # fmt: skip
        assert command in result.output
    sub = invoke("engines", "--help")
    for command in ("list", "test", "key"):
        assert command in sub.output


def test_python_dash_m_runs_the_same_cli():
    done = subprocess.run(
        [sys.executable, "-m", "pleed", "--help"], check=False, capture_output=True, encoding="utf-8"
    )
    assert done.returncode == 0
    assert "doctor" in done.stdout


def _run_without(module: str, distribution: str, *args: str) -> subprocess.CompletedProcess:
    """``pleed <args>`` in a Python where ``module`` cannot be imported and ``distribution`` is not
    installed: an install made before pleed started to need it."""
    script = (
        "import importlib.metadata, sys\n"
        "real = importlib.metadata.version\n"
        "def version(name):\n"
        f"    if name.lower().replace('_', '-') == {distribution!r}:\n"
        "        raise importlib.metadata.PackageNotFoundError(name)\n"
        "    return real(name)\n"
        "importlib.metadata.version = version\n"
        f"sys.modules[{module!r}] = None\n"
        "from pleed.cli import app\n"
        "app(prog_name='pleed')\n"
    )
    return subprocess.run([sys.executable, "-c", script, *args], check=False, capture_output=True, text=True)


def test_a_missing_dependency_at_startup_prints_the_reinstall_command_not_a_traceback():
    done = _run_without("numpy", "numpy", "--help")
    assert done.returncode == 1
    assert "Traceback" not in done.stderr
    lines = [line for line in done.stderr.splitlines() if line.strip()]
    assert len(lines) == 1, done.stderr
    assert lines[0].startswith("pleed cannot start: numpy is not installed (needs numpy>=")
    assert " install" in lines[0]  # the command that repairs this install


def test_a_missing_dependency_inside_a_command_prints_the_reinstall_command_not_a_traceback():
    """A lazy import (icalendar in the calendar code) fails inside a command body, where typer's own
    exception handling runs first."""
    script = (
        "import importlib.metadata, sys\n"
        "real = importlib.metadata.version\n"
        "def version(name):\n"
        "    if name.lower() == 'icalendar':\n"
        "        raise importlib.metadata.PackageNotFoundError(name)\n"
        "    return real(name)\n"
        "importlib.metadata.version = version\n"
        "sys.modules['icalendar'] = None\n"
        "from pleed.cli import app\n"
        "@app.command('needs-icalendar')\n"
        "def needs_icalendar():\n"
        "    import icalendar  # noqa: F401\n"
        "app(['needs-icalendar'], prog_name='pleed')\n"
    )
    done = subprocess.run([sys.executable, "-c", script], check=False, capture_output=True, text=True)
    assert done.returncode == 1
    assert "Traceback" not in done.stderr and "╭" not in done.stderr, done.stderr
    lines = [line for line in done.stderr.splitlines() if line.strip()]
    assert len(lines) == 1, done.stderr
    assert lines[0].startswith("pleed cannot start: icalendar is not installed (needs icalendar>=")


def test_an_import_error_that_is_not_a_missing_dependency_keeps_its_traceback():
    done = _run_without("numpy", "not-a-real-distribution", "--help")
    assert done.returncode == 1
    assert "Traceback" in done.stderr


def test_pair_prints_6_digits():
    result = invoke("pair")
    assert result.exit_code == 0
    assert re.fullmatch(r"\d{6}", result.stdout.strip())
    manager = PairingManager()
    assert manager.redeem(result.stdout.strip())  # the daemon process would redeem it from the same files


def test_pair_json():
    result = invoke("pair", "--json")
    payload = json.loads(result.stdout)
    assert re.fullmatch(r"\d{6}", payload["code"])
    assert payload["expires_in"] == 600


# ---- engines ---------------------------------------------------------------------------


def test_engines_key_stores_in_keyring_not_toml():
    config.load()  # make sure a config file exists to be checked
    result = invoke("engines", "key", "openai", input="sk-secret-123\n")
    assert result.exit_code == 0, result.output
    assert keyring.get_password("pleed", "openai") == "sk-secret-123"
    assert secrets.get("openai") == "sk-secret-123"
    assert "sk-secret-123" not in result.output  # hidden input is not echoed back
    for file in Path(os.environ["PLEED_HOME"]).rglob("*"):
        if file.is_file():
            assert "sk-secret-123" not in file.read_text(errors="ignore"), file


def test_engines_key_refuses_empty_key_and_keyless_engines():
    assert invoke("engines", "key", "openai", input="  \n").exit_code == 1
    assert secrets.get("openai") is None
    assert invoke("engines", "key", "fake").exit_code == 1
    unknown = invoke("engines", "key", "nope")
    assert unknown.exit_code == 1
    assert "unknown engine" in unknown.output


def test_engines_list_text_and_json():
    secrets.set("openai", "sk-x")
    rows = json.loads(invoke("engines", "list", "--json").stdout)
    names = [r["name"] for r in rows]
    assert {"mlx-whisper", "faster-whisper", "openai"} <= set(names)
    assert "fake" not in names
    assert next(r for r in rows if r["name"] == "openai")["available"] is True
    assert sum(r["auto"] for r in rows) == 1
    text = invoke("engines", "list").output
    assert "openai" in text
    assert re.search(r"\[(in use, )?auto\]", text)


def test_engines_test_runs_the_engine(stub_engine):
    result = invoke("engines", "test", "stub")
    assert result.exit_code == 0, result.output
    assert "stub: ok" in result.output
    assert StubEngine.prepared == 1


def test_engines_test_failures_exit_1():
    assert invoke("engines", "test", "nope").exit_code == 1
    missing_key = invoke("engines", "test", "openai")
    assert missing_key.exit_code == 1
    assert "not available" in missing_key.output


def test_engines_test_cloud_sends_no_audio(monkeypatch):
    secrets.set("openai", "sk-x")

    def forbidden(self, audio, language):
        raise AssertionError("a cloud engine must not be called with silence")

    monkeypatch.setattr(engines.registry["openai"], "transcribe", forbidden)
    result = invoke("engines", "test", "openai")
    assert result.exit_code == 0, result.output
    assert "no audio sent" in result.output


# ---- sessions, retry, process ----------------------------------------------------------


def test_sessions_lists_newest_first_with_limit():
    make_session(SID, "done", started_at=NOW - 20_000)
    make_session(SID2, "failed", started_at=NOW - 10_000, error="boom")
    lines = invoke("sessions").stdout.strip().splitlines()
    assert [line.split()[0] for line in lines] == [SID2, SID]
    assert len(invoke("sessions", "--limit", "1").stdout.strip().splitlines()) == 1
    payload = json.loads(invoke("sessions", "--json").stdout)
    assert [s["id"] for s in payload] == [SID2, SID]
    assert payload[0]["error"] == "boom"


def test_sessions_empty():
    assert "No sessions" in invoke("sessions").output


def test_retry_without_daemon_queues_in_the_store(no_daemon):
    store = make_session(SID, "failed", error="boom")
    result = invoke("retry", SID)
    assert result.exit_code == 0, result.output
    assert store.get(SID).state == "queued"
    assert store.get(SID).error is None


def test_retry_through_the_running_daemon(daemon):
    store = make_session(SID, "failed", error="boom")
    result = invoke("retry", SID)
    assert result.exit_code == 0
    assert daemon.calls == [("POST", f"/v1/sessions/{SID}/retry")]
    assert store.get(SID).state == "failed"  # the daemon's queue does the move


def test_retry_relays_the_daemons_refusal(daemon):
    make_session(SID, "recording")
    daemon.answers[f"/v1/sessions/{SID}/retry"] = client.DaemonError(
        400, {"error": "invalid", "detail": f"session {SID} is recording: only failed or done sessions"}
    )
    result = invoke("retry", SID)
    assert result.exit_code == 1
    assert "only failed or done" in result.output


def test_retry_refuses_a_session_that_cannot_be_retried(no_daemon):
    make_session(SID, "recording")
    result = invoke("retry", SID)
    assert result.exit_code == 1
    assert "only failed or done" in result.output


def test_retry_and_process_unknown_session(no_daemon):
    for command in ("retry", "process"):
        result = invoke(command, SID)
        assert result.exit_code == 1
        assert "no session" in result.output


def test_process_clears_the_failed_outputs_marker_and_runs_it_here(no_daemon, monkeypatch):
    store = make_session(SID, "failed", error="outputs: disk full")
    add_audio(store, SID)
    marker = store.session_dir(SID) / "outputs.failed"
    marker.touch()
    seen = {}

    def fake_runner(session_dir):
        seen["marker_present"] = marker.exists()
        seen["dir"] = session_dir
        return RunResult(ok=True, outputs=["/out/a.md", "/out/a.json"])

    monkeypatch.setattr(cli_module, "subprocess_runner", fake_runner)
    result = invoke("process", SID)
    assert result.exit_code == 0, result.output
    assert seen == {"marker_present": False, "dir": store.session_dir(SID)}
    info = store.get(SID)
    assert info.state == "done"
    assert info.outputs == ["/out/a.md", "/out/a.json"]
    assert info.error is None
    assert "/out/a.md" in result.output


def test_process_done_session_is_a_full_reprocess(no_daemon, monkeypatch):
    store = make_session(SID, "done", outputs=["old.md"])
    (store.session_dir(SID) / "outputs.failed").touch()
    monkeypatch.setattr(cli_module, "subprocess_runner", lambda d: RunResult(ok=True, outputs=["new.md"]))
    add_audio(store, SID)
    result = invoke("process", SID, "--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {
        "session": SID,
        "state": "done",
        "outputs": ["new.md"],
        "error": None,
        "hook_errors": [],
        "excluded": False,
    }
    assert not (store.session_dir(SID) / "outputs.failed").exists()


def test_process_here_finishes_a_pending_refine_with_the_fallback(no_daemon, monkeypatch):
    store = make_session(SID, "done", outputs=["old.md"])
    add_audio(store, SID)
    session_dir = store.session_dir(SID)
    (session_dir / "refine.partial.jsonl").write_text("{}", encoding="utf-8")  # of the old transcript
    config.save(config.Settings.model_validate({"refine": {"enabled": True, "timeout_s": 600}}))

    def fake_pipeline(d):  # refine on: transcript.json and the marker, no outputs
        (d / "transcript.json").write_text('{"language": "en"}', encoding="utf-8")
        (d / "refine.pending").write_text("", encoding="utf-8")
        return RunResult(ok=True, refine_pending=True)

    monkeypatch.setattr(cli_module, "subprocess_runner", fake_pipeline)
    calls = []

    def fake_refine(d, mode, reason=None, *, timeout):
        calls.append((mode, reason, store.get(SID).phase, timeout))
        if mode == "refine":
            return RunResult(ok=False, error="timeout")
        return RunResult(
            ok=True, outputs=["new.md"], refine={"status": "fallback", "edits": 0, "reason": reason}
        )

    monkeypatch.setattr(cli_module, "refine_runner", fake_refine)
    result = invoke("process", SID, "--json")
    assert result.exit_code == 0, result.output
    assert calls == [("refine", None, "refine", 900), ("plain", "time limit", "refine", 900)]
    assert not (session_dir / "refine.partial.jsonl").exists()  # a full re-transcription resets refine
    info = store.get(SID)
    assert (info.state, info.outputs, info.phase) == ("done", ["new.md"], None)
    assert info.refine["status"] == "fallback"
    assert json.loads(result.stdout)["outputs"] == ["new.md"]


@pytest.mark.parametrize("state", ["done", "failed", "ended"])
def test_process_without_audio_is_refused_before_touching_anything(no_daemon, monkeypatch, state):
    store = make_session(SID, state, outputs=["old.md"])
    marker = store.session_dir(SID) / "outputs.failed"
    marker.touch()
    monkeypatch.setattr(cli_module, "subprocess_runner", lambda d: pytest.fail("must not run"))
    result = invoke("process", SID)
    assert result.exit_code == 1
    assert "no audio any more" in result.output
    assert f"pleed retry {SID}" in result.output
    assert marker.exists()  # the outputs-only retry path keeps working
    assert store.get(SID).state == state


def test_retry_keeps_the_outputs_only_path_for_a_failed_session_without_audio(no_daemon):
    store = make_session(SID, "failed", error="outputs: disk full")
    (store.session_dir(SID) / "outputs.failed").touch()
    assert invoke("retry", SID).exit_code == 0
    assert store.get(SID).state == "queued"
    assert (store.session_dir(SID) / "outputs.failed").exists()


def test_process_interrupted_inline_leaves_the_session_retryable(no_daemon, monkeypatch):
    store = make_session(SID, "failed", error="old")
    add_audio(store, SID)

    def interrupted(session_dir):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli_module, "subprocess_runner", interrupted)
    result = invoke("process", SID)
    assert result.exit_code != 0
    info = store.get(SID)
    assert info.state == "failed"
    assert info.error == "interrupted"


def test_process_crash_inline_leaves_the_session_retryable(no_daemon, monkeypatch):
    store = make_session(SID, "failed", error="old")
    add_audio(store, SID)

    def crash(session_dir):
        raise RuntimeError("kaput")

    monkeypatch.setattr(cli_module, "subprocess_runner", crash)
    assert invoke("process", SID).exit_code != 0
    assert store.get(SID).state == "failed"
    assert "kaput" in store.get(SID).error


@pytest.mark.parametrize("failure", [OSError("connection reset"), ValueError("not json")])
def test_retry_when_the_daemon_dies_mid_call_is_a_message_not_a_traceback(daemon, failure):
    make_session(SID, "failed", error="x")
    daemon.answers[f"/v1/sessions/{SID}/retry"] = failure
    result = invoke("retry", SID)
    assert result.exit_code == 1
    assert "pleed: the daemon stopped answering" in result.output
    assert not isinstance(result.exception, (OSError, ValueError))


@pytest.mark.parametrize("failure", [OSError("connection reset"), ValueError("not json")])
def test_status_when_the_daemon_dies_mid_call(daemon, manager, failure):
    daemon.answers["/v1/status"] = failure
    result = invoke("status")
    assert result.exit_code == 0
    assert result.exception is None
    assert json.loads(invoke("status", "--json").stdout)["error"]


def test_process_failure_records_the_error_and_exits_1(no_daemon, monkeypatch):
    store = make_session(SID, "failed", error="old")
    add_audio(store, SID)
    monkeypatch.setattr(
        cli_module, "subprocess_runner", lambda d: RunResult(ok=False, error="no speech engine")
    )
    result = invoke("process", SID)
    assert result.exit_code == 1
    assert "no speech engine" in result.output
    assert store.get(SID).state == "failed"
    assert store.get(SID).error == "no speech engine"


def test_process_ended_session_runs_without_a_requeue(no_daemon, monkeypatch):
    store = make_session(SID, "ended")
    add_audio(store, SID)
    monkeypatch.setattr(cli_module, "subprocess_runner", lambda d: RunResult(ok=True, outputs=[]))
    assert invoke("process", SID).exit_code == 0
    assert store.get(SID).state == "done"


@pytest.mark.parametrize("state", ["recording", "processing"])
def test_process_refuses_a_session_in_flight(no_daemon, state):
    store = make_session(SID, state)
    marker = store.session_dir(SID) / "outputs.failed"
    marker.touch()
    result = invoke("process", SID)
    assert result.exit_code == 1
    assert state in result.output
    assert marker.exists()  # a running job must not lose its marker
    assert store.get(SID).state == state


def test_process_with_daemon_queues_instead_of_running(daemon, monkeypatch):
    store = make_session(SID, "failed", error="x")
    add_audio(store, SID)
    marker = store.session_dir(SID) / "outputs.failed"
    marker.touch()
    monkeypatch.setattr(cli_module, "subprocess_runner", lambda d: pytest.fail("must not run inline"))
    result = invoke("process", SID)
    assert result.exit_code == 0, result.output
    assert daemon.calls == [("POST", f"/v1/sessions/{SID}/retry")]
    assert not marker.exists()
    assert "queued" in result.output


# ---- status, settings ------------------------------------------------------------------


def test_status_without_daemon_exits_1(no_daemon, manager):
    result = invoke("status")
    assert result.exit_code == 1
    assert "not reachable" in result.output
    payload = json.loads(invoke("status", "--json").stdout)
    assert payload["daemon"] is False
    assert payload["service"] == "running"


def test_status_with_daemon(daemon, manager):
    daemon.answers["/v1/status"] = {"version": "0.1.0", "protocol": 1, "sessions": {"done": 3, "failed": 1}}
    result = invoke("status")
    assert result.exit_code == 0, result.output
    assert "3 done" in result.output
    assert "1 failed" in result.output
    payload = json.loads(invoke("status", "--json").stdout)
    assert payload["sessions"] == {"done": 3, "failed": 1}
    assert payload["paired_browsers"] == 0


def test_settings_prints_a_url_with_a_valid_ui_token(no_daemon, monkeypatch):
    opened = []
    monkeypatch.setattr(cli_module.webbrowser, "open", opened.append)
    result = invoke("settings")
    url = result.stdout.strip()
    match = re.fullmatch(r"http://127\.0\.0\.1:(\d+)/ui/#token=(\S+)", url)
    assert match, url
    assert match.group(1) == "47811"
    assert PairingManager().valid(match.group(2))
    assert opened == [url]
    assert invoke("settings", "--no-open").exit_code == 0
    assert len(opened) == 1


# ---- setup (the wizard itself: test_wizard.py) ------------------------------------------


def test_real_system_installs_the_service_with_this_python(manager):
    assert RealSystem().install_service() is True
    assert manager.installed == [EXE]
    assert [sys.executable, "-m", "pleed"] == EXE


def test_real_system_service_unsupported_and_failing(monkeypatch):
    monkeypatch.setattr(service, "get_manager", lambda: FakeManager(unsupported=True))
    assert RealSystem().install_service() is False
    monkeypatch.setattr(
        service,
        "get_manager",
        lambda: FakeManager(install_error=ServiceError("launchctl bootstrap failed: x")),
    )
    with pytest.raises(SetupError, match="launchctl bootstrap failed: x"):
        RealSystem().install_service()


def test_real_system_reads_defaults_without_creating_the_settings_file(manager, monkeypatch):
    monkeypatch.setattr(FakeManager, "status", lambda self: "not_installed")
    system = RealSystem()
    assert system.read_settings().transcription.engines == ["auto"]
    assert not config.path().exists()
    assert system.existing().installed is False
    saved = system.update_settings(lambda s: setattr(s.general, "own_name", "Pat"))
    assert saved.general.own_name == "Pat" and config.load().general.own_name == "Pat"


def test_real_system_reuses_the_calendar_of_the_same_link(monkeypatch):
    from pleed import calendar

    settings = config.load()
    settings.calendars = [config.CalendarSettings(id="work", label="Work")]
    config.save(settings)
    secrets.set("calendar:work", "https://cal.example.test/a.ics")
    seen = {}

    def fake_add(load, save, url, **kwargs):
        seen.update(kwargs, url=url)
        return config.CalendarSettings(id="work", label="Work")

    monkeypatch.setattr(calendar, "add", fake_add)
    monkeypatch.setattr(calendar, "report", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    label, upcoming = RealSystem().add_calendar("https://cal.example.test/a.ics")
    assert seen["calendar_id"] == "work"  # the same link again: replaced, not added twice
    assert (label, upcoming) == ("Work", [])  # a failing report does not undo the add


def test_real_system_checks_an_import_in_a_fresh_process():
    system = RealSystem()
    assert system.module_importable("json") is True
    assert system.module_importable("surely_not_a_module_here") is False
    assert system.engine_importable("faster-whisper") is False  # the dev environment has no extra
    assert system.install_plan("openai") is None  # nothing to install for a cloud engine


def test_real_system_engine_status_and_prepare(stub_engine):
    system = RealSystem()
    status = system.engine_status("stub", {})
    assert (status.available, status.cached) == (True, False)
    seen = []
    system.prepare_engine("stub", {}, lambda done, total, message: seen.append((done, total)))
    assert (10_000_000, 10_000_000) in seen


# ---- uninstall -------------------------------------------------------------------------


def seed_install():
    config.load()
    secrets.set("openai", "sk-x")
    make_session(SID)
    PairingManager().redeem(PairingManager().new_code())
    transcripts = paths.default_output_dir()
    transcripts.mkdir(parents=True)
    (transcripts / "keep.md").write_text("transcript")
    return transcripts / "keep.md"


def test_uninstall_removes_everything_but_written_transcripts(manager):
    transcript = seed_install()
    result = invoke("uninstall", "--yes")
    assert result.exit_code == 0, result.output
    assert manager.uninstalled == 1
    assert not paths.config_dir().exists()
    assert not paths.data_dir().exists()
    assert secrets.get("openai") is None
    assert transcript.read_text() == "transcript"


def test_uninstall_keep_data(manager):
    seed_install()
    result = invoke("uninstall", "--keep-data", "--yes")
    assert result.exit_code == 0, result.output
    assert manager.uninstalled == 1
    assert config.path().exists()
    assert SessionStore().list(5)
    assert secrets.get("openai") == "sk-x"
    assert not PairingManager().extension_token_count()  # pairings are always revoked


def test_uninstall_stops_before_deleting_when_the_service_cannot_be_removed(monkeypatch):
    class Broken(FakeManager):
        def uninstall(self):
            raise ServiceError("launchctl bootout failed: nope")

    monkeypatch.setattr(service, "get_manager", Broken)
    seed_install()
    result = invoke("uninstall", "--yes")
    assert result.exit_code == 1
    assert "launchctl bootout failed: nope" in result.output
    assert "nothing was deleted" in result.output
    assert config.path().exists()
    assert SessionStore().list(5)
    assert secrets.get("openai") == "sk-x"


def test_uninstall_reports_what_it_could_not_delete(manager, monkeypatch):
    seed_install()
    real = cli_module.shutil.rmtree

    def refusing(path, onerror=None, **kwargs):
        if Path(path) == paths.data_dir():
            onerror(os.rmdir, str(path), (OSError, PermissionError("denied"), None))
            return
        real(path, onerror=onerror, **kwargs)

    monkeypatch.setattr(cli_module.shutil, "rmtree", refusing)
    result = invoke("uninstall", "--yes")
    assert result.exit_code == 1
    assert "incomplete" in result.output
    assert "denied" in result.output
    assert "removed." not in result.output


def test_uninstall_reports_a_keychain_failure(manager, monkeypatch):
    seed_install()

    def broken(name):
        raise RuntimeError("keychain locked")

    monkeypatch.setattr(cli_module.secrets, "delete", broken)
    result = invoke("uninstall", "--yes")
    assert result.exit_code == 1
    assert "keychain locked" in result.output


def seed_refine_keys():
    """Refine API keys as `pleed refine key` stores them: every preset host plus a custom server that
    is the saved address, and one for a custom server the settings no longer name."""
    settings = config.load()
    settings.refine.base_url = "https://llm.example.com:8443/v1"
    config.save(settings)
    hosts = ("api.openai.com", "openrouter.ai", "localhost:11434", "localhost:1234")
    names = [f"refine-api:{h}" for h in hosts]
    names.append("refine-api:llm.example.com:8443")
    for name in names:
        secrets.set(name, "sk-refine")
    secrets.set("refine-api:old.example.com", "sk-old")
    return names


def test_uninstall_removes_the_refine_keys_it_can_name(manager):
    seed_install()
    names = seed_refine_keys()
    result = invoke("uninstall", "--yes")
    assert result.exit_code == 0, result.output
    assert all(secrets.get(name) is None for name in names)
    # A host that is in neither the presets nor the settings cannot be found: the docs say how to
    # remove its key by hand.
    assert secrets.get("refine-api:old.example.com") == "sk-old"


def test_uninstall_goes_on_when_the_keychain_refuses_a_refine_key(manager, monkeypatch):
    seed_install()
    names = seed_refine_keys()
    real = cli_module.secrets.delete

    def refusing(name):
        if name == "refine-api:openrouter.ai":
            raise RuntimeError("keychain locked")
        real(name)

    monkeypatch.setattr(cli_module.secrets, "delete", refusing)
    result = invoke("uninstall", "--yes")
    assert result.exit_code == 1
    assert "refine-api:openrouter.ai: keychain locked" in result.output
    assert all(secrets.get(n) is None for n in names if n != "refine-api:openrouter.ai")
    assert secrets.get("openai") is None
    assert not paths.config_dir().exists() and not paths.data_dir().exists()


def test_uninstall_does_not_build_engines(manager, monkeypatch):
    seed_install()

    def forbidden(*a, **k):
        raise AssertionError("uninstall must not probe engines")

    monkeypatch.setattr(engines, "describe_all", forbidden)
    assert invoke("uninstall", "--yes").exit_code == 0
    assert secrets.get("openai") is None


def test_uninstall_asks_first(manager):
    seed_install()
    result = invoke("uninstall", input="n\n")
    assert result.exit_code != 0
    assert manager.uninstalled == 0
    assert config.path().exists()


# ---- serve -----------------------------------------------------------------------------


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def write_port(port):
    settings = config.Settings()
    settings.server.port = port
    config.save(settings)


def test_serve_exits_1_with_the_config_error(caplog):
    config.path().parent.mkdir(parents=True)
    config.path().write_text('[[outputs]]\ntype = "markdown"\ndir = "relative/out"\n', encoding="utf-8")
    result = invoke("serve")
    assert result.exit_code == 1
    assert any("absolute path" in r.getMessage() and r.levelname == "ERROR" for r in caplog.records)


class StopSoon:
    """Stands in for ``watch_stop_event``: the service manager's stop request arrives a moment after
    the start, as on Windows (runs on every OS)."""

    def __init__(self, *, first: bool = True) -> None:
        self.first = first
        self.closed = False
        self.names: list[str | None] = []

    def __call__(self, on_stop, name=None):
        import threading

        from pleed.service.windows import StopWatch

        self.names.append(name)
        threading.Timer(1.0, on_stop).start()
        return StopWatch(self.close, first=self.first)

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def pid_file(monkeypatch) -> list[str]:
    seen: list[str] = []

    def record_daemon():
        seen.append("recorded")
        return lambda: seen.append("forgotten")

    monkeypatch.setattr(cli_module, "record_daemon", record_daemon)
    return seen


def test_serve_stops_on_the_stop_event_and_records_its_pid(monkeypatch, pid_file):
    write_port(free_port())
    watch = StopSoon()
    monkeypatch.setattr(cli_module, "watch_stop_event", watch)
    result = invoke("serve")
    assert result.exit_code == 0, result.output
    assert watch.names == [None]  # the event of this PLEED_HOME
    assert watch.closed
    assert pid_file == ["recorded", "forgotten"]


def test_a_daemon_whose_stop_event_was_taken_still_records_its_pid(monkeypatch, pid_file):
    # it holds the port, so it is the daemon the manager must be able to end
    write_port(free_port())
    monkeypatch.setattr(cli_module, "watch_stop_event", StopSoon(first=False))
    result = invoke("serve")
    assert result.exit_code == 0, result.output
    assert pid_file == ["recorded", "forgotten"]


def test_a_daemon_that_cannot_get_the_port_records_no_pid(monkeypatch, pid_file):
    # a second daemon of the same home must not take the first one's place in daemon.pid
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        write_port(taken.getsockname()[1])
        monkeypatch.setattr(cli_module, "watch_stop_event", StopSoon())
        result = invoke("serve")
    assert result.exit_code != 0
    assert pid_file == []


def test_serve_takes_home_and_log_file_from_its_options(monkeypatch, tmp_path, pid_file):
    # the Windows task has no environment of its own: both come as hidden options
    home = tmp_path / "other home"
    monkeypatch.setenv("PLEED_HOME", str(home))
    port = free_port()
    write_port(port)
    monkeypatch.setenv("PLEED_HOME", str(tmp_path / "not this one"))
    monkeypatch.setattr(sys, "stdout", sys.stdout)  # serve sends both to the log file
    monkeypatch.setattr(sys, "stderr", sys.stderr)
    runner_streams = []  # the test runner's own streams: dropped, they would close its buffers
    real_log_to_file = cli_module._log_to_file

    def log_to_file(path):
        runner_streams.extend([sys.stdout, sys.stderr])
        real_log_to_file(path)

    monkeypatch.setattr(cli_module, "_log_to_file", log_to_file)
    monkeypatch.setattr(cli_module, "watch_stop_event", StopSoon())
    log = tmp_path / "logs" / "daemon.log"
    result = invoke("serve", "--home", str(home), "--log-file", str(log))
    assert result.exit_code == 0, result.output
    assert os.environ["PLEED_HOME"] == str(home)
    assert config.path().is_relative_to(home)
    text = log.read_text(encoding="utf-8")
    assert f"127.0.0.1:{port}" in text  # the server's own start line went to the file


def test_engines_provider_falls_back_to_the_last_good_settings():
    provider = cli_module._engines_provider(config.Settings())
    assert {r["name"] for r in provider()} >= {"openai"}
    config.path().parent.mkdir(parents=True, exist_ok=True)
    config.path().write_text("not [valid toml", encoding="utf-8")
    assert {r["name"] for r in provider()} >= {"openai"}  # no exception: mid-edit config is survivable
    settings = config.Settings()
    settings.transcription.engines = ["openai"]
    config.save(settings)
    assert [r["name"] for r in provider() if r["in_chain"]] == ["openai"]  # and picks up the fixed file


def test_retention_sweeper_runs_now_and_every_interval(monkeypatch):
    calls = []
    monkeypatch.setattr(
        cli_module.retention, "sweep", lambda store, settings, now_ms: calls.append(now_ms) or []
    )
    stop = cli_module._start_sweeper(SessionStore(), interval_s=0.05)
    deadline = time.monotonic() + 5
    while len(calls) < 3 and time.monotonic() < deadline:
        time.sleep(0.01)
    stop()
    settled = len(calls)
    assert settled >= 3
    time.sleep(0.15)
    assert len(calls) == settled  # stopped


def test_retention_sweeper_survives_a_failing_sweep(monkeypatch):
    calls = []

    def sweep(store, settings, now_ms):
        calls.append(now_ms)
        raise OSError("disk gone")

    monkeypatch.setattr(cli_module.retention, "sweep", sweep)
    stop = cli_module._start_sweeper(SessionStore(), interval_s=0.02)
    deadline = time.monotonic() + 5
    while len(calls) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    stop()
    assert len(calls) >= 2


def serve_process(port):
    env = {**os.environ, "PLEED_HOME": os.environ["PLEED_HOME"]}
    return subprocess.Popen(
        [sys.executable, "-m", "pleed", "serve"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def wait_for_health(port, proc, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise AssertionError(f"serve exited early: {proc.stderr.read()}")
        answer = client.health(port, timeout=0.5)
        if answer:
            return answer
        time.sleep(0.1)
    raise AssertionError("daemon did not come up")


# How the service manager stops the daemon: a signal on POSIX, the stop event on Windows.
STOPS = ["event"] if os.name == "nt" else [signal.SIGTERM, signal.SIGINT]


def stop_serve(proc, how):
    if how == "event":
        from pleed.service import windows

        assert windows.request_stop(), "the daemon does not watch its stop event"
    else:
        proc.send_signal(how)


@pytest.mark.parametrize("how", STOPS)
def test_serve_answers_health_and_stops_the_queue_on_a_signal(how):
    port = free_port()
    write_port(port)
    proc = serve_process(port)
    try:
        health = wait_for_health(port, proc)
        assert health == {"ok": True, "version": pleed.__version__, "protocol": 1}
        stop_serve(proc, how)
        _, err = proc.communicate(timeout=30)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()
    assert "queue stopped" in err
    assert client.health(port, timeout=0.3) is None


def _wait_dead(pid, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not alive(pid):
            return True
        time.sleep(0.05)
    return False


def test_serve_shuts_down_promptly_while_a_job_runs_and_leaves_no_orphan(tmp_path):
    # The daemon's pipeline is replaced by a long sleeper through a sitecustomize in the serve
    # process only; the real pipeline cannot be made to run for minutes in a test.
    hook = tmp_path / "hook"
    hook.mkdir()
    (hook / "sitecustomize.py").write_text(
        "import sys\n"
        "import pleed.queue as q\n"
        "q._PIPELINE_ARGV = (sys.executable, '-c', "
        "\"import os, sys, time; open(os.path.join(sys.argv[1], 'child.pid'), 'w').write(str(os.getpid())); "
        'time.sleep(120)")\n'
    )
    store = make_session(SID, "queued")
    pid_file = store.session_dir(SID) / "child.pid"
    port = free_port()
    write_port(port)
    env = {**os.environ, "PYTHONPATH": str(hook)}
    proc = subprocess.Popen(
        [sys.executable, "-m", "pleed", "serve"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    child = None
    try:
        wait_for_health(port, proc)
        deadline = time.monotonic() + 30
        while not (pid_file.exists() and pid_file.read_text()) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert store.get(SID).state == "processing"
        child = int(pid_file.read_text())
        started = time.monotonic()
        stop_serve(proc, STOPS[0])
        _, err = proc.communicate(timeout=30)
        elapsed = time.monotonic() - started
        orphaned = not _wait_dead(child)  # checked before the cleanup below can hide it
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()
        if child is not None:
            with contextlib.suppress(OSError):
                os.kill(child, signal.SIGTERM if os.name == "nt" else signal.SIGKILL)
    assert elapsed < 15, f"shutdown took {elapsed:.1f} s"  # well under launchd's ExitTimeOut
    assert "queue stopped" in err
    assert not orphaned, "the pipeline outlived the daemon"
    assert store.get(SID).state == "processing"  # re-queued by the next start, not marked failed
    JobQueue(store)
    assert store.get(SID).state == "queued"


def test_serve_fails_when_the_port_is_taken():
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        write_port(taken.getsockname()[1])
        proc = serve_process(taken.getsockname()[1])
        _, err = proc.communicate(timeout=30)
    assert proc.returncode != 0
    assert "queue stopped" in err  # the queue was started and is stopped again on the way out


@pytest.mark.skipif(sys.platform != "win32", reason="the ANSI code page of a Windows pipe")
def test_output_to_a_pipe_is_utf8_on_windows():
    """`pleed doctor > out.txt` and scripts: a ✓ or a Cyrillic word must not end the command."""
    env = {**os.environ, "PYTHONIOENCODING": "", "PYTHONUTF8": "0", "LANG": "ru_RU.UTF-8"}
    done = subprocess.run(
        [sys.executable, "-m", "pleed", "doctor"], check=False, capture_output=True, env=env, timeout=120
    )
    assert b"Traceback" not in done.stderr, done.stderr.decode("utf-8", "replace")
    assert "служба".encode() in done.stdout or "демон".encode() in done.stdout, done.stdout[:300]


# ---- refine and glossary commands ------------------------------------------------------------


@pytest.fixture
def no_ai_programs(monkeypatch):
    from pleed.refine import providers

    monkeypatch.setattr(providers, "find_cli", lambda name, configured=None: None)


def test_cli_glossary_import_merges_case_insensitive(tmp_path):
    settings = config.load()
    settings.glossary = [config.GlossaryEntry(term="Fast Sell", variants=["фастсел"])]
    config.save(settings)
    source = tmp_path / "terms.txt"
    source.write_text(
        "# the team's words\n"
        "fast sell: фаст сел, ФАСТСЕЛ\n"  # same term in another case: its new variants are merged
        "Дозорный: дозорный, дазорный\n"
        "\n"
        "Grafana\n"  # no variants
        "  Supreme Values :  суприм , \n"
        "Fast Sell\n"  # nothing new
        ": orphan\n" + "x" * 81 + "\n",  # no term  # a term the settings refuse
        encoding="utf-8",
    )
    result = invoke("glossary", "import", str(source))
    assert result.exit_code == 0, result.output
    assert "added 3" in result.output and "updated 1" in result.output and "skipped 3" in result.output
    glossary = {e.term: e.variants for e in config.load().glossary}
    assert list(glossary) == [
        "Fast Sell",
        "Дозорный",
        "Grafana",
        "Supreme Values",
    ]  # the stored spelling stays
    assert glossary["Fast Sell"] == ["фастсел", "фаст сел"]  # a variant is new ignoring case too
    assert glossary["Дозорный"] == ["дозорный", "дазорный"] and glossary["Grafana"] == []
    assert glossary["Supreme Values"] == ["суприм"]
    # Again: nothing new.
    again = invoke("glossary", "import", str(source))
    assert "added 0" in again.output and "updated 0" in again.output
    assert [e.term for e in config.load().glossary] == list(glossary)


def test_cli_glossary_import_missing_file_and_empty_one(tmp_path):
    missing = invoke("glossary", "import", str(tmp_path / "nope.txt"))
    assert missing.exit_code == 1
    empty = tmp_path / "empty.txt"
    empty.write_text("\n# nothing\n", encoding="utf-8")
    result = invoke("glossary", "import", str(empty))
    assert result.exit_code == 0 and "added 0" in result.output


def test_cli_glossary_export_round_trips(tmp_path):
    settings = config.load()
    settings.glossary = [
        config.GlossaryEntry(term="Fast Sell", variants=["фастсел", "фаст сел"]),
        config.GlossaryEntry(term="Grafana"),
    ]
    config.save(settings)
    result = invoke("glossary", "export")
    assert result.exit_code == 0
    assert result.output == "Fast Sell: фастсел, фаст сел\nGrafana\n"
    target = tmp_path / "out.txt"
    assert invoke("glossary", "export", str(target)).exit_code == 0
    assert target.read_text(encoding="utf-8") == result.output
    config.save(config.Settings())
    assert invoke("glossary", "import", str(target)).exit_code == 0
    assert [(e.term, e.variants) for e in config.load().glossary] == [
        ("Fast Sell", ["фастсел", "фаст сел"]),
        ("Grafana", []),
    ]


def test_cli_refine_set_command_saved_as_list():
    result = invoke("refine", "set", "--command", "llm -m 'gpt 4' --flag")
    assert result.exit_code == 0, result.output
    assert config.load().refine.command == ["llm", "-m", "gpt 4", "--flag"]
    assert "gpt" not in result.output  # arguments may hold a token: only the program is echoed
    assert invoke("refine", "set", "--clear-command").exit_code == 0
    assert config.load().refine.command is None


def test_cli_refine_set_address_and_programs(tmp_path):
    program = tmp_path / "claude"
    program.write_text("#!/bin/sh\n", encoding="utf-8")
    program.chmod(0o755)
    result = invoke(
        "refine", "set", "--base-url", "http://localhost:11434/v1", "--claude-path", str(program),
        "--codex-path", str(program),
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    refine = config.load().refine
    assert refine.base_url == "http://localhost:11434/v1"
    assert refine.claude_path == str(program) and refine.codex_path == str(program)
    assert invoke("refine", "set", "--clear-base-url").exit_code == 0
    assert config.load().refine.base_url is None
    assert config.load().refine.claude_path == str(program)  # untouched


def test_cli_refine_set_refuses_bad_input(tmp_path):
    assert invoke("refine", "set", "--claude-path", str(tmp_path / "nope")).exit_code == 1
    assert invoke("refine", "set", "--base-url", "not a url").exit_code == 1
    assert invoke("refine", "set", "--command", "a", "--clear-command").exit_code == 1
    assert invoke("refine", "set").exit_code == 1  # nothing to set
    assert config.load().refine.command is None and config.load().refine.base_url is None


def test_cli_refine_key_is_bound_to_a_host():
    for_openai = invoke("refine", "key", "--for", "openai", input="sk-secret\n")
    assert for_openai.exit_code == 0, for_openai.output
    assert secrets.get("refine-api:api.openai.com") == "sk-secret"
    assert "sk-secret" not in for_openai.output and "refine-api:api.openai.com" in for_openai.output
    assert secrets.get("refine-api") is None  # the unbound name is never written
    assert invoke("refine", "key", "--for", "openai", input="  \n").exit_code == 1  # empty: not stored
    assert secrets.get("refine-api:api.openai.com") == "sk-secret"
    other = invoke("refine", "key", "--for", "https://Llm.Example.com:8443/v1", input="k2\n")
    assert other.exit_code == 0 and secrets.get("refine-api:llm.example.com:8443") == "k2"
    assert invoke("refine", "key", "--for", "ollama", input="k3\n").exit_code == 0
    assert secrets.get("refine-api:localhost:11434") == "k3"
    assert invoke("refine", "key", "--for", "nonsense", input="k\n").exit_code == 1
    # delete: that host's key only
    assert invoke("refine", "key", "--for", "openai", "--delete").exit_code == 0
    assert secrets.get("refine-api:api.openai.com") is None
    assert secrets.get("refine-api:llm.example.com:8443") == "k2"
    assert invoke("refine", "key", "--for", "openai", "--delete").exit_code == 0  # nothing to delete is fine


def test_cli_refine_key_defaults_to_the_saved_endpoint():
    refused = invoke("refine", "key", input="k\n")  # nothing saved: no host to bind to
    assert refused.exit_code == 1 and "--for" in refused.output
    assert secrets.get("refine-api") is None
    settings = config.load()
    settings.refine = config.Refine(provider="openai-compatible", preset="openrouter", model="m")
    config.save(settings)
    assert invoke("refine", "key", input="sk-or\n").exit_code == 0
    assert secrets.get("refine-api:openrouter.ai") == "sk-or"
    assert invoke("refine", "key", "--delete").exit_code == 0
    assert secrets.get("refine-api:openrouter.ai") is None


def test_cli_refine_status_names_the_destination_and_never_the_key(no_ai_programs):
    secrets.set("refine-api:api.example.com", "sk-secret")
    secrets.set("refine-api:api.openai.com", "sk-other")
    settings = config.load()
    settings.refine = config.Refine(
        enabled=True, provider="openai-compatible", model="m", base_url="https://user:pw@api.example.com/v1",
        second_engine="gigaam",
    )  # fmt: skip
    config.save(settings)
    result = invoke("refine", "status")
    assert result.exit_code == 0, result.output
    assert "on" in result.output and "api.example.com" in result.output
    assert "sk-secret" not in result.output and "sk-other" not in result.output and "pw" not in result.output
    assert "api.openai.com" in result.output  # the hosts that have a key are listed
    data = json.loads(invoke("refine", "status", "--json").output)
    assert data["enabled"] is True and data["key_set"] is True and data["provider"] == "openai-compatible"
    assert data["key_host"] == "api.example.com"
    assert data["key_hosts"] == ["api.openai.com", "api.example.com"]
    assert data["destination"] == {"label": "api.example.com", "local": False, "kind": "api"}
    assert data["base_url"] == "https://***@api.example.com/v1"


def test_cli_refine_status_when_it_cannot_run(no_ai_programs):
    data = json.loads(invoke("refine", "status", "--json").output)
    assert data["enabled"] is False and data["destination"] is None and data["problem"]


def test_cli_refine_test_runs_the_sample(monkeypatch):
    from pleed.refine import providers

    class Fake:
        label, local, model = "Fake", True, "m"

        def complete(self, prompt, timeout_s):
            return json.dumps(
                [
                    {"i": 0, "t": "Давайте посмотрим на Fast Sell в пятницу."},
                    {"i": 1, "t": "Да."},
                    {"i": 2, "t": "Угу."},
                ],
                ensure_ascii=False,
            )

    monkeypatch.setattr(providers, "make_provider", lambda refine: Fake())
    result = invoke("refine", "test")
    assert result.exit_code == 0, result.output
    assert "Fast Sell" in result.output and "->" in result.output


def test_cli_refine_test_failure_exits_1(monkeypatch):
    from pleed.refine import providers
    from pleed.refine.providers import ProviderError

    def broken(refine):
        raise ProviderError("not_logged_in", "Claude Code is not logged in")

    monkeypatch.setattr(providers, "make_provider", broken)
    result = invoke("refine", "test")
    assert result.exit_code == 1 and "not logged in" in result.output
