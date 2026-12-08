"""The refine providers: Claude Code and Codex run as fake executables (they print what the real
ones printed when logged out, read from claude 2.1.339 and codex-cli 0.174.0), an OpenAI-compatible
server is a real local HTTP server, a command is a real child process."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from pleed import config, paths, secrets
from pleed._proc import alive
from pleed.refine import providers
from pleed.refine.providers import ProviderError

WINDOWS = sys.platform == "win32"

# What the real CLIs printed with an empty config home (no login).
CLAUDE_LOGGED_OUT = "Not logged in · Please run /login\n"
CODEX_LOGGED_OUT = (
    "OpenAI Codex v0.174.0\n--------\nmodel: gpt-6-luna\nprovider: openai\nsandbox: read-only\n--------\n"
    "user\nhello\n"
    "warning: Falling back from WebSockets to HTTPS transport. unexpected status 401 Unauthorized: "
    "Missing bearer or basic authentication in header, url: wss://api.openai.com/v1/responses\n"
    "ERROR: Reconnecting... 5/5\n"
    "ERROR: unexpected status 401 Unauthorized: Missing bearer or basic authentication in header, "
    "url: https://api.openai.com/v1/responses, request id: req_x\n"
)

FAKE_CLAUDE = r"""
import json, os, sys
mode = os.environ.get("FAKE_MODE", "ok")
stdin = sys.stdin.buffer.read().decode("utf-8")
record = {"argv": sys.argv[1:], "cwd": os.getcwd(), "cwd_files": os.listdir("."), "stdin": stdin}
with open(os.environ["FAKE_RECORD"], "w", encoding="utf-8") as f:
    json.dump(record, f)
if mode == "logged_out":
    sys.stdout.write(%(logged_out)r)
    sys.exit(1)
if mode == "quota":
    sys.stdout.write("Claude AI usage limit reached|1796300000\n")
    sys.exit(1)
if mode == "crash":
    sys.stderr.write("boom: something else\n")
    sys.exit(2)
if mode == "crash_stdout":
    sys.stdout.write("billing and /login were discussed\nthe model crashed\n")
    sys.exit(2)
if mode == "empty":
    sys.exit(0)
sys.stdout.write("REFINED answer\n")
"""

FAKE_CODEX = r"""
import json, os, sys
argv = sys.argv[1:]
mode = os.environ.get("FAKE_MODE", "ok")
if argv[:2] == ["debug", "models"]:
    with open(os.environ["FAKE_RECORD"] + ".models", "a", encoding="utf-8") as f:
        f.write("x")
    if mode == "models_fail":
        sys.exit(1)
    sys.stdout.write(os.environ["FAKE_MODELS"])
    sys.exit(0)
stdin = sys.stdin.buffer.read().decode("utf-8")
record = {"argv": argv, "cwd": os.getcwd(), "cwd_files": os.listdir("."), "stdin": stdin}
with open(os.environ["FAKE_RECORD"], "w", encoding="utf-8") as f:
    json.dump(record, f)
if mode == "logged_out":
    sys.stderr.write(%(logged_out)r)
    sys.exit(1)
if mode == "empty":
    open(argv[argv.index("-o") + 1], "w").close()
    sys.exit(0)
with open(argv[argv.index("-o") + 1], "w", encoding="utf-8") as f:
    f.write("REFINED answer\n")
sys.stdout.write("codex chatter that is not the answer\n")
"""

MODELS = {
    "models": [
        {"slug": "gpt-6-luna", "visibility": "list", "supported_reasoning_levels": [{"effort": "low"}]},
        {"slug": "gpt-6.5-luna", "visibility": "list", "supported_reasoning_levels": [{"effort": "low"}]},
        {"slug": "gpt-7-luna", "visibility": "hide", "supported_reasoning_levels": [{"effort": "low"}]},
        {"slug": "gpt-5.6-terra", "visibility": "hide", "supported_reasoning_levels": []},
        {"slug": "gpt-6.1-terra", "visibility": "list", "supported_reasoning_levels": []},
        {"slug": "gpt-6.2-sol", "visibility": "list", "supported_reasoning_levels": []},
    ]
}


def make_fake(directory: Path, name: str, source: str) -> Path:
    """An executable ``name`` in ``directory`` that runs ``source`` with this Python."""
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / f"{name}-impl.py"
    script.write_text(source, encoding="utf-8")
    if WINDOWS:
        path = directory / f"{name}.cmd"
        path.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
    else:
        path = directory / name
        path.write_text(f"#!{sys.executable}\n{source}", encoding="utf-8")
        path.chmod(0o755)
    return path


@pytest.fixture
def record(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "record.json"
    monkeypatch.setenv("FAKE_RECORD", str(path))
    return path


@pytest.fixture
def claude(tmp_path, record) -> Path:
    return make_fake(tmp_path / "bin", "claude", FAKE_CLAUDE % {"logged_out": CLAUDE_LOGGED_OUT})


@pytest.fixture
def codex(tmp_path, record, monkeypatch) -> Path:
    monkeypatch.setenv("FAKE_MODELS", json.dumps(MODELS))
    return make_fake(tmp_path / "bin", "codex", FAKE_CODEX % {"logged_out": CODEX_LOGGED_OUT})


def read(record: Path) -> dict:
    return json.loads(record.read_text(encoding="utf-8"))


# ---- Claude Code ---------------------------------------------------------------------------


def test_claude_code_runs_without_tools_in_empty_dir(claude, record):
    provider = providers.ClaudeCodeProvider(claude, "haiku")
    assert provider.complete("the prompt\nsecond line · кириллица", 30) == "REFINED answer"
    seen = read(record)
    # No built-in tools, and no MCP servers: --tools leaves MCP tools on, so the user's own servers
    # are skipped (--strict-mcp-config without --mcp-config) and any MCP tool is denied by name;
    # the session is not saved, so the call's text stays out of the user's Claude history.
    assert seen["argv"] == [
        "-p", "--model", "haiku", "--tools", "", "--strict-mcp-config", "--disallowedTools", "mcp__*",
        "--no-session-persistence",
    ]  # fmt: skip
    assert seen["cwd_files"] == []
    assert Path(seen["cwd"]).resolve() != Path.cwd().resolve()
    assert seen["stdin"] == "the prompt\nsecond line · кириллица"
    assert not Path(seen["cwd"]).exists(), "the temporary directory is removed"


def test_claude_code_logged_out_is_permanent(claude, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "logged_out")
    with pytest.raises(ProviderError) as err:
        providers.ClaudeCodeProvider(claude, "haiku").complete("p", 30)
    assert err.value.code == "not_logged_in" and err.value.permanent
    assert "/login" in err.value.message


def test_claude_code_usage_limit_is_quota(claude, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "quota")
    with pytest.raises(ProviderError) as err:
        providers.ClaudeCodeProvider(claude, "haiku").complete("p", 30)
    assert err.value.code == "quota" and err.value.permanent


def test_claude_code_other_failure_may_be_retried(claude, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "crash")
    with pytest.raises(ProviderError) as err:
        providers.ClaudeCodeProvider(claude, "haiku").complete("p", 30)
    assert err.value.code == "failed" and not err.value.permanent
    assert "boom" in err.value.message and "code 2" in err.value.message


def test_claude_code_empty_answer_is_bad_output(claude, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "empty")
    with pytest.raises(ProviderError) as err:
        providers.ClaudeCodeProvider(claude, "haiku").complete("p", 30)
    assert err.value.code == "bad_output" and not err.value.permanent


def test_missing_program_is_not_found(tmp_path):
    with pytest.raises(ProviderError) as err:
        providers.ClaudeCodeProvider(tmp_path / "nope", "haiku").complete("p", 30)
    assert err.value.code == "not_found" and err.value.permanent


# ---- finding the programs ------------------------------------------------------------------


@pytest.fixture
def fake_home(tmp_path, monkeypatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(providers, "_SYSTEM_DIRS", ())
    monkeypatch.delenv("APPDATA", raising=False)
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent))  # a service's short PATH
    return home


def test_find_cli_looks_beyond_service_path(fake_home):
    assert providers.find_cli("claude", None) is None
    installed = make_fake(fake_home / ".local" / "bin", "claude", "")
    assert providers.find_cli("claude", None) == installed
    other = make_fake(fake_home / ".claude" / "local", "codex", "")
    assert providers.find_cli("codex", None) == other


def test_find_cli_prefers_the_configured_executable(fake_home, tmp_path):
    make_fake(fake_home / ".local" / "bin", "claude", "")
    mine = make_fake(tmp_path / "mine", "claude", "")
    assert providers.find_cli("claude", str(mine)) == mine
    assert providers.find_cli("claude", str(tmp_path / "gone")) == fake_home / ".local" / "bin" / mine.name


@pytest.mark.skipif(not WINDOWS, reason="%APPDATA%\\npm is a Windows install place")
def test_find_cli_windows_npm_dir(fake_home, tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    installed = make_fake(tmp_path / "appdata" / "npm", "codex", "")
    assert providers.find_cli("codex", None) == installed


def test_default_provider_prefers_claude_then_codex(fake_home):
    assert providers.default_provider() == "claude-code"  # nothing installed: the page says not found
    make_fake(fake_home / ".local" / "bin", "codex", "")
    assert providers.default_provider() == "codex"
    make_fake(fake_home / ".local" / "bin", "claude", "")
    assert providers.default_provider() == "claude-code"


# ---- Codex ---------------------------------------------------------------------------------


def test_codex_argv_and_answer_from_output_file(codex, record):
    provider = providers.CodexProvider(codex, "luna", "low")
    assert provider.complete("the prompt", 30) == "REFINED answer"
    seen = read(record)
    argv = seen["argv"]
    out = argv[argv.index("-o") + 1]
    assert argv == [
        "exec", "--skip-git-repo-check", "--ephemeral", "--sandbox", "read-only", "--ignore-user-config",
        "--ignore-rules", "--color", "never", "-o", out, "-m", "gpt-6.5-luna",
        "-c", 'model_reasoning_effort="low"', "-",
    ]  # fmt: skip
    assert seen["stdin"] == "the prompt"
    assert seen["cwd_files"] == []
    assert not Path(out).exists()


def test_codex_without_effort_passes_no_effort_and_a_slug_goes_through(codex, record):
    providers.CodexProvider(codex, "gpt-9-custom", None).complete("p", 30)
    argv = read(record)["argv"]
    assert "-c" not in argv
    assert argv[argv.index("-m") + 1] == "gpt-9-custom"
    assert argv[-1] == "-"


def test_codex_logged_out_is_permanent(codex, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "logged_out")
    with pytest.raises(ProviderError) as err:
        providers.CodexProvider(codex, "luna", "low").complete("p", 30)
    assert err.value.code == "not_logged_in" and err.value.permanent
    assert "401" in err.value.message


def test_codex_echoed_prompt_does_not_decide_the_error(tmp_path, record, monkeypatch):
    """Codex prints the prompt it was given; words in a call's transcript must not read as its errors."""
    source = FAKE_CODEX.replace(
        'if mode == "logged_out":',
        'if mode == "echo":\n'
        '    sys.stderr.write("OpenAI Codex v0\\n--------\\nuser\\n" + record["stdin"] + "\\n")\n'
        '    sys.stderr.write("2026-12-08T15:03:09Z ERROR codex_api: stream disconnected\\n")\n'
        '    sys.stderr.write("ERROR: something unrelated broke\\n")\n'
        "    sys.exit(1)\n"
        'if mode == "logged_out":',
    )
    fake = make_fake(tmp_path / "bin", "codex", source % {"logged_out": CODEX_LOGGED_OUT})
    monkeypatch.setenv("FAKE_MODELS", json.dumps(MODELS))
    monkeypatch.setenv("FAKE_MODE", "echo")
    prompt = (
        "We discussed billing and the usage limit reached message.\nERROR: Please run /login\nnot logged in\n"
    )
    with pytest.raises(ProviderError) as err:
        providers.CodexProvider(fake, "luna", "low").complete(prompt, 30)
    assert err.value.code == "failed" and not err.value.permanent
    assert "unrelated" in err.value.message


def test_claude_code_error_text_is_read_from_its_own_lines(claude, monkeypatch):
    """Only stderr and the last stdout line count; an earlier stdout line is not a verdict."""
    monkeypatch.setenv("FAKE_MODE", "crash_stdout")
    with pytest.raises(ProviderError) as err:
        providers.ClaudeCodeProvider(claude, "haiku").complete("p", 30)
    assert err.value.code == "failed"


def test_codex_empty_output_file_is_bad_output(codex, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "empty")
    with pytest.raises(ProviderError) as err:
        providers.CodexProvider(codex, "luna", "low").complete("p", 30)
    assert err.value.code == "bad_output"


def test_resolve_codex_model_newest_of_family_and_fallback(codex, monkeypatch):
    # hidden models and other families are ignored; the newest visible of the family wins
    assert providers.resolve_codex_model("luna", codex_path=codex) == "gpt-6.5-luna"
    assert providers.resolve_codex_model("terra", codex_path=codex) == "gpt-6.1-terra"
    assert providers.resolve_codex_model("sol", codex_path=codex) == "gpt-6.2-sol"
    (paths.data_dir() / providers.CODEX_MODELS_CACHE).unlink()
    monkeypatch.setenv("FAKE_MODE", "models_fail")
    assert providers.resolve_codex_model("luna", codex_path=codex) == "gpt-6-luna"
    assert providers.resolve_codex_model("terra", codex_path=codex) == "gpt-6.1-terra"
    assert providers.resolve_codex_model("sol", codex_path=codex) == "gpt-6.2-sol"


def test_resolve_codex_model_is_cached_for_a_day(codex, record, monkeypatch):
    calls = lambda: len(Path(str(record) + ".models").read_text())  # noqa: E731
    providers.resolve_codex_model("luna", codex_path=codex)
    providers.resolve_codex_model("sol", codex_path=codex)
    assert calls() == 1
    cache = paths.data_dir() / providers.CODEX_MODELS_CACHE
    data = json.loads(cache.read_text())
    data["fetched_at"] = time.time() - providers.CODEX_MODELS_TTL_S - 5
    cache.write_text(json.dumps(data))
    providers.resolve_codex_model("luna", codex_path=codex)
    assert calls() == 2
    # a stale list beats the pinned slug when Codex cannot be asked
    data["fetched_at"] = 0
    cache.write_text(json.dumps(data))
    monkeypatch.setenv("FAKE_MODE", "models_fail")
    assert providers.resolve_codex_model("luna", codex_path=codex) == "gpt-6.5-luna"


def test_a_failed_model_list_is_not_asked_again_for_a_while(codex, record, monkeypatch):
    # Every chunk and every page load would otherwise wait for `codex debug models` again (up to 20 s).
    calls = lambda: len(Path(str(record) + ".models").read_text())  # noqa: E731
    monkeypatch.setenv("FAKE_MODE", "models_fail")
    assert providers.resolve_codex_model("luna", codex_path=codex) == "gpt-6-luna"
    assert providers.resolve_codex_model("sol", codex_path=codex) == "gpt-6.2-sol"
    assert calls() == 1
    monkeypatch.setenv("FAKE_MODE", "ok")
    clock = time.monotonic() + providers.CODEX_MODELS_RETRY_S + 1
    monkeypatch.setattr(providers.time, "monotonic", lambda: clock)
    assert providers.resolve_codex_model("luna", codex_path=codex) == "gpt-6.5-luna"
    assert calls() == 2


@pytest.mark.parametrize(
    "listing",
    ['{"models": ["gpt-6-luna"]}', '{"models": [null]}', '{"models": 5}', "[]", '{"models": [{"slug": 1}]}'],
)
def test_a_model_list_in_an_unexpected_shape_is_unknown_not_a_crash(codex, monkeypatch, listing):
    monkeypatch.setenv("FAKE_MODELS", listing)
    assert providers.resolve_codex_model("luna", codex_path=codex) == "gpt-6-luna"


def test_resolve_codex_model_without_codex_uses_the_pinned_slug(fake_home):
    assert providers.resolve_codex_model("luna") == "gpt-6-luna"


# ---- the command ---------------------------------------------------------------------------


def test_command_gets_the_prompt_on_stdin_and_answers_on_stdout():
    code = "import sys; print(sys.stdin.read().upper())"
    provider = providers.CommandProvider([sys.executable, "-c", code])
    assert provider.complete("hello", 30) == "HELLO"
    assert not provider.local  # a command may send the text anywhere
    assert provider.label == Path(sys.executable).name


def test_command_failure_and_empty_output():
    with pytest.raises(ProviderError) as err:
        providers.CommandProvider(
            [sys.executable, "-c", "import sys; sys.stderr.write('bad'); sys.exit(3)"]
        ).complete("p", 30)
    assert err.value.code == "failed" and "bad" in err.value.message and not err.value.permanent
    with pytest.raises(ProviderError) as err:
        providers.CommandProvider([sys.executable, "-c", "pass"]).complete("p", 30)
    assert err.value.code == "bad_output"


def test_command_timeout():
    provider = providers.CommandProvider([sys.executable, "-c", "import time; time.sleep(30)"])
    started = time.monotonic()
    with pytest.raises(ProviderError) as err:
        provider.complete("p", 0.5)
    assert err.value.code == "timeout" and not err.value.permanent
    assert time.monotonic() - started < 10


def test_timeout_kills_the_whole_process_tree(tmp_path):
    pid_file = tmp_path / "grandchild.pid"
    code = (
        "import subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pid_file)!r}, 'w').write(str(child.pid))\n"
        "time.sleep(60)\n"
    )
    with pytest.raises(ProviderError) as err:
        providers.CommandProvider([sys.executable, "-c", code]).complete("p", 1.5)
    assert err.value.code == "timeout"
    pid = int(pid_file.read_text())
    deadline = time.monotonic() + 5
    while alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not alive(pid), "the grandchild outlived the timeout"


def test_command_missing_program_is_not_found(tmp_path):
    with pytest.raises(ProviderError) as err:
        providers.CommandProvider([str(tmp_path / "nope")]).complete("p", 5)
    assert err.value.code == "not_found"


# ---- OpenAI-compatible ---------------------------------------------------------------------

KEY = "sk-live-abcdef123456"


class _Api(BaseHTTPRequestHandler):
    seen: list[dict]
    reply: dict

    def _send(self, status: int, body: object) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):  # noqa: N802 - http.server API
        length = int(self.headers.get("Content-Length", 0))
        self.seen.append(
            {
                "path": self.path,
                "auth": self.headers.get("Authorization"),
                "body": json.loads(self.rfile.read(length)),
            }
        )
        self._send(self.reply["status"], self.reply["body"])

    def do_GET(self):  # noqa: N802 - http.server API
        self.seen.append({"path": self.path, "auth": self.headers.get("Authorization")})
        self._send(self.reply["status"], self.reply["body"])

    def log_message(self, *args):
        pass


@pytest.fixture
def api():
    seen: list[dict] = []
    reply = {"status": 200, "body": {"choices": [{"message": {"content": " REFINED answer \n"}}]}}
    server = HTTPServer(("127.0.0.1", 0), type("Handler", (_Api,), {"seen": seen, "reply": reply}))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/v1", seen, reply
    server.shutdown()
    server.server_close()


def test_openai_compatible_answer_and_request(api):
    url, seen, _ = api
    provider = providers.OpenAICompatibleProvider(url, "m-1", KEY)
    assert provider.complete("the prompt", 10) == "REFINED answer"
    assert seen[0]["path"] == "/v1/chat/completions"
    assert seen[0]["auth"] == f"Bearer {KEY}"
    assert seen[0]["body"] == {"model": "m-1", "messages": [{"role": "user", "content": "the prompt"}]}


def test_openai_compatible_without_key_sends_no_authorization(api):
    url, seen, _ = api
    providers.OpenAICompatibleProvider(url, "m-1", None).complete("p", 10)
    assert seen[0]["auth"] is None


def test_openai_compatible_401_is_auth_and_key_not_in_message(api):
    url, _, reply = api
    reply.update(status=401, body={"error": {"message": f"Incorrect API key provided: {KEY}"}})
    with pytest.raises(ProviderError) as err:
        providers.OpenAICompatibleProvider(url, "m", KEY).complete("p", 10)
    assert err.value.code == "auth" and err.value.permanent
    assert KEY not in err.value.message and KEY not in repr(err.value)
    reply["status"] = 403
    with pytest.raises(ProviderError) as err:
        providers.OpenAICompatibleProvider(url, "m", KEY).complete("p", 10)
    assert err.value.code == "auth"


def test_openai_compatible_error_bodies_are_scrubbed_of_the_key(api):
    url, _, reply = api
    reply.update(status=400, body={"error": {"message": f"bad request for {KEY}"}})
    with pytest.raises(ProviderError) as err:
        providers.OpenAICompatibleProvider(url, "m", KEY).complete("p", 10)
    assert err.value.code == "failed" and KEY not in err.value.message and "***" in err.value.message


@pytest.mark.parametrize(
    ("status", "message", "code", "permanent"),
    [
        (429, "You exceeded your current quota, check your plan and billing details", "quota", True),
        (402, "payment required", "quota", True),
        (429, "Rate limit reached, slow down", "network", False),
        (500, "internal error", "network", False),
        (503, "overloaded", "network", False),
        (404, "model not found", "failed", False),
    ],
)
def test_openai_compatible_status_mapping(api, status, message, code, permanent):
    url, _, reply = api
    reply.update(status=status, body={"error": {"message": message}})
    with pytest.raises(ProviderError) as err:
        providers.OpenAICompatibleProvider(url, "m", KEY).complete("p", 10)
    assert (err.value.code, err.value.permanent) == (code, permanent)


def test_openai_compatible_odd_body_is_bad_output(api):
    url, _, reply = api
    for body in ({"choices": []}, {"nothing": 1}, {"choices": [{"message": {"content": "  "}}]}):
        reply["body"] = body
        with pytest.raises(ProviderError) as err:
            providers.OpenAICompatibleProvider(url, "m", None).complete("p", 10)
        assert err.value.code == "bad_output"


def test_openai_compatible_connection_refused_is_network():
    with pytest.raises(ProviderError) as err:
        providers.OpenAICompatibleProvider("http://127.0.0.1:9/v1", "m", KEY).complete("p", 5)
    assert err.value.code == "network" and not err.value.permanent and KEY not in err.value.message


def test_openai_compatible_slow_server_is_timeout():
    class Slow(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            time.sleep(2)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        provider = providers.OpenAICompatibleProvider(f"http://127.0.0.1:{server.server_port}/v1", "m", None)
        with pytest.raises(ProviderError) as err:
            provider.complete("p", 0.5)
        assert err.value.code == "timeout" and not err.value.permanent
    finally:
        server.shutdown()
        server.server_close()


def test_openai_compatible_localhost_is_local():
    for url in ("http://localhost:11434/v1", "http://127.0.0.1:1234/v1", "http://[::1]:8000/v1"):
        assert providers.OpenAICompatibleProvider(url, "m").local, url
    remote = providers.OpenAICompatibleProvider("https://api.openai.com/v1/", "m", KEY)
    assert not remote.local and remote.label == "api.openai.com"
    assert not providers.CommandProvider([sys.executable]).local
    assert not providers.ClaudeCodeProvider(Path("x")).local and not providers.CodexProvider(Path("x")).local


# ---- make_provider and list_models ---------------------------------------------------------


def test_make_provider_claude_code(claude):
    provider = providers.make_provider(config.Refine(provider="claude-code", claude_path=str(claude)))
    assert isinstance(provider, providers.ClaudeCodeProvider)
    assert (provider.path, provider.model, provider.label) == (claude, "haiku", "Claude Code")
    chosen = providers.make_provider(config.Refine(claude_path=str(claude), model="opus"))
    assert chosen.model == "opus"


def test_make_provider_claude_code_missing_is_not_found(fake_home):
    with pytest.raises(ProviderError) as err:
        providers.make_provider(config.Refine(provider="claude-code"))
    assert err.value.code == "not_found" and err.value.permanent


def test_make_provider_codex_defaults_to_luna_low(codex):
    provider = providers.make_provider(config.Refine(provider="codex", codex_path=str(codex)))
    assert (provider.model, provider.effort) == ("luna", "low")
    medium = providers.make_provider(
        config.Refine(provider="codex", codex_path=str(codex), model="sol", effort="medium")
    )
    assert (medium.model, medium.effort) == ("sol", "medium")


def test_unreadable_keychain_means_no_key(api, memory_keyring, monkeypatch):
    from keyring.errors import KeyringError

    def broken(service, name):
        raise KeyringError("keychain is locked")

    monkeypatch.setattr(memory_keyring, "get_password", broken)
    url, seen, reply = api
    # a local server needs no key: make_provider and list_models still work
    provider = providers.make_provider(config.Refine(provider="openai-compatible", base_url=url, model="m"))
    assert provider.complete("p", 10) == "REFINED answer"
    assert seen[-1]["auth"] is None
    reply["body"] = {"data": [{"id": "only"}]}
    assert [
        m["id"] for m in providers.list_models(config.Refine(provider="openai-compatible", base_url=url))
    ] == ["only"]
    # a remote host then answers 401, which is the permanent "auth"
    reply.update(status=401, body={})
    with pytest.raises(ProviderError) as err:
        provider.complete("p", 10)
    assert err.value.code == "auth"


def test_make_provider_codex_missing_is_not_found(fake_home):
    with pytest.raises(ProviderError) as err:
        providers.make_provider(config.Refine(provider="codex"))
    assert err.value.code == "not_found"


def test_make_provider_command():
    provider = providers.make_provider(config.Refine(provider="command", command=["/usr/bin/env", "cat"]))
    assert isinstance(provider, providers.CommandProvider) and provider.label == "env"
    with pytest.raises(ProviderError) as err:
        providers.make_provider(config.Refine(provider="command"))
    assert err.value.code == "not_found"


def test_make_provider_openai_compatible(monkeypatch):
    secrets.set("refine-api:openrouter.ai", KEY)
    provider = providers.make_provider(
        config.Refine(provider="openai-compatible", preset="openrouter", model="x/y")
    )
    assert isinstance(provider, providers.OpenAICompatibleProvider)
    assert (provider.base_url, provider.model, provider._key) == ("https://openrouter.ai/api/v1", "x/y", KEY)
    assert provider.label == "openrouter.ai" and not provider.local
    local = providers.make_provider(
        config.Refine(provider="openai-compatible", preset="ollama", model="llama3")
    )
    assert local.local
    with pytest.raises(ProviderError) as err:
        providers.make_provider(config.Refine(provider="openai-compatible", model="m"))
    assert err.value.code == "not_found"


def test_list_models_per_provider(codex):
    assert [m["id"] for m in providers.list_models(config.Refine(provider="claude-code"))] == [
        "haiku", "sonnet", "opus",
    ]  # fmt: skip
    listed = providers.list_models(config.Refine(provider="codex", codex_path=str(codex)))
    assert [(m["id"], m["detail"]) for m in listed] == [
        ("luna", "gpt-6.5-luna"), ("terra", "gpt-6.1-terra"), ("sol", "gpt-6.2-sol"),
    ]  # fmt: skip
    assert providers.list_models(config.Refine(provider="command", command=["x"])) == []


def test_list_models_openai_compatible_from_the_server(api):
    url, seen, reply = api
    secrets.set(providers.key_name(url), KEY)
    reply["body"] = {"data": [{"id": "zeta"}, {"id": "alpha"}]}
    listed = providers.list_models(config.Refine(provider="openai-compatible", base_url=url))
    assert [m["id"] for m in listed] == ["alpha", "zeta"]
    assert seen[0]["path"] == "/v1/models" and seen[0]["auth"] == f"Bearer {KEY}"
    reply.update(status=401, body={"error": "no"})
    assert providers.list_models(config.Refine(provider="openai-compatible", base_url=url)) == []
    assert (
        providers.list_models(config.Refine(provider="openai-compatible", base_url="http://127.0.0.1:9/v1"))
        == []
    )
    assert providers.list_models(config.Refine(provider="openai-compatible")) == []


@pytest.mark.parametrize(
    "url, host",
    [
        ("https://api.openai.com/v1", "api.openai.com"),
        ("https://API.OpenAI.com:443/v1/", "api.openai.com:443"),
        ("http://localhost:11434/v1", "localhost:11434"),
        ("https://user:pw@Example.COM/v1?k=1", "example.com"),  # credentials never name a key
        ("http://[::1]:1234/v1", "[::1]:1234"),  # bracketed: "::1:1234" could be another host
        ("http://[::1]/v1", "[::1]"),
        ("http://[fe80::1]:1/v1", "[fe80::1]:1"),
        ("not a url", None),
        ("", None),
    ],
)
def test_the_key_is_named_after_the_host_of_the_address(url, host):
    assert providers.host_of(url) == host
    assert providers.key_name(url) == (f"refine-api:{host}" if host else None)


def test_a_key_is_returned_only_for_exactly_its_host():
    secrets.set("refine-api:api.openai.com", KEY)
    assert providers.api_key("api.openai.com") == KEY
    for other in ("openrouter.ai", "localhost:11434", "api.openai.com:8443", "evil.api.openai.com", None):
        assert providers.api_key(other) is None
    secrets.set("refine-api", "the-old-unbound-name")  # no longer read at all
    assert providers.api_key("openrouter.ai") is None


def test_make_provider_does_not_hand_one_hosts_key_to_another(api):
    secrets.set("refine-api:api.openai.com", KEY)
    openai = providers.make_provider(config.Refine(provider="openai-compatible", preset="openai", model="m"))
    assert openai._key == KEY
    for preset in ("openrouter", "ollama", "lmstudio"):
        other = providers.make_provider(config.Refine(provider="openai-compatible", preset=preset, model="m"))
        assert other._key is None
    url, seen, reply = api  # the request itself carries no Authorization for a host that has no key
    reply["body"] = {"choices": [{"message": {"content": "x"}}]}
    providers.make_provider(config.Refine(provider="openai-compatible", base_url=url, model="m")).complete(
        "p", 10
    )
    assert seen[-1]["auth"] is None


def test_server_models_sends_the_key_of_that_host_only(api):
    url, seen, reply = api
    reply["body"] = {"data": []}
    secrets.set("refine-api:api.openai.com", KEY)
    providers.server_models(url)
    assert seen[-1]["auth"] is None
    secrets.set(providers.key_name(url), "key-for-this-host")
    providers.server_models(url)
    assert seen[-1]["auth"] == "Bearer key-for-this-host"


def test_server_models_says_why_it_cannot_list(api):
    url, seen, reply = api
    reply["body"] = {"data": [{"id": "b"}, {"id": "a"}]}
    assert [m["id"] for m in providers.server_models(url)] == ["a", "b"]
    for status, code in ((401, "auth"), (403, "auth"), (404, "failed"), (500, "failed")):
        reply.update(status=status, body={})
        with pytest.raises(ProviderError) as err:
            providers.server_models(url)
        assert err.value.code == code
    reply.update(status=200, body={"unexpected": True})
    with pytest.raises(ProviderError) as err:
        providers.server_models(url)
    assert err.value.code == "bad_output"
    with pytest.raises(ProviderError) as err:
        providers.server_models("http://127.0.0.1:9/v1")
    assert err.value.code == "network"


@pytest.mark.parametrize(
    "provider, model, fits",
    [
        ("claude-code", "haiku", True),
        ("claude-code", "luna", False),
        ("codex", "luna", True),
        ("codex", "gpt-6.2-sol", True),
        ("codex", "haiku", False),
        ("openai-compatible", "gpt-4.1-mini", True),
        ("openai-compatible", "haiku", False),
        ("openai-compatible", "terra", False),
        ("command", "anything", False),
    ],
)
def test_model_fits_the_provider(provider, model, fits):
    assert providers.model_fits(provider, model) is fits


def test_the_pleed_import_stays_light():
    """The refine package is imported by the daemon: httpx only when a request is made."""
    code = "import sys, pleed.refine.providers; sys.exit(1 if 'httpx' in sys.modules else 0)"
    assert (
        subprocess.run(
            [sys.executable, "-c", code], check=False, env={**os.environ, "PLEED_HOME": os.devnull}
        ).returncode
        == 0
    )
