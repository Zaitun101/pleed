"""Post-transcript hooks: a webhook and a run-command, called once the outputs are written.

Both are optional and independent. A failing hook never fails the session: ``run_all`` returns one
``HookResult`` per configured hook and never raises; the pipeline records the failures in the
session's ``hook_errors`` (see ``errors_of``) and keeps a ``hooks.failed`` marker so a retry runs only
the hooks again, not the speech-to-text.

Webhook: ``POST`` of a JSON body (``transcript.ready``) with the configured headers. A header value
written ``keychain:<name>`` is read from the OS keychain at send time; the resolved value is never
logged, stored or put in an error, and neither is the URL (it may carry a secret). Three attempts, 2 s
and 8 s apart, for network errors and the statuses in ``RETRYABLE_STATUS`` (408, 429, 500, 502, 503,
504); any other answer ends it at once.

Run-command: an argument list, never a shell string. Environment ``PLEED_TRANSCRIPT`` (the first
Markdown or JSON output, or empty), ``PLEED_SESSION``, ``PLEED_OUTPUTS`` (JSON list of every
written file); working directory is the folder of the first output. A command that outlives
``run_timeout_s`` is killed with its whole process group.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import time
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from pleed import _fs, secrets
from pleed._proc import child_options, kill_tree, reap, track
from pleed.config import Settings
from pleed.model import Transcript

if TYPE_CHECKING:
    import httpx

__all__ = [
    "COMMAND_PID_FILE",
    "HOOKS_FAILED",
    "HookResult",
    "errors_of",
    "failed_hooks",
    "kill_tree",
    "reap",
    "run_all",
]

log = logging.getLogger("pleed.hooks")

# Marker in the session directory: the last run's hooks failed. It holds the JSON list of the hooks
# that failed, so a retry that reuses the transcript runs only those (empty: an older run, all).
HOOKS_FAILED = "hooks.failed"
# Pid (= process group) of the running run-command, in the session directory: whoever kills the
# pipeline also kills the command, which leads a group of its own (see ``_proc.kill_group_of_file``).
COMMAND_PID_FILE = "hook-command.pid"
WEBHOOK_TIMEOUT_S = 15.0
WEBHOOK_ATTEMPTS = 3
WEBHOOK_BACKOFF_S = (2.0, 8.0)  # waits before the 2nd and the 3rd attempt
RETRYABLE_STATUS = frozenset({408, 429, 500, 502, 503, 504})
ERROR_CHARS = 400
KEYCHAIN_PREFIX = "keychain:"
# A plain header value shorter than this ("1", "json") is not treated as a secret: hiding it would
# garble every message that happens to contain it ("exit code 1"). Keychain values always are.
MIN_HIDDEN_PLAIN_CHARS = 8
_TRANSCRIPT_EXTENSIONS = (".md", ".json")
_HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_HEADER_VALUE = re.compile(r"[\x20-\x7e]*")  # visible ASCII: what an HTTP header may safely carry

Sleep = Callable[[float], None]


@dataclass(frozen=True)
class HookResult:
    hook: str  # "webhook" | "run_command"
    ok: bool
    error: str | None = None
    detail: str | None = None  # what happened on success (or context on failure), safe to print


def errors_of(results: Sequence[HookResult], *, now_ms: int | None = None) -> list[dict[str, Any]]:
    """The failures as session ``hook_errors`` entries ``{hook, error, at}``."""
    at = int(time.time() * 1000) if now_ms is None else now_ms
    return [{"hook": r.hook, "error": r.error or "failed", "at": at} for r in results if not r.ok]


def failed_hooks(marker: Path) -> set[str] | None:
    """The hooks a ``HOOKS_FAILED`` marker names; None when there is no marker or it names none
    (written by an older version: every hook counts as failed)."""
    try:
        names = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names):
        return None
    return set(names)


def run_all(
    transcript: Transcript,
    written_paths: Sequence[Path],
    settings: Settings,
    *,
    sleep: Sleep = time.sleep,
    transport: httpx.BaseTransport | None = None,
    pid_file: Path | None = None,
    only: Collection[str] | None = None,
) -> list[HookResult]:
    """Run the configured hooks (webhook first); never raises.

    ``pid_file`` is where the run-command's pid is kept while it runs (see ``COMMAND_PID_FILE``).
    ``only``: run just these hooks (a retry of the ones that failed; None runs every hook).
    ``sleep`` and ``transport`` are for tests.
    """
    written = [Path(p) for p in written_paths]
    results: list[HookResult] = []
    cfg = settings.hooks
    hidden = _sensitive(settings)
    if cfg.webhook_url and (only is None or "webhook" in only):
        results.append(
            _guarded("webhook", hidden, lambda: _webhook(transcript, written, settings, sleep, transport))
        )
    if cfg.run_command and (only is None or "run_command" in only):
        results.append(
            _guarded("run_command", hidden, lambda: _run_command(transcript, written, settings, pid_file))
        )
    return results


def _sensitive(settings: Settings) -> list[str]:
    """Everything an error or a log line must never contain: the URL and every header value,
    plain or read from the keychain (raw, as stored)."""
    cfg = settings.hooks
    if not cfg.webhook_url:
        return []  # only the webhook handles secrets: no keychain access without it
    found = [str(cfg.webhook_url)]
    for value in cfg.webhook_headers.values():
        if value.startswith(KEYCHAIN_PREFIX):
            try:
                found.append(secrets.get(value[len(KEYCHAIN_PREFIX) :].strip()) or "")
            except Exception:  # an unreadable keychain is reported by the webhook itself
                log.debug("keychain read failed while collecting values to hide")
        elif len(value.strip()) >= MIN_HIDDEN_PLAIN_CHARS:
            found.append(value)
    return [v for v in found if v.strip()]


def _guarded(hook: str, hidden: Sequence[str], call: Callable[[], HookResult]) -> HookResult:
    try:
        result = call()
    except Exception as exc:  # a hook is an add-on: whatever goes wrong is a record, not a crash
        result = HookResult(hook, False, f"{type(exc).__name__}: {exc}")
    # Every message, whichever way it was made, is scrubbed before it is stored or logged. No
    # traceback is logged: exception text can carry the very values that must stay hidden.
    result = HookResult(
        hook,
        result.ok,
        None if result.error is None else _scrub(result.error, *hidden),
        None if result.detail is None else _scrub(result.detail, *hidden),
    )
    if result.ok:
        log.info("hook %s: ok", hook)
    else:
        log.warning("hook %s failed: %s", hook, result.error)
    return result


# ---- webhook ---------------------------------------------------------------------------


def _iso(epoch_ms: int) -> str:
    return datetime.fromtimestamp(epoch_ms / 1000, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _duration_s(transcript: Transcript) -> float:
    if transcript.ended_at is not None:
        ms = transcript.ended_at - transcript.started_at
    else:
        ms = max((s.end_ms for s in transcript.segments), default=0)
    return round(max(ms, 0) / 1000, 1)


def _payload(transcript: Transcript, written: Sequence[Path], settings: Settings) -> dict[str, Any]:
    from pleed.config import OutputSettings  # noqa: PLC0415 - keep the module import light
    from pleed.outputs.json_out import JsonWriter  # noqa: PLC0415

    shown = JsonWriter().render(transcript, OutputSettings(type="json", dir="~"), settings.aliases)
    return {
        "event": "transcript.ready",
        "session": transcript.session_id,
        "title": transcript.title,
        "platform": transcript.platform,
        "started_at": _iso(transcript.started_at),
        "duration_s": _duration_s(transcript),
        "outputs": [str(p) for p in written],
        # Whether the text is the refine pass's (fully or in part): a hook that keeps a copy knows
        # which version it got, and a «Вернуть без ИИ» sends it again with false.
        "refined": transcript.refine is not None and transcript.refine.status in ("refined", "partial"),
        "transcript": json.loads(shown),
    }


class _HookConfigError(Exception):
    """A hook setting that cannot be used; the message is safe to show."""


def _resolve_headers(headers: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    """The headers to send and the values to hide (keychain values, and plain ones of 8+ characters).

    A keychain value is trimmed (a trailing newline is the usual paste artifact). Every value must
    be visible ASCII: anything else would make the HTTP library fail with a message that quotes the
    value, so it is refused here with an error that names only the header and ``keychain:<name>``.
    """
    resolved: dict[str, str] = {}
    raw_secrets: list[str] = []
    for name, value in headers.items():
        if not _HEADER_NAME.fullmatch(name):
            raise _HookConfigError(f"header name {name!r} is not valid")
        source = f"header {name}"
        if value.startswith(KEYCHAIN_PREFIX):
            key = value[len(KEYCHAIN_PREFIX) :].strip()
            secret = secrets.get(key) if key else None
            if secret is None:
                raise _HookConfigError(f"keychain entry {key!r} (header {name}) not found")
            raw_secrets.append(secret)
            text = secret.strip()
            source = f"{KEYCHAIN_PREFIX}{key} (header {name})"
        else:
            text = value
            if len(text.strip()) >= MIN_HIDDEN_PLAIN_CHARS:
                raw_secrets.append(value)
        if not _HEADER_VALUE.fullmatch(text):
            raise _HookConfigError(f"{source}: the value has characters not allowed in an HTTP header")
        resolved[name] = text
    return resolved, raw_secrets


def _forms(secret: str) -> set[str]:
    """The ways a value can show up in an error text: as is, repr-escaped, bytes-escaped, JSON-escaped."""
    return {
        secret,
        repr(secret)[1:-1],
        repr(secret.encode("utf-8"))[2:-1],
        json.dumps(secret)[1:-1],
        json.dumps(secret, ensure_ascii=False)[1:-1],
    }


def _scrub(text: str, *secrets_: str) -> str:
    forms: set[str] = set()
    for secret in secrets_:
        if secret.strip():
            forms |= _forms(secret) | _forms(secret.strip())
    for form in sorted(forms, key=len, reverse=True):  # longest first: no partial leftovers
        if form:
            text = text.replace(form, "<hidden>")
    return text[:ERROR_CHARS]


def _webhook(
    transcript: Transcript,
    written: Sequence[Path],
    settings: Settings,
    sleep: Sleep,
    transport: httpx.BaseTransport | None,
) -> HookResult:
    import httpx  # noqa: PLC0415 - only when a webhook is configured

    cfg = settings.hooks
    url = str(cfg.webhook_url)
    if urlsplit(url).scheme not in ("http", "https") or not urlsplit(url).netloc:
        return HookResult("webhook", False, "webhook_url must be an http(s) address")
    try:
        headers, raw_secrets = _resolve_headers(cfg.webhook_headers)
    except _HookConfigError as exc:
        return HookResult("webhook", False, str(exc))
    # httpx logs every request line, URL included, at INFO; the URL may carry a secret.
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    body = json.dumps(_payload(transcript, written, settings), ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json", **headers}
    hidden = [url, *raw_secrets]
    error = "no attempt made"
    with httpx.Client(timeout=WEBHOOK_TIMEOUT_S, transport=transport, follow_redirects=False) as http:
        for attempt in range(1, WEBHOOK_ATTEMPTS + 1):
            if attempt > 1:
                sleep(WEBHOOK_BACKOFF_S[attempt - 2])
            try:
                response = http.post(url, content=body, headers=headers)
            except httpx.HTTPError as exc:
                error = _scrub(f"{type(exc).__name__}: {exc}", *hidden)
                continue
            if response.is_success:
                return HookResult("webhook", True, detail=f"HTTP {response.status_code}, attempt {attempt}")
            error = f"HTTP {response.status_code}"
            if response.status_code not in RETRYABLE_STATUS:
                break
    return HookResult("webhook", False, error)


# ---- run-command -----------------------------------------------------------------------


def _first_transcript(written: Sequence[Path]) -> str:
    for path in written:
        if path.suffix.lower() in _TRANSCRIPT_EXTENSIONS:
            return str(path)
    return ""


def _write_pid_file(pid_file: Path, pid: int) -> None:
    """Atomically (temp file + rename): a reader never sees an empty or half-written pid."""
    tmp = pid_file.with_name(f".{pid_file.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(str(pid), encoding="utf-8")
        _fs.replace(tmp, pid_file)
    except OSError:
        log.warning("could not write %s", pid_file)
    finally:
        tmp.unlink(missing_ok=True)


def _run_command(
    transcript: Transcript, written: Sequence[Path], settings: Settings, pid_file: Path | None = None
) -> HookResult:
    cfg = settings.hooks
    argv = list(cfg.run_command or [])
    env = {
        **os.environ,
        "PLEED_TRANSCRIPT": _first_transcript(written),
        "PLEED_SESSION": transcript.session_id,
        "PLEED_OUTPUTS": json.dumps([str(p) for p in written], ensure_ascii=False),
    }
    cwd = str(written[0].parent) if written and written[0].parent.is_dir() else None
    try:
        proc = subprocess.Popen(  # noqa: S603 - an argument list, shell never involved
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            shell=False,
            **child_options(),
        )
    except OSError as exc:
        return HookResult("run_command", False, f"cannot start {argv[0]!r}: {exc.strerror or exc}")
    track(proc)
    if pid_file is not None:  # right after the start: the shortest window a kill can fall into
        _write_pid_file(pid_file, proc.pid)
    try:
        _, stderr = proc.communicate(timeout=cfg.run_timeout_s)
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        reap(proc)
        return HookResult("run_command", False, f"timed out after {cfg.run_timeout_s} s and was killed")
    except BaseException:
        kill_tree(proc)
        raise
    finally:
        if pid_file is not None:
            pid_file.unlink(missing_ok=True)
    if proc.returncode == 0:
        return HookResult("run_command", True, detail="exit code 0")
    tail = " ".join((stderr or "").split())[-ERROR_CHARS:]
    return HookResult("run_command", False, f"exit code {proc.returncode}" + (f": {tail}" if tail else ""))
