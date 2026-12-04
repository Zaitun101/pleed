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
are killed and their sessions are left ``processing``, which the next queue (or the next
``start()``) puts back to ``queued``. A job never outlives the daemon as an orphan.
"""

from __future__ import annotations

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

from pleed._proc import child_options, kill_group_of_file, kill_tree, python_child_env, reap, track
from pleed.hooks import COMMAND_PID_FILE, HOOKS_FAILED
from pleed.store import REUSE_MARKERS, SessionInfo, SessionStore, UnknownSession

log = logging.getLogger(__name__)

TICK_INTERVAL_S = 5.0
STOP_GRACE_S = 3.0  # how long stop() lets running jobs finish before killing their pipelines
KILL_WAIT_S = 5.0  # how long stop() waits for the killed jobs to return
DEFAULT_TIMEOUT_S = 4 * 3600
ERROR_BYTES = 2048
LOG_FILENAME = "pipeline.log"  # the stderr of a failed pipeline run, in the session directory
LOG_BYTES = 256 * 1024
_LOG_POINTER = f" (full log: {LOG_FILENAME})"
_ALL = sys.maxsize
_PIPELINE_ARGV = (sys.executable, "-m", "pleed.pipeline.run")


def _drop_reuse_markers(session_dir: Path) -> None:
    for name in REUSE_MARKERS:  # the store drops them itself when late data wakes a queued session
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


Runner = Callable[[Path], RunResult]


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


def _command(session_dir: Path, argv: Sequence[str] | None) -> list[str]:
    return [*(argv if argv is not None else _PIPELINE_ARGV), str(session_dir)]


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
    """Kill a pipeline process, its group and the hook run-command it may be waiting on (that one
    leads a group of its own, so the pipeline's kill does not reach it)."""
    kill_tree(proc)
    kill_group_of_file(Path(session_dir) / COMMAND_PID_FILE)


def subprocess_runner(
    session_dir: Path,
    *,
    timeout: float = DEFAULT_TIMEOUT_S,
    argv: Sequence[str] | None = None,
) -> RunResult:
    """Run the pipeline for one session in a child process.

    Success is exit code 0 plus a JSON object on the last stdout line whose ``error`` is null
    and whose ``outputs`` is a list of strings. Anything else is a failure: the error is the
    ``error`` the pipeline printed (a readable reason), else the end of stderr pointing to the log,
    else a generic message. A failed run's stderr (its last 256 KB) is kept in
    ``<session_dir>/pipeline.log``; a successful run removes an old one. A job
    that outlives ``timeout`` seconds is killed with its whole process group and fails with the
    error ``"timeout"``. ``argv`` replaces the command (the session directory is appended); it
    exists for tests.
    """
    (Path(session_dir) / COMMAND_PID_FILE).unlink(missing_ok=True)  # a crashed run's: never trust it
    try:
        proc = subprocess.Popen(
            _command(session_dir, argv),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=python_child_env(),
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
            _write_log(session_dir, "")
            return RunResult(
                ok=True,
                outputs=outputs,
                hook_errors=_hook_errors(reported),
                excluded=reported.get("excluded") is True,
            )
        _write_log(session_dir, stderr)
        return RunResult(ok=False, error="pipeline returned invalid outputs")
    logged = _write_log(session_dir, stderr)
    if printed_error is not None:
        return RunResult(ok=False, error=_tail(str(printed_error)))
    if stderr:
        pointer = _LOG_POINTER if logged else ""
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


def _write_log(session_dir: Path, stderr: str) -> bool:
    """Keep the end of a failed run's stderr next to the session (empty: remove an old log).
    Returns whether the log was written."""
    path = Path(session_dir) / LOG_FILENAME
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
    ) -> None:
        if concurrency < 1:
            raise ValueError("concurrency must be at least 1")
        self.store = store
        self.runner = runner
        self.concurrency = concurrency
        self._clock = clock
        self._interval_s = interval_s
        self._on_unprocessable = on_unprocessable
        self._tick_lock = threading.Lock()  # one dispatcher at a time
        self._guard = threading.Lock()  # protects _inflight
        self._idle = threading.Condition(self._guard)  # notified when a job leaves _inflight
        self._inflight: set[str] = set()
        self._abandon = False  # set by stop() when it kills running jobs: their results are dropped
        self._executor: ThreadPoolExecutor | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._requeue_interrupted()

    # ---- public API ------------------------------------------------------------------------

    def tick(self, now_ms: int) -> None:
        """Queue finished sessions, then start (or inline-run) queued jobs."""
        with self._tick_lock:
            for sid in self.store.finished_candidates(now_ms):
                self.store.set_state(sid, "queued", expect="ended")  # False: a rejoin won
            for info in self.store.list(_ALL):
                if info.state == "done" and info.stale:
                    self._requeue_stale(info.id)
            self._dispatch()

    def retry(self, sid: str) -> None:
        """Queue a ``failed`` (or ``done``, to reprocess) session again and clear its error.

        Reprocessing a ``done`` session that still has its audio is a full run (the settings page's
        «Process again» after an engine or language change): the reuse markers go. A ``failed`` run
        that failed only at the outputs or hooks reuses its transcript, and so does a ``done`` session
        without audio whose hooks failed (only the hooks can run again)."""
        info = self.store.get(sid)  # UnknownSession for a missing id
        session_dir = self.store.session_dir(sid)
        problem = retry_problem(info, session_dir)
        if problem is not None:
            raise NotRetryable(f"session {sid}: {problem}")
        state = info.state
        if (info.stale or state == "done") and has_audio(session_dir):
            _drop_reuse_markers(session_dir)  # reprocess means reprocess; new audio outdates it anyway
        if not self.store.set_state(sid, "queued", expect=state, error=None, done_at=None, hook_errors=[]):
            raise NotRetryable(f"session {sid} changed state meanwhile")

    def start(self) -> None:
        if self._thread is not None:
            return
        self._requeue_interrupted()
        self._stop.clear()
        self._abandon = False
        self._executor = ThreadPoolExecutor(self.concurrency, thread_name_prefix="pleed-job")
        self._thread = threading.Thread(target=self._loop, name="pleed-queue", daemon=True)
        self._thread.start()

    def stop(self, grace_s: float = STOP_GRACE_S) -> None:
        """Stop ticking; give running jobs ``grace_s`` seconds, then kill their pipelines.

        A killed job's session stays ``processing`` and goes back to ``queued`` the next time a
        queue is created or started (``_requeue_interrupted``). Takes at most about
        ``grace_s + KILL_WAIT_S`` seconds. Idempotent.
        """
        thread, executor = self._thread, self._executor
        if thread is None:
            return
        self._stop.set()
        thread.join()
        with self._tick_lock:  # no dispatch is in progress or can follow
            self._thread = None
            self._executor = None
        if executor is None:
            return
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
                _drop_reuse_markers(session_dir)  # the late audio must be transcribed, not skipped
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
            return self._idle.wait_for(lambda: not self._inflight, timeout)

    # ---- internals -------------------------------------------------------------------------

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick(self._clock())
            except Exception:
                log.exception("queue tick failed")
            self._stop.wait(self._interval_s)

    def _requeue_interrupted(self) -> None:
        with self._guard:
            running = set(self._inflight)
        for info in self.store.list(_ALL):
            if (
                info.state == "processing"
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
            if not self.store.set_state(info.id, "processing", expect="queued"):
                continue
            free -= 1
            with self._guard:
                self._inflight.add(info.id)
            if executor is None:
                self._run(info.id)
            else:
                executor.submit(self._run, info.id)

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
            if result.ok:
                moved = self.store.set_state(
                    sid,
                    "done",
                    expect="processing",
                    error=None,
                    outputs=list(result.outputs),
                    hook_errors=result.hook_errors,
                    excluded=result.excluded,
                    done_at=self._clock(),
                )
                if moved and self.store.get(sid).stale:
                    self._requeue_stale(sid)
            else:
                error = _tail(result.error) if result.error else "pipeline failed without a message"
                if self.store.get(sid).stale:
                    _drop_reuse_markers(self.store.session_dir(sid))  # late data arrived mid-run
                # A retry processes everything stored, late data included.
                moved = self.store.set_state(sid, "failed", expect="processing", error=error, stale=False)
            if not moved:
                log.warning("session %s left processing while its job ran; result dropped", sid)
        except UnknownSession:
            log.warning("session %s disappeared while its job ran", sid)
        except Exception:
            log.exception("could not record the result of job %s", sid)
        finally:
            with self._idle:
                self._inflight.discard(sid)
                self._idle.notify_all()
