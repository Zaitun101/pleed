"""Restart-safe processing queue.

States move ``ended -> queued -> processing -> done | failed``. Every move is a
compare-and-set on the store, so a rejoin that reopens a session between two steps wins: the
job is skipped this tick. The queue keeps no state of its own: what is ``queued`` or
``processing`` is read from the store, and ``processing`` sessions left by a crashed daemon go
back to ``queued`` when the queue is created and when it starts.

``tick(now_ms)`` is synchronous: it queues the finished sessions and runs what is queued
inline, one after another. ``start()`` runs ``tick`` every few seconds on a background thread
and hands jobs to up to ``concurrency`` worker threads.

Excluded: a run that reports ``excluded`` (the call is on the exclude list) ends ``done`` with the
meta ``excluded: true``; the store drops its late data, so it is never queued again.

Late data: a session that got new data while it was processing or after it was done is
``stale`` (see the store). Once its job is over it goes back to ``ended`` and is queued again after
the quiet time; when its audio is already gone (retention) that is impossible, so it stays ``done``,
is marked ``incomplete`` and its outputs are rewritten to say so (``on_unprocessable``).

``stop()`` is bounded: running jobs get ``STOP_GRACE_S`` to finish, then their pipeline processes
are killed (with the hook run-command or the AI program they wait on, see ``_GROUP_PID_FILES``) and
their sessions are left ``processing``, which the next queue (or the next
``start()``) puts back to ``queued``. A job never outlives the daemon as an orphan.

Refine lane: with refine on, the pipeline stops after ``transcript.json`` (``refine_pending``). The
session stays ``processing`` with ``phase = "refine"``, and one refine worker of its own (not counted
in ``concurrency``, so the next call's transcription never waits for an LLM) runs ``pleed.refine.run``,
which writes the outputs and runs the hooks once; then the session is ``done``. A pass that fails or
overruns its cap is redone in ``plain`` mode (the recognised text, «without AI: <reason>»): refine never
makes a session ``failed``; only a ``plain`` run that fails too does (it cannot write the outputs, as a
failed output run today). The phase is in the store, so a restart resumes the refine without
transcribing again; the mode the owner asked for (``refine_again``) is in the ``refine.pending`` marker.
"""

from __future__ import annotations

import contextlib
import json
import logging
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, get_args

from pleed._proc import child_options, kill_group_of_file, kill_tree, python_child_env, reap, track
from pleed.hooks import COMMAND_PID_FILE, HOOKS_FAILED, WEBHOOK_ATTEMPTS, WEBHOOK_BACKOFF_S, WEBHOOK_TIMEOUT_S
from pleed.refine.reasons import lost_pass_reason
from pleed.store import (
    REFINE_PARTIAL,
    REFINE_PENDING,
    REFINE_PROVIDER_PID,
    REUSE_MARKERS,
    SessionInfo,
    SessionStore,
    UnknownSession,
)

if TYPE_CHECKING:
    from pleed.config import Hooks, Refine

log = logging.getLogger(__name__)

TICK_INTERVAL_S = 5.0
STOP_GRACE_S = 3.0  # how long stop() lets running jobs finish before killing their pipelines
KILL_WAIT_S = 5.0  # how long stop() waits for the killed jobs to return
DEFAULT_TIMEOUT_S = 4 * 3600
ERROR_BYTES = 2048
LOG_FILENAME = "pipeline.log"  # the stderr of a failed pipeline run, in the session directory
REFINE_LOG = "refine.log"  # the stderr of a refine pass that failed or fell back (kept after the fallback)
LOG_BYTES = 256 * 1024
# The refine process gets the pass's own cap plus this for the outputs, plus what the configured hooks
# may take (``hook_budget_s``); past that it is hung and is killed (then the fallback runs).
REFINE_GRACE_S = 300
_ALL = sys.maxsize
_PIPELINE_ARGV = (sys.executable, "-m", "pleed.pipeline.run")
# Same value as ``pleed.refine.providers.PID_FILE_ENV`` (not imported: the queue stays light).
_PROVIDER_PID_ENV = "PLEED_PROVIDER_PID_FILE"
# Children that lead a process group of their own, out of reach of the kill of the job's process:
# the hooks' run-command and the refine pass's AI program. Whoever kills a job kills these too.
_GROUP_PID_FILES = (COMMAND_PID_FILE, REFINE_PROVIDER_PID)
_REFINE_ARGV = (sys.executable, "-m", "pleed.refine.run")

# What the owner can ask for (``plain`` is the lane's own fallback, always with a reason).
RefineMode = Literal["refine", "revert"]
REFINE_MODES: tuple[str, ...] = get_args(RefineMode)
# What the refine lane runs: ``write`` has the pipeline write the outputs (and run the hooks) from the
# stored transcript as it is, without the model.
LaneMode = Literal["refine", "plain", "revert", "write"]
_OUTPUTS_FAILED = REUSE_MARKERS[0]  # the pipeline's ``outputs.failed``: reuse transcript.json
_REFINE_INTS = ("edits", "chunks", "chunks_done")


def _drop_rerun_files(session_dir: Path) -> None:
    """The next run transcribes from scratch: no reuse marker, and nothing of the old transcript's
    refine pass (its pending marker, its answered chunks)."""
    for name in (*REUSE_MARKERS, REFINE_PENDING, REFINE_PARTIAL):
        # The store drops the reuse markers itself when late data wakes a queued session.
        (Path(session_dir) / name).unlink(missing_ok=True)


class NotRetryable(ValueError):
    """The session is not in a state that can be queued again."""


@dataclass(frozen=True)
class RunResult:
    ok: bool
    outputs: list[str] = field(default_factory=list)
    error: str | None = None
    hook_errors: list[dict] = field(default_factory=list)  # failed hooks of this run: {hook, error, at}
    excluded: bool = False  # the call is on the exclude list: audio deleted, nothing written
    refine_pending: bool = False  # refine is on: transcript.json is written, the refine lane goes on
    refine: dict | None = None  # the refine pass: {status, edits, reason, chunks, chunks_done}


Runner = Callable[[Path], RunResult]
# ``(session_dir, mode, reason=None, *, timeout)``, see ``refine_runner``.
RefineRunner = Callable[..., RunResult]


def mark_outputs_incomplete(session_dir: Path) -> None:
    """Rewrite a done session's outputs from its stored transcript, flagged incomplete."""
    from pleed import config
    from pleed.pipeline import run  # heavy imports: only when needed

    run.mark_incomplete(session_dir, config.load())


def _tail(text: str, limit: int = ERROR_BYTES) -> str:
    """The last ``limit`` bytes of ``text`` (cut on a character boundary)."""
    data = text.encode("utf-8", errors="replace")
    if len(data) <= limit:
        return text
    return data[-limit:].decode("utf-8", errors="ignore")


def _command(session_dir: Path, argv: Sequence[str] | None, extra: Sequence[str] = ()) -> list[str]:
    return [*(argv if argv is not None else _PIPELINE_ARGV), str(session_dir), *extra]


# Pipeline processes alive right now, by pid: what ``JobQueue.stop`` kills when jobs overrun the grace.
_children_lock = threading.Lock()
_children: dict[int, tuple[subprocess.Popen, Path]] = {}


def kill_running_pipelines() -> int:
    """Kill the process group of every pipeline started by ``subprocess_runner`` and still running."""
    with _children_lock:
        running = list(_children.values())
    for proc, session_dir in running:
        _stop_pipeline(proc, session_dir)
    return len(running)


def _stop_pipeline(proc: subprocess.Popen, session_dir: Path) -> None:
    """Kill a pipeline process, its group, and the hook run-command or AI program it may be waiting
    on (each leads a group of its own, so the pipeline's kill does not reach it)."""
    kill_tree(proc)
    for name in _GROUP_PID_FILES:
        kill_group_of_file(Path(session_dir) / name)


def subprocess_runner(
    session_dir: Path,
    *,
    timeout: float = DEFAULT_TIMEOUT_S,
    argv: Sequence[str] | None = None,
    extra: Sequence[str] = (),
    log_name: str = LOG_FILENAME,
    env: dict[str, str] | None = None,
) -> RunResult:
    """Run the pipeline for one session in a child process.

    Success is exit code 0 plus a JSON object on the last stdout line whose ``error`` is null
    and whose ``outputs`` is a list of strings. Anything else is a failure: the error is the
    ``error`` the pipeline printed (a readable reason), else the end of stderr pointing to the log,
    else a generic message. A failed run's stderr (its last 256 KB) is kept in
    ``<session_dir>/pipeline.log``; a successful run removes an old one. A job
    that outlives ``timeout`` seconds is killed with its whole process group and fails with the
    error ``"timeout"``. ``argv`` replaces the command (the session directory is appended, then
    ``extra``); ``log_name`` replaces ``pipeline.log``; ``env`` is added to the child's environment.
    The result line's ``refine`` is ``"pending"`` (``refine_pending``) or the refine pass's summary.
    """
    for name in _GROUP_PID_FILES:  # a crashed run's: never trust them
        (Path(session_dir) / name).unlink(missing_ok=True)
    try:
        proc = subprocess.Popen(
            _command(session_dir, argv, extra),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env={**python_child_env(), **(env or {})},
            **child_options(),
        )
    except OSError as exc:
        return RunResult(ok=False, error=_tail(f"cannot start the pipeline: {exc}"))
    track(proc)
    with _children_lock:
        _children[proc.pid] = (proc, Path(session_dir))
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _stop_pipeline(proc, session_dir)
        reap(proc)
        return RunResult(ok=False, error="timeout")
    except BaseException:  # KeyboardInterrupt and friends: the child must not outlive its caller
        _stop_pipeline(proc, session_dir)
        reap(proc)
        raise
    finally:
        with _children_lock:
            _children.pop(proc.pid, None)
    stderr = stderr.strip()
    reported = _last_json_object(stdout)
    printed_error = reported.get("error") if reported else None
    if proc.returncode == 0 and reported is not None and printed_error is None:
        outputs = reported.get("outputs", [])
        if isinstance(outputs, list) and all(isinstance(o, str) for o in outputs):
            refine = _refine_summary(reported)
            # A pass that fell back (or stopped part-way) still succeeds; the provider's own words for
            # why exist only on its stderr, so they stay in the refine log the reason points to.
            fell_back = refine is not None and refine["status"] in ("fallback", "partial")
            explains = log_name == REFINE_LOG and fell_back
            _write_log(session_dir, stderr if explains else "", log_name)
            return RunResult(
                ok=True,
                outputs=outputs,
                hook_errors=_hook_errors(reported),
                excluded=reported.get("excluded") is True,
                refine_pending=reported.get("refine") == "pending",
                refine=refine,
            )
        _write_log(session_dir, stderr, log_name)
        return RunResult(ok=False, error="pipeline returned invalid outputs")
    logged = _write_log(session_dir, stderr, log_name)
    if printed_error is not None:
        return RunResult(ok=False, error=_tail(str(printed_error)))
    if stderr:
        pointer = f" (full log: {log_name})" if logged else ""
        return RunResult(ok=False, error=_tail(stderr, ERROR_BYTES - len(pointer.encode())) + pointer)
    if proc.returncode != 0:
        return RunResult(ok=False, error=f"pipeline exited with code {proc.returncode}")
    return RunResult(ok=False, error="pipeline printed no result")


def _hook_errors(reported: dict) -> list[dict]:
    """The ``hook_errors`` the pipeline reported; entries that are not well formed are dropped."""
    found = reported.get("hook_errors")
    if not isinstance(found, list):
        return []
    return [
        {"hook": e["hook"], "error": e["error"], "at": e["at"]}
        for e in found
        if isinstance(e, dict)
        and isinstance(e.get("hook"), str)
        and isinstance(e.get("error"), str)
        and type(e.get("at")) is int
    ]


def _refine_summary(reported: dict) -> dict | None:
    """The refine pass's summary the run reported, its known keys only (None: no pass, or pending)."""
    found = reported.get("refine")
    if not isinstance(found, dict) or not isinstance(found.get("status"), str):
        return None
    summary: dict[str, Any] = {"status": found["status"]}
    for key in _REFINE_INTS:
        value = found.get(key)
        summary[key] = value if type(value) is int else 0
    reason = found.get("reason")
    summary["reason"] = reason if isinstance(reason, str) else None
    return summary


def refine_runner(
    session_dir: Path,
    mode: str,
    reason: str | None = None,
    *,
    timeout: float,
    argv: Sequence[str] | None = None,
) -> RunResult:
    """Run ``python -m pleed.refine.run`` for one session: the same contract as ``subprocess_runner``.

    A failed ``refine`` pass keeps its stderr in ``refine.log`` (the ``plain`` run after it must not
    erase why the call has no AI); ``plain`` and ``revert`` only write outputs, as the pipeline does,
    and use ``pipeline.log``. ``argv`` replaces the command; it exists for tests.
    """
    extra = [f"--mode={mode}", *([f"--reason={reason}"] if reason else [])]
    return subprocess_runner(
        session_dir,
        timeout=timeout,
        argv=argv if argv is not None else _REFINE_ARGV,
        extra=extra,
        log_name=REFINE_LOG if mode == "refine" else LOG_FILENAME,
        env={_PROVIDER_PID_ENV: str(Path(session_dir) / REFINE_PROVIDER_PID)},
    )


def _write_log(session_dir: Path, stderr: str, log_name: str = LOG_FILENAME) -> bool:
    """Keep the end of a failed run's stderr next to the session (empty: remove an old log).
    Returns whether the log was written."""
    path = Path(session_dir) / log_name
    try:
        if not stderr:
            path.unlink(missing_ok=True)
            return False
        path.write_text(_tail(stderr, LOG_BYTES), encoding="utf-8")
        return True
    except OSError:
        log.warning("could not write %s", path)
        return False


def _last_json_object(stdout: str) -> dict | None:
    lines = [line for line in stdout.splitlines() if line.strip()]
    if not lines:
        return None
    try:
        value = json.loads(lines[-1])
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def has_audio(session_dir: Path) -> bool:
    """Whether the session's recorded audio is still on disk (retention removes it)."""
    streams = session_dir / "streams"
    return streams.is_dir() and any(streams.glob("*.webm"))


def _now_ms() -> int:
    return int(time.time() * 1000)


def _saved_refine_settings() -> Refine:
    from pleed import config

    return config.load().refine


def hook_budget_s(hooks_cfg: Hooks) -> float:
    """The longest the configured hooks may take after the outputs: the run-command's own timeout and
    every webhook attempt with the waits between them."""
    budget = 0.0
    if hooks_cfg.run_command:
        budget += hooks_cfg.run_timeout_s
    if hooks_cfg.webhook_url:
        budget += WEBHOOK_ATTEMPTS * WEBHOOK_TIMEOUT_S + sum(WEBHOOK_BACKOFF_S)
    return budget


def _saved_hook_budget_s() -> float:
    from pleed import config

    return hook_budget_s(config.load().hooks)


def _stored_transcript(session_dir: Path) -> dict[str, Any]:
    """``transcript.json`` as plain data ({} when it cannot be read): the queue needs a field or two."""
    try:
        data = json.loads((Path(session_dir) / "transcript.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def pending_mode(session_dir: Path, enabled: bool) -> tuple[LaneMode, str | None]:
    """``(mode, reason)`` of the run a ``phase == "refine"`` session waits for.

    The marker names the mode the owner asked for (``refine``, ``revert``); an empty one is the
    automatic pass, which is ``write`` when refine was turned off since the call was transcribed: the
    outputs are then written as the pipeline writes them with refine off (no «without AI» line).
    Without the marker, ``pleed.refine.run`` had finished its pass and written the outputs when the
    daemon stopped (it removes the marker then, before the hooks): ``write`` redoes only the outputs
    and the hooks from that transcript, without asking the model again and without turning an undo
    back into a refine.
    """
    try:
        asked: str | None = (Path(session_dir) / REFINE_PENDING).read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        asked = None
    except (OSError, UnicodeDecodeError):
        asked = ""
    if asked == "refine" or asked == "revert":
        return asked, None
    if asked is None:
        done = _stored_transcript(session_dir).get("refine")
        if isinstance(done, dict) and done.get("status"):
            return "write", None
    return ("refine", None) if enabled else ("write", None)


def _call(runner: Callable[..., RunResult], session_dir: Path, *args: Any, **kwargs: Any) -> RunResult:
    try:
        return runner(session_dir, *args, **kwargs)
    except Exception as exc:
        log.exception("job of %s crashed", Path(session_dir).name)
        return RunResult(ok=False, error=f"{type(exc).__name__}: {exc}")


def _configured_hooks() -> list[str]:
    from pleed import config

    hooks_cfg = config.load().hooks
    return [
        name
        for name, on in (("webhook", hooks_cfg.webhook_url), ("run_command", hooks_cfg.run_command))
        if on
    ]


def _transcript_stamp(session_dir: Path) -> tuple[int, int, int] | None:
    """Changes whenever ``pleed.refine.run`` writes ``transcript.json`` (an atomic replace)."""
    try:
        st = (Path(session_dir) / "transcript.json").stat()
    except OSError:
        return None
    return st.st_ino, st.st_mtime_ns, st.st_size


def _manifest_outputs(session_dir: Path) -> list[str]:
    """The files the last output run wrote, in the configured order (``outputs.json``)."""
    try:
        data = json.loads((Path(session_dir) / "outputs.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        return []

    def order(key: str) -> tuple[int, str]:
        head = key.partition(":")[0]
        return (int(head) if head.isdigit() else sys.maxsize, key)

    entries = (data[k] for k in sorted(data, key=order))
    return [e["path"] for e in entries if isinstance(e, dict) and isinstance(e.get("path"), str)]


def _after_the_pass(session_dir: Path, failed: RunResult, hook_names: Callable[[], list[str]]) -> RunResult:
    """A run that failed after writing its transcript: what it refined stays.

    Still ``refine.pending`` (``pleed.refine.run`` removes it right after the outputs): the outputs were
    not written, so it is an output failure as in the pipeline; ``outputs.failed`` makes the retry write
    them from the refined ``transcript.json``. Marker gone: the outputs are written and the run died in
    the hooks (killed at its cap); the session is ``done`` with those hooks failed, which a retry redoes.
    """
    session_dir = Path(session_dir)
    if (session_dir / REFINE_PENDING).exists():
        (session_dir / _OUTPUTS_FAILED).touch()  # killed while writing them: no marker was left
        return failed
    try:
        names = hook_names()
    except Exception:
        log.exception("cannot read the hooks settings")
        names = []
    if names:
        with contextlib.suppress(OSError):
            (session_dir / HOOKS_FAILED).write_text(json.dumps(names), encoding="utf-8")
    error = "timeout" if failed.error == "timeout" else "interrupted"
    at = _now_ms()
    return RunResult(
        ok=True,
        outputs=_manifest_outputs(session_dir),
        hook_errors=[{"hook": name, "error": error, "at": at} for name in names],
        refine=_refine_summary(_stored_transcript(session_dir)),
    )


def _attempt(
    runner: RefineRunner,
    session_dir: Path,
    mode: str,
    reason: str | None,
    timeout: float,
    hook_names: Callable[[], list[str]],
    abandoned: Callable[[], bool],
) -> tuple[RunResult, bool]:
    """One ``pleed.refine.run``: ``(result, whether it got past writing the transcript)``. A run killed
    by shutdown comes back as it is: the session stays in the refine lane and resumes at the next start
    (``pending_mode`` then finishes a pass that got that far without the model)."""
    before = _transcript_stamp(session_dir)
    result = _call(runner, session_dir, mode, reason, timeout=timeout)
    if result.ok:
        return result, True
    if abandoned():
        return result, True
    stored = _stored_transcript(session_dir).get("refine")
    if _transcript_stamp(session_dir) != before and isinstance(stored, dict) and stored.get("status"):
        return _after_the_pass(session_dir, result, hook_names), True
    return result, False


def finish_refine(
    session_dir: Path,
    mode: LaneMode,
    reason: str | None,
    *,
    runner: RefineRunner = refine_runner,
    pipeline: Runner = subprocess_runner,
    timeout: float,
    abandoned: Callable[[], bool] = lambda: False,
    hook_names: Callable[[], list[str]] = _configured_hooks,
) -> RunResult:
    """Finish a session in the refine lane (``mode`` from ``pending_mode``).

    ``write``: the pipeline writes the outputs and runs the hooks from the stored transcript as it is
    (``outputs.failed`` makes it reuse the transcript): refine was turned off while the session waited
    (no «without AI» line), or the pass was already done when the daemon stopped.
    ``refine``: the pass; when it fails or overruns before writing its transcript, the recognised text
    is written instead (``plain`` with a plain-word reason in the call's language: the process's own
    error goes only to its log). A run that failed after its transcript keeps what it refined (see
    ``_after_the_pass``). A failed result means the outputs could not be written. ``abandoned`` is
    checked before the fallback: a pass killed by shutdown resumes later instead."""
    session_dir = Path(session_dir)
    if mode == "write":
        (session_dir / _OUTPUTS_FAILED).touch()
        result = _call(pipeline, session_dir)
        if not (result.ok and result.refine_pending):
            return result
        mode, reason = "refine", None  # refine was turned on again meanwhile
    result, past_the_pass = _attempt(runner, session_dir, mode, reason, timeout, hook_names, abandoned)
    if result.ok or past_the_pass or mode != "refine":
        return result
    log.warning(
        "refine pass of %s failed (%s); writing the recognised text instead", session_dir.name, result.error
    )
    language = _stored_transcript(session_dir).get("language")
    fallback = lost_pass_reason(
        language if isinstance(language, str) else None, timed_out=result.error == "timeout"
    )
    return _attempt(runner, session_dir, "plain", fallback, timeout, hook_names, abandoned)[0]


def retry_problem(info: SessionInfo, session_dir: Path) -> str | None:
    """Why ``JobQueue.retry`` would refuse this session (None: it can be processed again). The
    settings page offers «Process again» only when this is None."""
    if info.state not in ("failed", "done"):
        return f"it is {info.state}: only failed or done sessions can be retried"
    if info.excluded:
        return "it was excluded: nothing of it is kept"
    # A done session whose last run only failed at the hooks needs no audio: the pipeline reuses the
    # stored transcript and runs the hooks again.
    if info.state == "done" and not has_audio(session_dir) and not (session_dir / HOOKS_FAILED).exists():
        return "audio already removed"
    return None


def refine_problem(info: SessionInfo, session_dir: Path) -> str | None:
    """Why ``JobQueue.refine_again`` would refuse this session (None: it can be refined, reverted or
    rewritten without AI). Needs no audio: only ``transcript.json``."""
    if info.state != "done":
        return f"it is {info.state}: only a done session can be refined again"
    if info.excluded:
        return "it was excluded: nothing of it is kept"
    if info.stale:
        return "new data arrived: it is transcribed again first"
    if not (Path(session_dir) / "transcript.json").is_file():
        return "it has no stored transcript"
    return None


class JobQueue:
    def __init__(
        self,
        store: SessionStore,
        runner: Runner = subprocess_runner,
        concurrency: int = 1,
        *,
        clock: Callable[[], int] = _now_ms,
        interval_s: float = TICK_INTERVAL_S,
        on_unprocessable: Callable[[Path], None] = mark_outputs_incomplete,
        refine_runner: RefineRunner = refine_runner,
        refine_settings: Callable[[], Refine] = _saved_refine_settings,
        hook_budget: Callable[[], float] = _saved_hook_budget_s,
    ) -> None:
        if concurrency < 1:
            raise ValueError("concurrency must be at least 1")
        self.store = store
        self.runner = runner
        self.refine_runner = refine_runner
        self.concurrency = concurrency
        self._clock = clock
        self._interval_s = interval_s
        self._on_unprocessable = on_unprocessable
        self._refine_settings = refine_settings
        self._hook_budget = hook_budget
        self._tick_lock = threading.Lock()  # one dispatcher at a time
        self._guard = threading.Lock()  # protects _inflight and _refining
        self._idle = threading.Condition(self._guard)  # notified when a job leaves _inflight or _refining
        self._inflight: set[str] = set()  # STT jobs
        self._refining: set[str] = set()  # refine jobs (one at a time when threaded)
        # Refines that finished but could not be recorded (the store failed): not run again until the
        # next start, or the outputs and hooks would be redone every tick.
        self._unrecorded: set[str] = set()
        self._refine_again_lock = threading.Lock()
        self._abandon = False  # set by stop() when it kills running jobs: their results are dropped
        self._executor: ThreadPoolExecutor | None = None
        self._refine_executor: ThreadPoolExecutor | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._wake = threading.Event()  # a refine is waiting: tick now instead of after the interval
        self._requeue_interrupted()

    # ---- public API ------------------------------------------------------------------------

    def tick(self, now_ms: int) -> None:
        """Queue finished sessions, then start (or inline-run) queued jobs and waiting refines."""
        with self._tick_lock:
            for sid in self.store.finished_candidates(now_ms):
                self.store.set_state(sid, "queued", expect="ended")  # False: a rejoin won
            for info in self.store.list(_ALL):
                if info.state == "done" and info.stale:
                    self._requeue_stale(info.id)
            self._dispatch()
            self._dispatch_refine()

    def retry(self, sid: str) -> None:
        """Queue a ``failed`` (or ``done``, to reprocess) session again and clear its error.

        Reprocessing a ``done`` session that still has its audio is a full run (the settings page's
        «Process again» after an engine or language change): the reuse markers go, and so does the
        old transcript's refine progress. A ``failed`` run that failed only at the outputs or hooks
        reuses its transcript, and so does a ``done`` session without audio whose hooks failed (only
        the hooks can run again)."""
        info = self.store.get(sid)  # UnknownSession for a missing id
        session_dir = self.store.session_dir(sid)
        problem = retry_problem(info, session_dir)
        if problem is not None:
            raise NotRetryable(f"session {sid}: {problem}")
        state = info.state
        reset: dict[str, Any] = {}
        if (info.stale or state == "done") and has_audio(session_dir):
            _drop_rerun_files(session_dir)  # reprocess means reprocess; new audio outdates it anyway
            reset["refine"] = None
        if not self.store.set_state(
            sid, "queued", expect=state, error=None, done_at=None, hook_errors=[], **reset
        ):
            raise NotRetryable(f"session {sid} changed state meanwhile")

    def refine_again(self, sid: str, mode: RefineMode) -> None:
        """Rewrite a ``done`` session's outputs from its stored transcript in the refine lane:
        ``refine`` (ask the model; answered chunks are reused) or ``revert`` (the owner's undo, the
        recognised text). Hooks run again. Needs no audio. Raises
        ``NotRetryable`` with the reason when the session cannot (see ``refine_problem``)."""
        if mode not in REFINE_MODES:
            raise ValueError(f"unknown refine mode {mode!r}")
        # One request at a time: another one's marker must not be overwritten, then removed when its
        # move loses (the lane would then run without the mode that was asked). All of it is quick.
        with self._refine_again_lock:
            info = self.store.get(sid)  # UnknownSession for a missing id
            session_dir = self.store.session_dir(sid)
            problem = refine_problem(info, session_dir)
            if problem is None:
                with self._guard:
                    if info.id in self._inflight or info.id in self._refining:
                        problem = "its last job is still being recorded"
            if problem is not None:
                raise NotRetryable(f"session {sid}: {problem}")
            marker = session_dir / REFINE_PENDING
            marker.write_text(mode, encoding="utf-8")  # first: a restart must find what was asked
            if not self.store.set_state(
                info.id, "processing", expect="done", phase="refine", error=None, done_at=None
            ):
                marker.unlink(missing_ok=True)
                raise NotRetryable(f"session {sid} changed state meanwhile")
        self._wake.set()

    def start(self) -> None:
        if self._thread is not None:
            return
        self._requeue_interrupted()
        self._stop.clear()
        self._wake.clear()
        self._abandon = False
        self._executor = ThreadPoolExecutor(self.concurrency, thread_name_prefix="pleed-job")
        self._refine_executor = ThreadPoolExecutor(1, thread_name_prefix="pleed-refine")
        self._thread = threading.Thread(target=self._loop, name="pleed-queue", daemon=True)
        self._thread.start()

    def stop(self, grace_s: float = STOP_GRACE_S) -> None:
        """Stop ticking; give running jobs ``grace_s`` seconds, then kill their pipelines.

        A killed job's session stays ``processing``: an STT job goes back to ``queued`` the next time
        a queue is created or started (``_requeue_interrupted``), a refine stays in the refine lane and
        resumes there. Takes at most about ``grace_s + KILL_WAIT_S`` seconds. Idempotent.
        """
        thread = self._thread
        if thread is None:
            return
        self._stop.set()
        self._wake.set()
        thread.join()
        with self._tick_lock:  # no dispatch is in progress or can follow
            executors = [e for e in (self._executor, self._refine_executor) if e is not None]
            self._thread = None
            self._executor = None
            self._refine_executor = None
        for executor in executors:
            executor.shutdown(wait=False, cancel_futures=True)
        if self._wait_idle(grace_s):
            return
        log.warning(
            "stopping with jobs still running: killing their pipelines; they run again at the next start"
        )
        self._abandon = True
        deadline = time.monotonic() + KILL_WAIT_S
        # Repeat: a job that was between dispatch and spawning its pipeline starts one after the first kill.
        while time.monotonic() < deadline:
            kill_running_pipelines()
            if self._wait_idle(0.1):
                return
        log.error("jobs did not exit after their pipelines were killed")

    def _requeue_stale(self, sid: str) -> None:
        """A done session got data its result does not cover: run it again (back to ``ended``, so
        the quiet time passes first), or, without its audio, flag the outputs incomplete."""
        try:
            if self.store.get(sid).excluded:  # nothing of an excluded call is kept, so nothing to redo
                self.store.set_state(sid, "done", expect="done", stale=False)
                return
            session_dir = self.store.session_dir(sid)
            if has_audio(session_dir):
                _drop_rerun_files(session_dir)  # the late audio must be transcribed, not skipped
                if self.store.set_state(sid, "ended", expect="done", stale=False, done_at=None):
                    log.info("session %s got data after it was processed; it runs again", sid)
                return
            if not self.store.set_state(sid, "done", expect="done", stale=False, incomplete=True):
                return
            log.warning(
                "session %s got data after its audio was removed; its outputs are marked incomplete", sid
            )
            self._on_unprocessable(session_dir)
        except UnknownSession:
            return
        except Exception:
            log.exception("could not handle the late data of session %s", sid)

    def _wait_idle(self, timeout: float) -> bool:
        with self._idle:
            return self._idle.wait_for(lambda: not self._inflight and not self._refining, timeout)

    # ---- internals -------------------------------------------------------------------------

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()  # before the tick: a wake during it is not lost
            try:
                self.tick(self._clock())
            except Exception:
                log.exception("queue tick failed")
            self._wake.wait(self._interval_s)

    def _requeue_interrupted(self) -> None:
        with self._guard:
            running = self._inflight | self._refining
        for info in self.store.list(_ALL):
            if (
                info.state == "processing"
                and info.phase != "refine"  # the refine lane resumes it: no second transcription
                and info.id not in running
                and self.store.set_state(info.id, "queued", expect="processing")
            ):
                log.warning("session %s was interrupted while processing; queued again", info.id)

    def _dispatch(self) -> None:
        executor = self._executor
        with self._guard:
            free = self.concurrency - len(self._inflight) if executor else _ALL
        if free <= 0:
            return
        waiting = (i for i in self.store.list(_ALL) if i.state == "queued")
        queued = sorted(waiting, key=lambda i: (i.created_at, i.id))
        for info in queued:
            if free <= 0:
                break
            if not self.store.set_state(info.id, "processing", expect="queued", phase="stt"):
                continue
            free -= 1
            with self._guard:
                self._inflight.add(info.id)
            if executor is None:
                self._run(info.id)
            else:
                executor.submit(self._run, info.id)

    def _dispatch_refine(self) -> None:
        """Start the oldest session waiting for its refine (threaded: one at a time; inline: all)."""
        executor = self._refine_executor
        with self._guard:
            if executor is not None and self._refining:
                return
            busy = self._refining | self._unrecorded
        waiting = (
            i for i in self.store.list(_ALL)
            if i.state == "processing" and i.phase == "refine" and i.id not in busy
        )  # fmt: skip
        for info in sorted(waiting, key=lambda i: (i.created_at, i.id)):
            with self._guard:
                self._refining.add(info.id)
            if executor is None:
                self._run_refine(info.id)
                continue
            future = executor.submit(self._run_refine, info.id)
            # Cancelled by stop() before it ran: the lane has one slot, it must not stay taken.
            future.add_done_callback(lambda f, sid=info.id: f.cancelled() and self._forget_refine(sid))
            return

    def _forget_refine(self, sid: str) -> None:
        with self._idle:
            self._refining.discard(sid)
            self._idle.notify_all()

    def _run(self, sid: str) -> None:
        try:
            try:
                result = self.runner(self.store.session_dir(sid))
            except Exception as exc:
                log.exception("job %s crashed", sid)
                result = RunResult(ok=False, error=f"{type(exc).__name__}: {exc}")
            if self._abandon and not result.ok:
                log.warning("session %s was interrupted by shutdown; it stays processing", sid)
                return
            if result.ok and result.refine_pending:
                self._hand_to_refine(sid)
                return
            self._record(sid, result)
        except UnknownSession:
            log.warning("session %s disappeared while its job ran", sid)
        except Exception:
            log.exception("could not record the result of job %s", sid)
        finally:
            with self._idle:
                self._inflight.discard(sid)
                self._idle.notify_all()

    def _hand_to_refine(self, sid: str) -> None:
        """The transcript waits for its refine pass: the session moves to the refine lane, unless data
        arrived meanwhile (then the pass would polish an outdated text: it is transcribed again)."""
        session_dir = self.store.session_dir(sid)
        if self.store.get(sid).stale and has_audio(session_dir):
            _drop_rerun_files(session_dir)
            if self.store.set_state(sid, "ended", expect="processing", stale=False, done_at=None):
                log.info("session %s got data while it was transcribed; it runs again before refine", sid)
                return
        elif self.store.set_state(sid, "processing", expect="processing", phase="refine", error=None):
            self._wake.set()
            return
        log.warning("session %s left processing while its job ran; result dropped", sid)

    def _run_refine(self, sid: str) -> None:
        try:
            session_dir = self.store.session_dir(sid)
            try:
                settings = self._refine_settings()
                enabled = settings.enabled
                timeout = settings.timeout_s + REFINE_GRACE_S + self._hook_budget()
            except Exception:  # unreadable settings: the pass itself will say so, then the fallback runs
                log.exception("cannot read the refine settings")
                enabled, timeout = True, DEFAULT_TIMEOUT_S
            mode, reason = pending_mode(session_dir, enabled)
            result = finish_refine(
                session_dir,
                mode,
                reason,
                runner=self.refine_runner,
                pipeline=self.runner,
                timeout=timeout,
                abandoned=lambda: self._abandon,
            )
            if self._abandon and not result.ok:
                log.warning("the refine of session %s was interrupted by shutdown; it resumes later", sid)
                return
            try:
                self._record(sid, result)
            except UnknownSession:
                raise
            except Exception:
                with self._guard:
                    self._unrecorded.add(sid)
                log.exception(
                    "could not record the refine of session %s; it is not run again until pleed restarts", sid
                )
        except UnknownSession:
            log.warning("session %s disappeared while its refine ran", sid)
        except Exception:
            log.exception("could not record the refine of session %s", sid)
        finally:
            self._forget_refine(sid)
            self._wake.set()  # the next waiting refine, if any

    def _record(self, sid: str, result: RunResult) -> None:
        """Store a finished job: ``done`` with its outputs, or ``failed`` with its error."""
        if result.ok:
            moved = self.store.set_state(
                sid,
                "done",
                expect="processing",
                error=None,
                outputs=list(result.outputs),
                hook_errors=result.hook_errors,
                excluded=result.excluded,
                refine=result.refine,  # None: refine off, the session's old summary goes
                done_at=self._clock(),
            )
            if moved and self.store.get(sid).stale:
                self._requeue_stale(sid)
        else:
            error = _tail(result.error) if result.error else "pipeline failed without a message"
            if self.store.get(sid).stale:
                _drop_rerun_files(self.store.session_dir(sid))  # late data arrived mid-run
            # A retry processes everything stored, late data included.
            moved = self.store.set_state(sid, "failed", expect="processing", error=error, stale=False)
        if not moved:
            log.warning("session %s left processing while its job ran; result dropped", sid)
