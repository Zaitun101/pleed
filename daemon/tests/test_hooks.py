"""Post-transcript hooks: the webhook and the run-command, their failure records and the retry path."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from pleed import cli as cli_module
from pleed import config, hooks, secrets
from pleed._proc import alive as _alive
from pleed.cli import app
from pleed.config import Settings
from pleed.model import Segment, Speaker, Transcript
from pleed.pipeline import run as run_module
from pleed.queue import JobQueue, NotRetryable, RunResult
from pleed.store import SessionStore

NOW = 1_800_000_000_000
T0 = 1_796_292_930_000
SID = "meet-20261203T101530-k3x7"
URL = "https://hooks.example.test/in/SECRET-PATH-123"
runner = CliRunner()


def transcript(session_id: str = SID) -> Transcript:
    return Transcript(
        session_id=session_id,
        platform="meet",
        title="Weekly",
        meeting_code="abc-defg-hij",
        started_at=T0,
        ended_at=T0 + 90_500,
        speakers=[Speaker(id="anna", name="Anna", attribution="stream")],
        segments=[Segment(speaker_id="anna", start_ms=0, end_ms=2000, text="Hello there")],
        coverage=1.0,
    )


def settings_with(**hook_values) -> Settings:
    return Settings.model_validate({"hooks": hook_values})


class Net:
    """A scripted HTTP server for the webhook: one status (or exception) per attempt."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests: list[httpx.Request] = []
        self.sleeps: list[float] = []
        self.transport = httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers[min(len(self.requests), len(self.answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer, text="body")

    def run(self, settings, written=(Path("/out/a.md"), Path("/out/a.json")), t=None):
        return hooks.run_all(
            t or transcript(), list(written), settings, sleep=self.sleeps.append, transport=self.transport
        )


# ---- webhook ---------------------------------------------------------------------------


def test_webhook_payload_and_retry():
    net = Net(500, 503, 200)
    settings = settings_with(webhook_url=URL, webhook_headers={"X-Plain": "v"})
    (result,) = net.run(settings)
    assert result.hook == "webhook" and result.ok and result.error is None
    assert len(net.requests) == 3
    assert net.sleeps == [2.0, 8.0]
    request = net.requests[-1]
    assert request.method == "POST" and str(request.url) == URL
    assert request.headers["content-type"] == "application/json"
    assert request.headers["x-plain"] == "v"
    payload = json.loads(request.content)
    assert payload["event"] == "transcript.ready"
    assert payload["session"] == SID
    assert payload["title"] == "Weekly" and payload["platform"] == "meet"
    assert payload["started_at"] == "2026-12-03T10:15:30Z"
    assert payload["duration_s"] == 90.5
    assert payload["outputs"] == [str(Path("/out/a.md")), str(Path("/out/a.json"))]
    assert payload["transcript"]["session_id"] == SID
    assert payload["transcript"]["segments"][0]["text"] == "Hello there"
    assert payload["transcript"]["speakers"][0]["name"] == "Anna"


def test_webhook_client_error_is_not_retried():
    net = Net(404)
    (result,) = net.run(settings_with(webhook_url=URL))
    assert not result.ok and result.error == "HTTP 404"
    assert len(net.requests) == 1 and net.sleeps == []


def test_webhook_gives_up_after_three_attempts_and_never_names_the_url():
    net = Net(httpx.ConnectError(f"cannot reach {URL}"), 500, 502)
    (result,) = net.run(settings_with(webhook_url=URL))
    assert not result.ok and len(net.requests) == 3
    assert result.error == "HTTP 502"
    net = Net(httpx.ConnectError(f"cannot reach {URL}"))
    (result,) = net.run(settings_with(webhook_url=URL))
    assert not result.ok and len(net.requests) == 3 and net.sleeps == [2.0, 8.0]
    assert "SECRET-PATH" not in result.error and "ConnectError" in result.error


@pytest.mark.parametrize("url", ["ftp://hooks.example.test/x", "not a url", "hooks.example.test/x"])
def test_webhook_url_must_be_http(url):
    net = Net(200)
    (result,) = net.run(settings_with(webhook_url=url))
    assert not result.ok and "http" in result.error and net.requests == []


def test_webhook_does_not_follow_redirects():
    net = Net(302)
    (result,) = net.run(settings_with(webhook_url=URL))
    assert not result.ok and result.error == "HTTP 302" and len(net.requests) == 1


def test_no_hooks_configured_runs_nothing():
    net = Net(200)
    assert net.run(Settings()) == []
    assert net.requests == []


# ---- keychain headers ------------------------------------------------------------------


def test_keychain_header_resolved_not_logged(caplog):
    secrets.set("hook-token", "Bearer s3cr3t-value")
    net = Net(500, 500, 500)
    settings = settings_with(
        webhook_url=URL, webhook_headers={"Authorization": "keychain:hook-token", "X-Plain": "v"}
    )
    with caplog.at_level(logging.DEBUG):
        (result,) = net.run(settings)
    assert all(r.headers["authorization"] == "Bearer s3cr3t-value" for r in net.requests)
    assert not result.ok
    haystack = caplog.text + repr(result) + (result.error or "") + (result.detail or "")
    assert "s3cr3t-value" not in haystack and "SECRET-PATH" not in haystack
    # The settings as stored and as the API shows them keep the reference, not the value.
    assert settings.hooks.webhook_headers["Authorization"] == "keychain:hook-token"
    assert "s3cr3t-value" not in settings.model_dump_json()


def test_keychain_reference_is_shown_as_written_by_the_api(client, auth):
    stored = config.load()
    stored.hooks.webhook_url = URL
    stored.hooks.webhook_headers = {"Authorization": "keychain:hook-token"}
    config.save(stored)
    secrets.set("hook-token", "Bearer s3cr3t-value")
    body = client.get("/v1/settings", headers=auth).json()
    assert body["settings"]["hooks"]["webhook_headers"] == {"Authorization": "keychain:hook-token"}
    assert "s3cr3t-value" not in json.dumps(body)
    assert "hooks" in body["readonly"]


def test_missing_keychain_entry_fails_without_sending():
    net = Net(200)
    settings = settings_with(webhook_url=URL, webhook_headers={"Authorization": "keychain:nope"})
    (result,) = net.run(settings)
    assert not result.ok and "keychain" in result.error and "nope" in result.error
    assert net.requests == []


# ---- run-command -----------------------------------------------------------------------

DUMP = (
    "import json, os, sys\n"
    "keys = ('PLEED_TRANSCRIPT', 'PLEED_SESSION', 'PLEED_OUTPUTS')\n"
    "json.dump({'argv': sys.argv[2:], 'cwd': os.getcwd(), 'env': {k: os.environ.get(k) for k in keys}},\n"
    "          open(sys.argv[1], 'w'))\n"
)


def test_run_command_env_and_argv_no_shell(tmp_path):
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    dump = tmp_path / "dump.json"
    tricky = ["a b; touch should-not-exist", "$HOME", "*"]
    settings = settings_with(run_command=[sys.executable, "-c", DUMP, str(dump), *tricky])
    written = [out_dir / "x.srt", out_dir / "x.md", out_dir / "x.json"]
    (result,) = hooks.run_all(transcript(), written, settings)
    assert result.hook == "run_command" and result.ok, result
    seen = json.loads(dump.read_text())
    assert seen["argv"] == tricky  # passed through untouched: no shell, no expansion
    assert not (out_dir / "should-not-exist").exists() and not Path("should-not-exist").exists()
    assert Path(seen["cwd"]).resolve() == out_dir.resolve()
    env = seen["env"]
    assert env["PLEED_TRANSCRIPT"] == str(out_dir / "x.md")  # first Markdown or JSON output
    assert env["PLEED_SESSION"] == SID
    assert json.loads(env["PLEED_OUTPUTS"]) == [str(p) for p in written]


def test_run_command_transcript_falls_back_to_json_then_empty(tmp_path):
    dump = tmp_path / "dump.json"
    settings = settings_with(run_command=[sys.executable, "-c", DUMP, str(dump)])
    hooks.run_all(transcript(), [tmp_path / "x.srt", tmp_path / "x.json"], settings)
    assert json.loads(dump.read_text())["env"]["PLEED_TRANSCRIPT"] == str(tmp_path / "x.json")
    hooks.run_all(transcript(), [tmp_path / "x.srt"], settings)
    assert json.loads(dump.read_text())["env"]["PLEED_TRANSCRIPT"] == ""


def test_run_command_failure_is_reported(tmp_path):
    code = "import sys; sys.stderr.write('bad thing happened'); sys.exit(3)"
    (result,) = hooks.run_all(transcript(), [], settings_with(run_command=[sys.executable, "-c", code]))
    assert not result.ok and "exit code 3" in result.error and "bad thing happened" in result.error


def test_run_command_that_cannot_start_is_reported():
    (result,) = hooks.run_all(transcript(), [], settings_with(run_command=["/nonexistent/pleed-hook"]))
    assert not result.ok and "cannot start" in result.error


def test_hook_timeout_does_not_fail_session(tmp_path):
    pid_file = tmp_path / "pid"
    code = f"import os, time; open({str(pid_file)!r}, 'w').write(str(os.getpid())); time.sleep(60)"
    settings = settings_with(run_command=[sys.executable, "-c", code], run_timeout_s=1)
    started = time.monotonic()
    (result,) = hooks.run_all(transcript(), [], settings)
    assert time.monotonic() - started < 10
    assert not result.ok and "timed out" in result.error
    pid = int(pid_file.read_text())
    deadline = time.monotonic() + 5
    while _alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _alive(pid), "the timed-out command is still running"


# ---- the pipeline step, the session record and the retry path --------------------------


def stored_session(store: SessionStore, *, with_marker: bool) -> Path:
    """A done session whose audio is gone, with a transcript on disk (a STT run would fail here)."""
    store.append_events(
        SID,
        [
            {
                "type": "session_start", "protocol": 1, "session": SID, "platform": "meet",
                "meeting_code": "abc-defg-hij", "title": "Weekly", "url": "https://meet.example.test/x",
                "started_at": T0, "ext_version": "0.1.0", "browser": "chrome/120",
            }
        ],
        now_ms=NOW,
    )  # fmt: skip
    store.set_state(SID, "done", outputs=[])
    d = store.session_dir(SID)
    run_module.write_transcript(d, transcript())
    if with_marker:
        (d / hooks.HOOKS_FAILED).touch()
    return d


def pipeline_settings(tmp_path: Path, **hook_values) -> Settings:
    return Settings.model_validate(
        {
            "outputs": [{"type": "json", "dir": str(tmp_path / "out")}],
            "hooks": hook_values,
            "transcription": {"engines": ["fake"]},
        }
    )


def test_pipeline_runs_hooks_after_outputs_and_keeps_a_marker_on_failure(tmp_path):
    d = stored_session(SessionStore(), with_marker=True)
    dump = tmp_path / "dump.json"
    ok_hook = {"run_command": [sys.executable, "-c", DUMP, str(dump)]}
    written, results = run_module.run_session_with_hooks(d, pipeline_settings(tmp_path, **ok_hook))
    assert [r.ok for r in results] == [True]
    assert len(written) == 1 and written[0].exists()  # the transcript was reused: no audio needed
    assert json.loads(dump.read_text())["env"]["PLEED_TRANSCRIPT"] == str(written[0])
    assert not (d / hooks.HOOKS_FAILED).exists()  # a clean run clears the marker
    failing = {"run_command": [sys.executable, "-c", "raise SystemExit(2)"]}
    _, results = run_module.run_session_with_hooks(d, pipeline_settings(tmp_path, **failing))
    assert [r.ok for r in results] == [False]
    assert (d / hooks.HOOKS_FAILED).exists()


def test_a_hooks_only_retry_reruns_only_the_hooks_that_failed(tmp_path):
    """The webhook got `transcript.ready` already; only the run-command failed. Its retry must not
    deliver the webhook a second time."""
    d = stored_session(SessionStore(), with_marker=False)
    (d / hooks.HOOKS_FAILED).write_text(json.dumps(["run_command"]), encoding="utf-8")
    dump = tmp_path / "dump.json"
    settings = pipeline_settings(
        tmp_path, webhook_url="http://127.0.0.1:9/never", run_command=[sys.executable, "-c", DUMP, str(dump)]
    )
    _, results = run_module.run_session_with_hooks(d, settings)
    assert [(r.hook, r.ok) for r in results] == [("run_command", True)]
    assert not (d / hooks.HOOKS_FAILED).exists()


def test_the_marker_names_the_hooks_that_failed(tmp_path):
    d = stored_session(SessionStore(), with_marker=True)  # an old, empty marker: every hook runs
    failing = {"run_command": [sys.executable, "-c", "raise SystemExit(2)"]}
    _, results = run_module.run_session_with_hooks(d, pipeline_settings(tmp_path, **failing))
    assert [r.hook for r in results] == ["run_command"]
    assert json.loads((d / hooks.HOOKS_FAILED).read_text(encoding="utf-8")) == ["run_command"]


def test_pipeline_reports_hook_errors_on_its_result_line(tmp_path, monkeypatch, capsys):
    d = stored_session(SessionStore(), with_marker=True)
    failing = {"run_command": [sys.executable, "-c", "raise SystemExit(2)"]}
    monkeypatch.setattr(config, "load", lambda: pipeline_settings(tmp_path, **failing))
    assert run_module.main([str(d)]) == 0  # the failed hook does not fail the run
    result = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert result["error"] is None and len(result["outputs"]) == 1
    (error,) = result["hook_errors"]
    assert error["hook"] == "run_command" and "exit code 2" in error["error"]
    assert isinstance(error["at"], int)


def test_a_failed_hook_leaves_the_session_done_and_a_clean_rerun_clears_it():
    store = SessionStore()
    stored_session(store, with_marker=False)
    store.set_state(SID, "queued")
    bad = [{"hook": "webhook", "error": "HTTP 500", "at": NOW}]
    runs = iter(
        [RunResult(ok=True, outputs=["o.json"], hook_errors=bad), RunResult(ok=True, outputs=["o.json"])]
    )
    queue = JobQueue(store, lambda d: next(runs), clock=lambda: NOW)
    queue.tick(NOW)
    info = store.get(SID)
    assert info.state == "done" and info.error is None
    assert [e.model_dump() for e in info.hook_errors] == bad
    store.set_state(SID, "queued")
    queue.tick(NOW)
    assert store.get(SID).state == "done" and store.get(SID).hook_errors == []


def test_retry_of_a_hook_failure_needs_no_audio_but_a_plain_done_session_does():
    store = SessionStore()
    d = stored_session(store, with_marker=False)
    queue = JobQueue(store, lambda d: RunResult(ok=True))
    with pytest.raises(NotRetryable, match="audio"):
        queue.retry(SID)
    (d / hooks.HOOKS_FAILED).touch()
    queue.retry(SID)  # hooks only: the stored transcript is reused, no speech-to-text
    assert store.get(SID).state == "queued"


def test_hook_errors_show_in_the_api(client, auth, tmp_path):
    store = SessionStore(tmp_path / "sessions")  # the root the ``client`` fixture serves
    stored_session(store, with_marker=True)
    store.set_state(SID, "done", hook_errors=[{"hook": "webhook", "error": "HTTP 500", "at": NOW}])
    listed = client.get("/v1/sessions", headers=auth).json()
    assert listed[0]["hook_errors"] == [{"hook": "webhook", "error": "HTTP 500", "at": NOW}]
    assert client.get("/v1/status", headers=auth).json()["hook_failures"] == 1


# ---- config ----------------------------------------------------------------------------


def test_hooks_defaults():
    h = config.Hooks()
    assert h.run_command is None and h.webhook_url is None
    assert h.webhook_headers == {} and h.run_timeout_s == 120


def test_string_run_command_migrates_once_and_is_saved_as_a_list(caplog):
    path = config.path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("[hooks]\nrun_command = \"notify --title 'call done' now\"\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        loaded = config.load()
    assert loaded.hooks.run_command == ["notify", "--title", "call done", "now"]
    assert "run_command" in caplog.text and "list" in caplog.text
    assert "run_command = [" in path.read_text(encoding="utf-8")
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        again = config.load()
    assert again.hooks.run_command == loaded.hooks.run_command
    assert caplog.text == ""  # the notice is one-time


def test_empty_string_run_command_means_none():
    path = config.path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('[hooks]\nrun_command = ""\n', encoding="utf-8")
    assert config.load().hooks.run_command is None


# ---- pleed hooks test -------------------------------------------------------------


def done_session_with_files(tmp_path: Path, sid: str = SID) -> tuple[SessionStore, Path]:
    store = SessionStore()
    stored_session(store, with_marker=False)
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    md = out / "call.md"
    md.write_text("# call", encoding="utf-8")
    store.set_state(sid, "done", outputs=[str(md)])
    return store, md


def invoke(*args):
    return runner.invoke(app, list(args))


def test_hooks_test_cli(tmp_path):
    _, md = done_session_with_files(tmp_path)
    dump = tmp_path / "dump.json"
    s = config.load()
    s.hooks.run_command = [sys.executable, "-c", DUMP, str(dump)]
    config.save(s)
    result = invoke("hooks", "test")
    assert result.exit_code == 0, result.output
    assert "run_command: ok" in result.output
    seen = json.loads(dump.read_text())
    assert seen["env"]["PLEED_SESSION"] == SID
    assert seen["env"]["PLEED_TRANSCRIPT"] == str(md)
    assert SessionStore().get(SID).hook_errors == []  # a test never alters the session

    s.hooks.run_command = [sys.executable, "-c", "raise SystemExit(4)"]
    config.save(s)
    result = invoke("hooks", "test", "--session", SID)
    assert result.exit_code == 1
    assert "run_command: FAILED" in result.output and "exit code 4" in result.output


def test_hooks_test_cli_runs_the_webhook_too(tmp_path, monkeypatch):
    done_session_with_files(tmp_path)
    s = config.load()
    s.hooks.webhook_url = URL
    config.save(s)
    seen = {}

    def fake_run_all(t, written, settings, **kwargs):
        seen.update(session=t.session_id, written=written)
        return [hooks.HookResult("webhook", True, None, "HTTP 200")]

    monkeypatch.setattr(cli_module.hooks, "run_all", fake_run_all)
    result = invoke("hooks", "test")
    assert result.exit_code == 0, result.output
    assert "webhook: ok" in result.output and "HTTP 200" in result.output
    assert URL not in result.output and "SECRET-PATH" not in result.output
    assert seen["session"] == SID and [p.name for p in seen["written"]] == ["call.md"]


def test_hooks_test_cli_refuses_without_hooks_or_a_done_session(tmp_path):
    assert invoke("hooks", "test").exit_code == 1  # nothing recorded yet
    done_session_with_files(tmp_path)
    result = invoke("hooks", "test")
    assert result.exit_code == 1 and "no hooks" in result.output.lower()
    s = config.load()
    s.hooks.run_command = [sys.executable, "-c", "pass"]
    config.save(s)
    result = invoke("hooks", "test", "--session", "meet-20261203T999999-zzzz")
    assert result.exit_code == 1 and "no session" in result.output


def test_status_and_sessions_show_hook_failures(tmp_path, monkeypatch):
    store, _ = done_session_with_files(tmp_path)
    store.set_state(SID, "done", hook_errors=[{"hook": "webhook", "error": "HTTP 500", "at": NOW}])
    out = invoke("sessions").output
    assert "hook failed: webhook" in out
    as_json = json.loads(invoke("sessions", "--json").output)
    assert as_json[0]["hook_errors"][0]["error"] == "HTTP 500"


def test_pipeline_subprocess_module_still_imports_light():
    """hooks.py is imported by the queue in the daemon: no heavy imports at module level."""
    code = "import sys, pleed.hooks; sys.exit(1 if 'httpx' in sys.modules else 0)"
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0


# ---- fix round 1 -----------------------------------------------------------------------

SECRET = "Bearer s3cr3t-value"


class _Capture(BaseHTTPRequestHandler):
    seen: list[dict[str, str]]

    def do_POST(self):  # noqa: N802 - http.server API
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.seen.append({k.lower(): v for k, v in self.headers.items()})
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):  # silence the test output
        pass


@pytest.fixture
def local_server():
    """A real HTTP server on a loopback socket; yields (url, list of received header dicts)."""
    seen: list[dict[str, str]] = []
    handler = type("Handler", (_Capture,), {"seen": seen})
    server = HTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/hook", seen
    server.shutdown()
    server.server_close()


def test_keychain_value_with_a_trailing_newline_is_trimmed_and_sent(local_server):
    url, seen = local_server
    secrets.set("hook-token", SECRET + "\n")  # what `echo token | security add-...` stores
    settings = settings_with(webhook_url=url, webhook_headers={"Authorization": "keychain:hook-token"})
    (result,) = hooks.run_all(transcript(), [], settings)
    assert result.ok, result
    assert seen[0]["authorization"] == SECRET


@pytest.mark.parametrize("bad", ["Bearer s3cr3t\x01-value", "Bearer s3cr3t\n-value", "Bearer s3cr3t-valüe"])
def test_keychain_value_with_control_characters_is_rejected_naming_only_the_reference(
    local_server, caplog, bad
):
    url, seen = local_server
    secrets.set("hook-token", bad)
    settings = settings_with(webhook_url=url, webhook_headers={"Authorization": "keychain:hook-token"})
    with caplog.at_level(logging.DEBUG):
        (result,) = hooks.run_all(transcript(), [], settings)
    assert not result.ok and "keychain:hook-token" in result.error
    assert seen == []  # nothing sent, no retries wasted on a deterministic error
    haystack = caplog.text + repr(result)
    assert "s3cr3t" not in haystack


def test_plain_header_value_with_control_characters_is_rejected_by_header_name():
    net = Net(200)
    settings = settings_with(webhook_url=URL, webhook_headers={"X-Note": "a\nb"})
    (result,) = net.run(settings)
    assert not result.ok and "X-Note" in result.error and net.requests == []
    assert "a\nb" not in result.error


def test_secret_is_scrubbed_in_every_form_from_errors_and_logs(monkeypatch, caplog):
    secrets.set("hook-token", SECRET + "\n")
    leak = (
        f"raw {SECRET + chr(10)} repr {(SECRET + chr(10))!r} bytes {(SECRET + chr(10)).encode()!r} {SECRET}"
    )

    def boom(*args, **kwargs):
        raise RuntimeError(leak)

    monkeypatch.setattr(hooks, "_webhook", boom)
    settings = settings_with(webhook_url=URL, webhook_headers={"Authorization": "keychain:hook-token"})
    with caplog.at_level(logging.DEBUG):
        (result,) = hooks.run_all(transcript(), [], settings)
    assert not result.ok
    haystack = caplog.text + result.error
    assert "s3cr3t" not in haystack and "SECRET-PATH" not in haystack


def test_scrub_covers_raw_repr_and_bytes_forms():
    secret = "tok\nen\x01x"
    text = f"a {secret} b {secret!r} c {secret.encode()!r} d {json.dumps(secret)}"
    cleaned = hooks._scrub(text, secret)
    assert "tok" not in cleaned and "en" not in cleaned.replace("hidden", "")


def test_httpx_is_a_base_dependency():
    import tomllib

    pyproject = Path(__file__).parents[1] / "pyproject.toml"
    deps = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["dependencies"]
    assert any(d.replace(" ", "").startswith("httpx>=") for d in deps)


def test_one_shared_kill_and_reap_helper():
    from pleed import _proc, queue

    assert queue.kill_tree is _proc.kill_tree and hooks.kill_tree is _proc.kill_tree
    assert queue.reap is _proc.reap and hooks.reap is _proc.reap
    for module in (queue, hooks):
        source = Path(module.__file__).read_text(encoding="utf-8")
        assert "def _kill_tree" not in source and "def _reap" not in source


def test_settings_api_masks_plain_header_values_and_keeps_keychain_references(client, auth):
    stored = config.load()
    stored.hooks.webhook_url = URL
    stored.hooks.webhook_headers = {"Authorization": "keychain:hook-token", "X-Api": "plain-secret-1"}
    config.save(stored)
    body = client.get("/v1/settings", headers=auth).json()
    shown = body["settings"]["hooks"]["webhook_headers"]
    assert shown == {"Authorization": "keychain:hook-token", "X-Api": "••••"}
    assert "plain-secret-1" not in json.dumps(body)
    # A client that echoes the masked settings back changes nothing and is not refused.
    assert client.put("/v1/settings", json=body["settings"], headers=auth).status_code == 200
    assert config.load().hooks.webhook_headers["X-Api"] == "plain-secret-1"
    # Changing a header is still refused.
    body["settings"]["hooks"]["webhook_headers"]["X-Api"] = "other"
    assert client.put("/v1/settings", json=body["settings"], headers=auth).status_code == 400


# the inline `pleed process` path


def add_audio(store, sid=SID):
    streams = store.session_dir(sid) / "streams"
    streams.mkdir(exist_ok=True)
    (streams / "lane0.webm").write_bytes(b"AUDIO")


def test_process_inline_records_and_clears_hook_errors(monkeypatch):
    monkeypatch.setattr(cli_module.client, "health", lambda *a, **k: None)
    store = SessionStore()
    stored_session(store, with_marker=False)
    add_audio(store)
    bad = [{"hook": "webhook", "error": "HTTP 500", "at": NOW}]
    answers = iter(
        [RunResult(ok=True, outputs=["o.json"], hook_errors=bad), RunResult(ok=True, outputs=["o.json"])]
    )
    monkeypatch.setattr(cli_module, "subprocess_runner", lambda d: next(answers))
    result = invoke("process", SID, "--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["hook_errors"] == bad
    assert [e.model_dump() for e in store.get(SID).hook_errors] == bad
    assert store.get(SID).state == "done"
    assert invoke("process", SID).exit_code == 0
    assert store.get(SID).hook_errors == []
    # the text form says so too
    monkeypatch.setattr(cli_module, "subprocess_runner", lambda d: RunResult(ok=True, hook_errors=bad))
    out = invoke("process", SID).output
    assert "hook failed: webhook" in out or "webhook" in out and "HTTP 500" in out


# hooks-only reuse must not swallow audio that arrived after the transcript


def done_with_audio_and_marker(store):
    store.append_events(SID, [start_json()], now_ms=NOW)
    store.put_chunk(SID, "lane0", 0, T0, b"AUDIO", now_ms=NOW)
    store.append_events(SID, [{"type": "session_end", "t": T0, "reason": "left"}], now_ms=NOW)
    store.set_state(SID, "done", outputs=[])
    d = store.session_dir(SID)
    run_module.write_transcript(d, transcript())
    (d / hooks.HOOKS_FAILED).touch()
    return d


def start_json():
    return {
        "type": "session_start", "protocol": 1, "session": SID, "platform": "meet",
        "meeting_code": "abc-defg-hij", "title": "Weekly", "url": "https://meet.example.test/x",
        "started_at": T0, "ext_version": "0.1.0", "browser": "chrome/120",
    }  # fmt: skip


def test_late_chunk_after_a_hook_failure_is_transcribed_not_reused():
    store = SessionStore()
    d = done_with_audio_and_marker(store)
    assert run_module._reusable_transcript(d) is not None  # nothing new: hooks-only reuse is right
    assert store.put_chunk(SID, "lane0", 1, T0 + 2000, b"MORE", now_ms=NOW + 1)
    assert store.get(SID).stale
    seen = {}

    def runner(session_dir):
        seen["marker"] = (session_dir / hooks.HOOKS_FAILED).exists()
        seen["reusable"] = run_module._reusable_transcript(session_dir)
        return RunResult(ok=True, outputs=[])

    queue = JobQueue(store, runner, clock=lambda: NOW + 10_000_000)
    queue.tick(NOW + 10_000_000)  # stale -> ended
    queue.tick(NOW + 20_000_000)  # ended -> queued -> run
    assert seen == {"marker": False, "reusable": None}  # a full run: speech-to-text sees the new chunk


def test_late_chunk_during_processing_also_drops_the_marker():
    store = SessionStore()
    d = done_with_audio_and_marker(store)
    store.set_state(SID, "queued")

    def runner(session_dir):  # the chunk arrives while the pipeline runs; its run then leaves a marker
        store.put_chunk(SID, "lane0", 1, T0 + 2000, b"MORE", now_ms=NOW + 1)
        (session_dir / hooks.HOOKS_FAILED).touch()
        return RunResult(ok=True, outputs=[], hook_errors=[{"hook": "webhook", "error": "x", "at": NOW}])

    queue = JobQueue(store, runner, clock=lambda: NOW + 10_000_000)
    queue.tick(NOW + 10_000_000)
    assert not (d / hooks.HOOKS_FAILED).exists()
    assert store.get(SID).state == "ended"  # queued again for a full run


def test_manual_retry_of_a_stale_session_drops_the_marker_and_the_old_errors():
    store = SessionStore()
    d = done_with_audio_and_marker(store)
    store.set_state(SID, "done", hook_errors=[{"hook": "webhook", "error": "x", "at": NOW}])
    store.put_chunk(SID, "lane0", 1, T0 + 2000, b"MORE", now_ms=NOW + 1)
    JobQueue(store, lambda d: RunResult(ok=True)).retry(SID)
    assert not (d / hooks.HOOKS_FAILED).exists()
    assert store.get(SID).state == "queued" and store.get(SID).hook_errors == []


def test_retry_clears_shown_hook_errors_while_the_job_waits():
    store = SessionStore()
    done_with_audio_and_marker(store)
    store.set_state(SID, "done", hook_errors=[{"hook": "webhook", "error": "x", "at": NOW}])
    JobQueue(store, lambda d: RunResult(ok=True)).retry(SID)
    assert store.get(SID).hook_errors == []


def test_process_again_of_a_done_session_with_failed_hooks_transcribes_again():
    """«Process again» on the page (queue.retry) after changing the engine or language: with the
    audio still there it is a full run, not a silent reuse of the old transcript."""
    store = SessionStore()
    d = done_with_audio_and_marker(store)
    seen = {}

    def runner(session_dir):
        seen["reusable"] = run_module._reusable_transcript(session_dir)
        return RunResult(ok=True, outputs=[])

    queue = JobQueue(store, runner, clock=lambda: NOW + 10_000_000)
    queue.retry(SID)
    assert not (d / hooks.HOOKS_FAILED).exists()
    queue.tick(NOW + 10_000_000)
    assert seen == {"reusable": None}  # the pipeline transcribes


def test_retry_of_a_done_session_without_audio_still_reruns_only_the_hooks():
    store = SessionStore()
    d = done_with_audio_and_marker(store)
    shutil.rmtree(d / "streams")
    JobQueue(store, lambda d: RunResult(ok=True)).retry(SID)
    assert (d / hooks.HOOKS_FAILED).exists() and store.get(SID).state == "queued"


# the run-command dies with its pipeline


KILL_SCRIPT = """
import sys
from pathlib import Path
from pleed import hooks
from pleed.config import Settings
from pleed.model import Transcript

d = Path(sys.argv[1])
code = "import os, time; open(%r, 'w').write(str(os.getpid())); time.sleep(120)" % str(d / "slept.pid")
hook = {"run_command": [sys.executable, "-c", code], "run_timeout_s": 100}
settings = Settings.model_validate({"hooks": hook})
t = Transcript(session_id="s", platform="meet", title="t", meeting_code="c", started_at=0)
hooks.run_all(t, [], settings, pid_file=d / hooks.COMMAND_PID_FILE)
"""


def test_run_command_is_killed_when_the_queue_kills_the_pipeline(tmp_path):
    from pleed.queue import subprocess_runner

    script = tmp_path / "fake_pipeline.py"
    script.write_text(KILL_SCRIPT, encoding="utf-8")
    session_dir = tmp_path / "session"
    session_dir.mkdir()
    holder = {}

    def run():
        holder["result"] = subprocess_runner(session_dir, timeout=3, argv=[sys.executable, str(script)])

    thread = threading.Thread(target=run)
    thread.start()
    thread.join(30)
    assert not thread.is_alive()
    assert holder["result"].error == "timeout"
    pid = int((session_dir / "slept.pid").read_text())
    deadline = time.monotonic() + 5
    while _alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _alive(pid), "the run-command outlived its pipeline"
    assert not (session_dir / hooks.COMMAND_PID_FILE).exists()


# ---- fix round 2 -----------------------------------------------------------------------


def test_chunk_arriving_while_a_hooks_retry_is_queued_gets_transcribed():
    store = SessionStore()
    d = done_with_audio_and_marker(store)
    store.set_state(SID, "failed")  # a retry of a failed run reuses its transcript
    queue = JobQueue(store, lambda d: RunResult(ok=True))
    queue.retry(SID)  # not stale: the marker stays, the run would only redo the hooks
    assert (d / hooks.HOOKS_FAILED).exists() and store.get(SID).state == "queued"
    store.put_chunk(SID, "lane0", 1, T0 + 2000, b"MORE", now_ms=NOW + 1)  # queued -> ended, not stale
    info = store.get(SID)
    assert info.state == "ended" and not info.stale
    assert not (d / hooks.HOOKS_FAILED).exists()
    seen = {}

    def runner(session_dir):
        seen["reusable"] = run_module._reusable_transcript(session_dir)
        return RunResult(ok=True, outputs=[])

    queue = JobQueue(store, runner, clock=lambda: NOW + 10_000_000)
    queue.tick(NOW + 10_000_000)
    queue.tick(NOW + 20_000_000)
    assert seen == {"reusable": None}  # a full run: speech-to-text sees the new chunk


def test_late_event_for_a_queued_session_also_drops_the_markers():
    store = SessionStore()
    d = done_with_audio_and_marker(store)
    JobQueue(store, lambda d: RunResult(ok=True)).retry(SID)
    store.append_events(SID, [{"type": "title", "t": T0 + 5, "title": "New"}], now_ms=NOW + 1)
    assert store.get(SID).state == "ended" and not (d / hooks.HOOKS_FAILED).exists()


def test_reuse_markers_are_the_ones_the_pipeline_and_hooks_write():
    from pleed import store as store_module

    assert set(store_module.REUSE_MARKERS) == {run_module.OUTPUTS_FAILED, hooks.HOOKS_FAILED}


def test_stored_transcript_is_not_reused_when_a_stream_file_is_newer():
    store = SessionStore()
    d = done_with_audio_and_marker(store)
    assert run_module._reusable_transcript(d) is not None
    stream_file = d / "streams" / "lane0.webm"
    later = (d / run_module.TRANSCRIPT_FILENAME).stat().st_mtime + 10
    os.utime(stream_file, (later, later))
    assert run_module._reusable_transcript(d) is None
    pending = d / "streams" / ".pending" / "lane0"
    pending.mkdir(parents=True)
    (pending / "5").write_bytes(b"x")  # a parked chunk counts as new material too
    os.utime(stream_file, (later - 100, later - 100))
    os.utime(pending / "5", (later, later))
    assert run_module._reusable_transcript(d) is None


def test_short_plain_header_values_are_not_treated_as_secrets():
    net = Net(401)
    settings = settings_with(
        webhook_url=URL,
        webhook_headers={"X-Version": "1", "X-Api": "plain-secret-1"},
        run_command=[sys.executable, "-c", "raise SystemExit(1)"],
    )
    webhook, command = net.run(settings, written=[])
    assert webhook.error == "HTTP 401" and command.error == "exit code 1"
    # a long plain value still counts as a secret
    leak = hooks._scrub("failed with plain-secret-1 here", *hooks._sensitive(settings))
    assert "plain-secret-1" not in leak and "<hidden>" in leak


def test_keychain_is_read_only_when_a_webhook_is_configured(monkeypatch):
    calls = []
    monkeypatch.setattr(secrets, "get", calls.append)
    settings = settings_with(
        webhook_headers={"Authorization": "keychain:hook-token"}, run_command=[sys.executable, "-c", "pass"]
    )
    (result,) = hooks.run_all(transcript(), [], settings)
    assert result.ok and calls == []


def test_the_command_pid_file_holds_the_commands_pid_while_it_runs(tmp_path):
    pid_file = tmp_path / hooks.COMMAND_PID_FILE
    code = (
        "import os, sys, time; time.sleep(0.5); "
        f"sys.exit(0 if open({str(pid_file)!r}).read() == str(os.getpid()) else 3)"
    )
    # the base interpreter: on Windows a venv's python.exe is a launcher whose pid is not the script's
    settings = settings_with(run_command=[getattr(sys, "_base_executable", sys.executable), "-c", code])
    (result,) = hooks.run_all(transcript(), [], settings, pid_file=pid_file)
    assert result.ok, result
    assert not pid_file.exists() and list(tmp_path.iterdir()) == []  # removed, no temp file left behind


def test_payload_says_whether_the_text_was_refined():
    from pleed.model import RefineInfo

    settings = Settings()
    assert hooks._payload(transcript(), [], settings)["refined"] is False
    for status, refined in (("refined", True), ("partial", True), ("fallback", False), ("reverted", False)):
        t = transcript().model_copy(update={"refine": RefineInfo(status=status, provider="Codex", model="m")})
        assert hooks._payload(t, [], settings)["refined"] is refined
