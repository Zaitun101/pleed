"""Who answers the refine prompts: Claude Code or Codex (the user's own logged-in CLI), any
OpenAI-compatible server, or a command of the user's.

Every provider takes a prompt and returns the model's text, or raises :class:`ProviderError` whose
``code`` says what the refine stage should do: a *permanent* one (no such program, logged out, bad
key, quota spent) means every later chunk would fail the same way, so the stage stops at once and
keeps what it has; the others may pass on a retry. Programs get the prompt on stdin and run in a
fresh empty directory: Claude Code gets no built-in tools and no MCP servers; Codex runs in a
read-only sandbox (it cannot change files or reach the network, but can read files), so a prompt
that came from a call's words cannot make them change anything.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol
from urllib.parse import urlsplit

from keyring.errors import KeyringError

from pleed import _fs, config, paths, secrets
from pleed._proc import child_options, kill_tree, reap, track, write_pid_file

if TYPE_CHECKING:
    import httpx

__all__ = [
    "CODEX_FAMILIES",
    "ClaudeCodeProvider",
    "CodexProvider",
    "CommandProvider",
    "OpenAICompatibleProvider",
    "PID_FILE_ENV",
    "Provider",
    "ProviderError",
    "KEY_PREFIX",
    "api_key",
    "default_provider",
    "find_cli",
    "host_of",
    "key_name",
    "known_key_hosts",
    "list_models",
    "make_provider",
    "model_fits",
    "resolve_codex_model",
    "server_models",
]

ErrorCode = Literal[
    "not_found", "not_logged_in", "auth", "quota", "network", "timeout", "bad_output", "failed"
]
PERMANENT_CODES = frozenset({"not_found", "not_logged_in", "auth", "quota"})

CLAUDE_MODELS = (("haiku", "Haiku"), ("sonnet", "Sonnet"), ("opus", "Opus"))
CLAUDE_DEFAULT_MODEL = "haiku"
# A Codex model is chosen by family; the slug of the newest one is looked up, these are the fallback.
CODEX_FAMILIES = {"luna": "gpt-6-luna", "terra": "gpt-6.1-terra", "sol": "gpt-6.2-sol"}
CODEX_DEFAULT_FAMILY = "luna"
CODEX_DEFAULT_EFFORT = "low"
CODEX_MODELS_TTL_S = 24 * 3600
CODEX_MODELS_TIMEOUT_S = 20.0
CODEX_MODELS_RETRY_S = 300.0  # a failed `codex debug models` is not run again for this long
CODEX_MODELS_CACHE = "codex-models.json"
LIST_TIMEOUT_S = 10.0
ERROR_CHARS = 300  # of a program's output kept in an error message
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
# Where a CLI is installed that a service's short PATH does not include.
_SYSTEM_DIRS = ("/opt/homebrew/bin", "/usr/local/bin")
_HOME_DIRS = (".local/bin", ".claude/local")

# What a failing CLI says (lower case). Checked in this order; the real logged-out messages were
# read from claude 2.1.339 ("Not logged in · Please run /login", exit 1, on stdout) and codex-cli
# 0.174.0 (no "login" in it: "unexpected status 401 Unauthorized: Missing bearer or basic
# authentication in header", exit 1, after ~15 s of reconnects).
_LOGIN_HINTS = (
    "/login",
    "not logged in",
    "codex login",
    "invalid api key",
    "401 unauthorized",
    "missing bearer",
)
_QUOTA_HINTS = (
    "usage limit",
    "limit reached",
    "hit your limit",
    "out of credits",
    "insufficient_quota",
    "exceeded your current quota",
    "billing",
)
_NETWORK_HINTS = ("could not resolve", "connection refused", "connection reset", "network is unreachable")
_BILLING_HINTS = ("quota", "billing", "credit", "insufficient", "balance", "payment")


class ProviderError(Exception):
    """The provider could not answer. ``message`` never holds the API key."""

    def __init__(self, code: ErrorCode, message: str = "") -> None:
        self.code = code
        self.permanent = code in PERMANENT_CODES
        self.message = message or code.replace("_", " ")
        super().__init__(self.message)


class Provider(Protocol):
    label: str  # for the privacy line: "Claude Code", the host of the URL, the program's name
    local: bool  # whether the prompt stays on this machine

    def complete(self, prompt: str, timeout_s: float) -> str: ...


KEY_PREFIX = "refine-api"
# Where ``_run`` keeps the pid of the program it waits on, set by the queue for the refine process: the
# program leads a process group of its own (POSIX), out of reach of the kill of the refine process.
PID_FILE_ENV = "PLEED_PROVIDER_PID_FILE"


def host_of(url: str) -> str | None:
    """``hostname[:port]`` of an http(s) address, lower case, credentials left out; None for anything
    else. The name a server's API key is kept under."""
    try:
        parts = urlsplit(url.strip())
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not host:
        return None
    host = host.lower()
    if ":" in host:  # IPv6: bracketed, so "::1" on port 1234 never reads as another address
        host = f"[{host}]"
    return f"{host}:{port}" if port else host


def key_name(url: str) -> str | None:
    """The keychain entry of the key for the server at ``url`` (``refine-api:<host>``)."""
    host = host_of(url)
    return f"{KEY_PREFIX}:{host}" if host else None


def known_key_hosts(refine: config.Refine) -> list[str]:
    """The hosts a stored key can be found for: every preset's and the saved endpoint's. The keychain
    cannot list entries, so a key for a server the settings no longer name stays out of reach."""
    urls = [url for _, url in config.REFINE_PRESETS.values()]
    if endpoint := refine.endpoint():
        urls.append(endpoint)
    return list(dict.fromkeys(h for url in urls if (h := host_of(url))))


def api_key(host: str | None) -> str | None:
    """The key stored for exactly ``host`` (``host_of`` of the address that is about to be called), or
    None. A key is bound to the host it was stored for: it never goes to another address, whatever a
    preset or a request names. An unreadable keychain is "no key" (a local server needs none, a remote
    one answers 401, which is the permanent ``auth``), never a crash of the stage."""
    if not host:
        return None
    try:
        return secrets.get(f"{KEY_PREFIX}:{host}")
    except KeyringError:
        return None


def _extra_dirs() -> list[str]:
    dirs = list(_SYSTEM_DIRS) + [str(Path.home() / d) for d in _HOME_DIRS]
    if sys.platform == "win32" and (appdata := os.environ.get("APPDATA")):
        dirs.append(str(Path(appdata) / "npm"))
    return dirs


def find_cli(name: Literal["claude", "codex"], configured: str | None) -> Path | None:
    """The program: the configured path when it is executable, else a search of PATH plus the
    places an installer leaves it (a service starts with a short PATH, without ``~/.local/bin``)."""
    if configured:
        path = Path(configured).expanduser()
        if path.is_file() and os.access(path, os.X_OK):
            return path
    search = os.pathsep.join([os.environ.get("PATH", ""), *_extra_dirs()])
    found = shutil.which(name, path=search)
    return Path(found) if found else None


def default_provider() -> config.RefineProvider:
    if find_cli("claude", None):
        return "claude-code"
    if find_cli("codex", None):
        return "codex"
    return "claude-code"  # the settings page then says it is not found


# --- running a program -------------------------------------------------------------------------


@dataclass(frozen=True)
class _Result:
    code: int
    out: str
    err: str


def _scrub(text: str, secret: str | None = None) -> str:
    return text.replace(secret, "***") if secret else text


def _tail(text: str, secret: str | None = None) -> str:
    return " ".join(_scrub(text, secret).split())[-ERROR_CHARS:]


def _run(argv: list[str], stdin: str, timeout_s: float, cwd: Path, name: str) -> _Result:
    """Run ``argv`` with ``stdin``; past the timeout the whole process tree is killed. While it runs,
    its pid is in the file ``PID_FILE_ENV`` names (if set), for a kill from outside."""
    try:
        proc = subprocess.Popen(  # noqa: S603 - an argument list, shell never involved
            argv,
            cwd=cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            **child_options(),
        )
    except FileNotFoundError:
        raise ProviderError("not_found", f"{name} was not found") from None
    except OSError as exc:
        raise ProviderError("failed", f"cannot start {name}: {exc.strerror or exc}") from None
    track(proc)
    pid_file = Path(raw) if (raw := os.environ.get(PID_FILE_ENV)) else None
    if pid_file is not None:  # right after the start: the shortest window a kill can fall into
        write_pid_file(pid_file, proc.pid)
    try:
        # Bytes, not text mode: text mode on Windows turns every "\n" of the prompt into "\r\n",
        # and the CLI's echo of the prompt then no longer matches it.
        raw_out, raw_err = proc.communicate(stdin.encode("utf-8"), timeout=timeout_s)
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        reap(proc)
        raise ProviderError("timeout", f"{name} did not answer within {timeout_s:g} s") from None
    except BaseException:
        kill_tree(proc)
        raise
    finally:
        if pid_file is not None:
            pid_file.unlink(missing_ok=True)
    return _Result(proc.returncode, _decode(raw_out), _decode(raw_err))


def _decode(data: bytes | None) -> str:
    return (data or b"").decode("utf-8", errors="replace").replace("\r\n", "\n")


# A line of the CLI's own log: a timestamp, "ERROR ...", "warning: ...", a reconnect notice.
_CLI_LINE = re.compile(r"^(\d{4}-\d\d-\d\dT|error\b|warning\b|reconnecting)", re.IGNORECASE)
_OWN_ERROR = re.compile(r"(^|\s)error\b", re.IGNORECASE)
_LAST_LINES = 5


def _own_lines(result: _Result, prompt: str, *, echoes_prompt: bool) -> list[str]:
    """What the CLI itself said, not what it was fed. Codex prints the prompt it received (the
    words of a call: "billing", "/login"), so that block is removed and only its error and warning
    lines plus the last few remain. Claude Code echoes nothing: its stderr and last stdout line."""
    if not echoes_prompt:
        out = [ln for ln in result.out.splitlines() if ln.strip()]
        return [ln for ln in result.err.splitlines() if ln.strip()] + out[-1:]
    text = f"{result.out}\n{result.err}"
    if prompt.strip():
        text = text.replace(prompt.strip(), "")
    kept: list[str] = []
    in_prompt = False
    for line in text.splitlines():
        if line.strip() == "user":  # the banner's "user" marker; a prompt we could not cut verbatim follows
            in_prompt = True
        elif in_prompt and _CLI_LINE.match(line.strip()):
            in_prompt = False
        if not in_prompt and line.strip():
            kept.append(line.strip())
    return [ln for ln in kept if _OWN_ERROR.search(ln) or ln.lower().startswith("warning")] + kept[
        -_LAST_LINES:
    ]


def _failure_of(result: _Result, name: str, prompt: str, *, echoes_prompt: bool = False) -> ProviderError:
    """A non-zero exit of a CLI, told apart by what the CLI said (Claude Code says "Not logged in"
    on stdout)."""
    lines = _own_lines(result, prompt, echoes_prompt=echoes_prompt)
    lowered = "\n".join(lines).lower()
    tail = _tail("\n".join(dict.fromkeys(lines[-_LAST_LINES:])))
    if any(hint in lowered for hint in _LOGIN_HINTS):
        return ProviderError("not_logged_in", f"{name} is not logged in: {tail}")
    if any(hint in lowered for hint in _QUOTA_HINTS):
        return ProviderError("quota", f"{name} reports its usage limit: {tail}")
    if any(hint in lowered for hint in _NETWORK_HINTS):
        return ProviderError("network", f"{name} could not connect: {tail}")
    return ProviderError("failed", f"{name} exited with code {result.code}: {tail}")


class _Workdir:
    """A fresh empty directory to run in, with a sibling file name for a program's output."""

    def __enter__(self) -> _Workdir:
        self._tmp = tempfile.TemporaryDirectory(prefix="pleed-refine-", ignore_cleanup_errors=True)
        root = Path(self._tmp.name)
        self.cwd = root / "cwd"
        self.cwd.mkdir()
        self.answer = root / "answer.txt"
        return self

    def __exit__(self, *exc: object) -> None:
        self._tmp.cleanup()


# --- the providers -----------------------------------------------------------------------------


class ClaudeCodeProvider:
    label = "Claude Code"
    local = False

    def __init__(self, path: Path, model: str = CLAUDE_DEFAULT_MODEL) -> None:
        self.path = path
        self.model = model

    def complete(self, prompt: str, timeout_s: float) -> str:
        # No tools: the text comes from a call, and must not be able to make the agent act.
        # ``--tools ""`` turns off the built-in tools only; ``--strict-mcp-config`` with no
        # ``--mcp-config`` loads none of the user's MCP servers, and any MCP tool is denied by name.
        # ``--no-session-persistence``: the call's text is not saved into the user's Claude history.
        argv = [
            str(self.path), "-p", "--model", self.model, "--tools", "",
            "--strict-mcp-config", "--disallowedTools", "mcp__*", "--no-session-persistence",
        ]  # fmt: skip
        with _Workdir() as work:
            result = _run(argv, prompt, timeout_s, work.cwd, self.label)
        if result.code != 0:
            raise _failure_of(result, self.label, prompt)
        answer = result.out.strip()
        if not answer:
            raise ProviderError("bad_output", f"{self.label} answered with nothing")
        return answer


class CodexProvider:
    label = "Codex"
    local = False

    def __init__(self, path: Path, model: str = CODEX_DEFAULT_FAMILY, effort: str | None = None) -> None:
        self.path = path
        self.model = model  # a family, or any other value is passed through as a slug
        self.effort = effort

    def complete(self, prompt: str, timeout_s: float) -> str:
        slug = resolve_codex_model(self.model, codex_path=self.path)
        with _Workdir() as work:
            argv = [
                str(self.path), "exec", "--skip-git-repo-check", "--ephemeral",
                "--sandbox", "read-only", "--ignore-user-config", "--ignore-rules",
                "--color", "never", "-o", str(work.answer), "-m", slug,
            ]  # fmt: skip
            if self.effort:
                argv += ["-c", f'model_reasoning_effort="{self.effort}"']
            argv.append("-")
            result = _run(argv, prompt, timeout_s, work.cwd, self.label)
            if result.code != 0:
                raise _failure_of(result, self.label, prompt, echoes_prompt=True)
            try:
                answer = work.answer.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                answer = ""
        if not answer:
            raise ProviderError("bad_output", f"{self.label} finished but wrote no answer")
        return answer


class CommandProvider:
    """The user's own program: prompt on stdin, answer on stdout."""

    # Never "stays on this machine": the command may send the text anywhere. The UI says
    # "command <label>" and leaves it at that.
    local = False

    def __init__(self, argv: list[str]) -> None:
        self.argv = argv
        self.label = Path(argv[0]).name or argv[0]

    def complete(self, prompt: str, timeout_s: float) -> str:
        with _Workdir() as work:
            result = _run(self.argv, prompt, timeout_s, work.cwd, self.label)
        if result.code != 0:
            raise ProviderError(
                "failed", f"{self.label} exited with code {result.code}: {_tail(result.err or result.out)}"
            )
        answer = result.out.strip()
        if not answer:
            raise ProviderError("bad_output", f"{self.label} answered with nothing")
        return answer


class OpenAICompatibleProvider:
    def __init__(self, base_url: str, model: str, key: str | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self._key = key
        host = urlsplit(self.base_url).hostname or self.base_url
        self.label = host
        self.local = host in LOCAL_HOSTS

    def complete(self, prompt: str, timeout_s: float) -> str:
        import httpx

        body = {"model": self.model, "messages": [{"role": "user", "content": prompt}]}
        try:
            with httpx.Client(timeout=timeout_s, follow_redirects=False) as http:
                response = http.post(f"{self.base_url}/chat/completions", json=body, headers=self._headers())
        except httpx.TimeoutException:
            raise ProviderError("timeout", f"{self.label} did not answer within {timeout_s:g} s") from None
        except httpx.HTTPError as exc:
            raise ProviderError(
                "network", f"cannot reach {self.label}: {_tail(str(exc), self._key)}"
            ) from None
        if response.status_code != 200:
            raise self._error_of(response)
        try:
            content = response.json()["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError):
            content = None
        answer = content.strip() if isinstance(content, str) else ""
        if not answer:
            raise ProviderError("bad_output", f"{self.label} answered without text")
        return answer

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._key}"} if self._key else {}

    def _error_of(self, response: httpx.Response) -> ProviderError:
        status = response.status_code
        if status in (401, 403):  # the body may echo part of the key: say it plainly instead
            return ProviderError("auth", f"{self.label} refused the key (HTTP {status})")
        detail = _tail(response.text, self._key)
        lowered = detail.lower()
        if status == 402 or (status == 429 and any(hint in lowered for hint in _BILLING_HINTS)):
            return ProviderError("quota", f"{self.label}: no quota or credit left (HTTP {status}): {detail}")
        if status == 429 or status >= 500:
            return ProviderError("network", f"{self.label} is busy (HTTP {status}): {detail}")
        return ProviderError("failed", f"{self.label} answered HTTP {status}: {detail}")


def make_provider(refine: config.Refine) -> Provider:
    """The provider the settings name. ``not_found`` when what it needs is missing, so the stage
    can fall back at once with a reason."""
    match refine.provider:
        case "claude-code":
            path = find_cli("claude", refine.claude_path)
            if path is None:
                raise ProviderError(
                    "not_found", "Claude Code was not found: install it and run `claude` once"
                )
            return ClaudeCodeProvider(path, refine.model or CLAUDE_DEFAULT_MODEL)
        case "codex":
            path = find_cli("codex", refine.codex_path)
            if path is None:
                raise ProviderError("not_found", "Codex was not found: install it and run `codex login`")
            return CodexProvider(
                path, refine.model or CODEX_DEFAULT_FAMILY, refine.effort or CODEX_DEFAULT_EFFORT
            )
        case "command":
            if not refine.command:
                raise ProviderError("not_found", "no command is set (refine.command)")
            return CommandProvider(list(refine.command))
        case _:
            url = refine.endpoint()
            if not url:
                raise ProviderError("not_found", "no server address is set (refine.base_url or a preset)")
            if not refine.model:
                raise ProviderError("failed", "no model is chosen for the server")
            return OpenAICompatibleProvider(url, refine.model, api_key(host_of(url)))


def model_fits(provider: str, model: str) -> bool:
    """Whether ``model`` is a name ``provider`` can take: a Claude alias, a Codex family or a full
    ``gpt-*`` slug, anything a server lists that is not one of the CLIs' own names; a command has no
    model field. For dropping a model left over from the provider the user just switched away from."""
    claude = {m for m, _ in CLAUDE_MODELS}
    if provider == "claude-code":
        return model in claude
    if provider == "codex":
        return model in CODEX_FAMILIES or model.startswith("gpt-")
    if provider == "openai-compatible":
        return model not in claude | set(CODEX_FAMILIES)
    return False


# --- models ------------------------------------------------------------------------------------


def _read_cache(path: Path) -> tuple[float, list[str]] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return float(data["fetched_at"]), [str(s) for s in data["slugs"]]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _write_cache(path: Path, slugs: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".codex-models-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"fetched_at": time.time(), "slugs": slugs}, f)
        _fs.replace(tmp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


# When `codex debug models` last failed, by program path (this process only): every chunk and every
# page load would otherwise wait for it again.
_codex_failed_at: dict[str, float] = {}


def _codex_slugs(codex_path: Path | None) -> list[str] | None:
    """The visible model slugs ``codex debug models`` lists, cached a day; None when unknown. A failure
    is not retried for ``CODEX_MODELS_RETRY_S``."""
    cache = paths.data_dir() / CODEX_MODELS_CACHE
    cached = _read_cache(cache)
    if cached and time.time() - cached[0] < CODEX_MODELS_TTL_S:
        return cached[1]
    path = codex_path or find_cli("codex", None)
    slugs: list[str] | None = None
    failed_at = _codex_failed_at.get(str(path))
    recently_failed = failed_at is not None and time.monotonic() - failed_at < CODEX_MODELS_RETRY_S
    if path is not None and not recently_failed:
        # Any shape Codex may print one day is "unknown", never a crash of the page or the pass.
        with (
            contextlib.suppress(ProviderError, ValueError, KeyError, TypeError, AttributeError),
            _Workdir() as work,
        ):
            result = _run([str(path), "debug", "models"], "", CODEX_MODELS_TIMEOUT_S, work.cwd, "codex")
            if result.code == 0:
                models = json.loads(result.out)["models"]
                slugs = [str(m["slug"]) for m in models if m.get("visibility") == "list"]
        if slugs:
            _codex_failed_at.pop(str(path), None)
        else:
            _codex_failed_at[str(path)] = time.monotonic()
    if slugs:
        with contextlib.suppress(OSError):
            _write_cache(cache, slugs)
        return slugs
    return cached[1] if cached else None  # a stale list still beats a pinned slug that may be gone


def _version_of(slug: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", slug))


def resolve_codex_model(family: str, *, codex_path: Path | None = None) -> str:
    """The newest visible model of a family (``luna`` -> ``gpt-6-luna``), else the pinned slug.
    Anything that is not a family is already a slug and is passed through."""
    if family not in CODEX_FAMILIES:
        return family
    slugs = _codex_slugs(codex_path) or []
    of_family = [s for s in slugs if s.endswith(f"-{family}")]
    return max(of_family, key=_version_of) if of_family else CODEX_FAMILIES[family]


def list_models(refine: config.Refine) -> list[dict[str, str]]:
    """What the settings page offers as a model: ``{"id", "label", "detail"}`` each. Empty when
    the provider has no model field (a command) or the server cannot be asked."""
    if refine.provider == "claude-code":
        return [{"id": m, "label": label, "detail": ""} for m, label in CLAUDE_MODELS]
    if refine.provider == "codex":
        path = find_cli("codex", refine.codex_path)
        return [
            {"id": f, "label": f.capitalize(), "detail": resolve_codex_model(f, codex_path=path)}
            for f in CODEX_FAMILIES
        ]
    if refine.provider == "command" or not (url := refine.endpoint()):
        return []
    try:
        return server_models(url.rstrip("/"))
    except ProviderError:
        return []


def server_models(base_url: str) -> list[dict[str, str]]:
    """What an OpenAI-compatible server lists at ``GET /models``, with the key stored for that host (if
    any). Raises :class:`ProviderError` that says why not (``auth``, ``network``, ``failed``,
    ``bad_output``), for the settings page to word."""
    import httpx

    key = api_key(host_of(base_url))
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        response = httpx.get(f"{base_url}/models", headers=headers, timeout=LIST_TIMEOUT_S)
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status in (401, 403):
            raise ProviderError(
                "auth", f"{urlsplit(base_url).hostname} refused the key (HTTP {status})"
            ) from None
        raise ProviderError("failed", f"{urlsplit(base_url).hostname} answered HTTP {status}") from None
    except httpx.TimeoutException:
        raise ProviderError("timeout", f"{urlsplit(base_url).hostname} did not answer") from None
    except httpx.HTTPError as exc:
        raise ProviderError(
            "network", f"cannot reach {urlsplit(base_url).hostname}: {_tail(str(exc), key)}"
        ) from None
    try:
        ids = [str(m["id"]) for m in response.json()["data"]]
    except (ValueError, KeyError, TypeError):
        raise ProviderError("bad_output", "the model list is not in the expected format") from None
    return [{"id": i, "label": i, "detail": ""} for i in sorted(ids)]
