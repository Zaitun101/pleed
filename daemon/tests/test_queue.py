"""Job queue: queueing is compare-and-set, restart-safe, one runner call per session."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import sys
import threading
import time

import pytest

from pleed import config
from pleed.config import Hooks, Refine
from pleed.queue import (
    _PIPELINE_ARGV,
    KILL_WAIT_S,
    REFINE_GRACE_S,
    JobQueue,
    NotRetryable,
    RunResult,
    _command,
    hook_budget_s,
    refine_runner,
    subprocess_runner,
)
from pleed.store import SessionStore, UnknownSession

T0 = 1_796_292_930_000
NOW = 1_800_000_000_000
LATER = NOW + 10_000_000  # far past every quiet threshold
SID = "meet-20261203T101530-k3x7"
SID2 = "meet-20261203T102130-bbbb"


def start_event(sid, started_at=T0, code="abc-defg-hij"):
    return {
        "type": "session_start",
        "protocol": 1,
        "session": sid,
        "platform": "meet",
        "meeting_code": code,
        "title": "Weekly",
        "url": "https://meet.example.test/x",
        "started_at": started_at,
        "ext_version": "0.1.0",
        "browser": "chrome/120",
    }


def make_session(store, sid, *, started_at=T0, code="abc-defg-hij"):
    store.append_events(sid, [start_event(sid, started_at, code)], now_ms=NOW)
    store.put_chunk(sid, "lane0", 0, started_at, b"AUDIO", now_ms=NOW)
    store.append_events(sid, [{"type": "session_end", "t": started_at, "reason": "left"}], now_ms=NOW)
    return sid


class Runner:
    def __init__(self, result=None):
        self.calls = []
        self.result = result or RunResult(ok=True, outputs=["out.md", "out.json"], error=None)

    def __call__(self, session_dir):
        self.calls.append(session_dir)
        return self.result


@pytest.fixture
def store(tmp_path) -> SessionStore:
    return SessionStore(tmp_path / "sessions")


# --- tick ---------------------------------------------------------------------------------


def test_tick_runs_candidates_once(store):
    make_session(store, SID)
    runner = Runner()
    queue = JobQueue(store, runner)
    queue.tick(LATER)
    queue.tick(LATER + 5000)
    assert runner.calls == [store.root / SID]
    info = store.get(SID)
    assert info.state == "done"
    assert info.outputs == ["out.md", "out.json"]
    assert info.error is None


def test_done_records_the_queue_clock_in_done_at(store):
    make_session(store, SID)
    JobQueue(store, Runner(), clock=lambda: LATER + 123).tick(LATER)
    assert store.get(SID).done_at == LATER + 123


def test_failed_job_has_no_done_at(store):
    make_session(store, SID)
    JobQueue(store, Runner(RunResult(ok=False, error="x")), clock=lambda: LATER).tick(LATER)
    assert store.get(SID).done_at is None


def test_tick_waits_for_the_quiet_period(store):
    make_session(store, SID)
    runner = Runner()
    JobQueue(store, runner).tick(NOW + 60_000)
    assert runner.calls == []
    assert store.get(SID).state == "ended"


def test_tick_runs_oldest_first(store):
    make_session(store, SID, started_at=T0 + 500, code="b")
    make_session(store, SID2, started_at=T0, code="a")
    runner = Runner()
    JobQueue(store, runner).tick(LATER)
    assert runner.calls == [store.root / SID2, store.root / SID]


def test_failed_job_keeps_session_and_reason(store):
    make_session(store, SID)
    runner = Runner(RunResult(ok=False, outputs=[], error="engine exploded"))
    queue = JobQueue(store, runner)
    queue.tick(LATER)
    queue.tick(LATER + 5000)
    info = store.get(SID)
    assert info.state == "failed"
    assert info.error == "engine exploded"
    assert len(runner.calls) == 1  # failed sessions are not rerun by themselves
    assert (store.root / SID / "events.jsonl").is_file()


def test_runner_exception_becomes_a_failed_job(store):
    make_session(store, SID)

    def boom(session_dir):
        raise RuntimeError("kaput")

    JobQueue(store, boom).tick(LATER)
    info = store.get(SID)
    assert info.state == "failed"
    assert "kaput" in info.error


def test_error_is_clipped_to_the_last_2_kb(store):
    make_session(store, SID)
    runner = Runner(RunResult(ok=False, outputs=[], error="a" * 5000 + "TAIL"))
    JobQueue(store, runner).tick(LATER)
    error = store.get(SID).error
    assert len(error.encode()) <= 2048
    assert error.endswith("TAIL")


def test_candidate_reopened_before_queueing_is_not_run(store):
    make_session(store, SID)

    class Reopening(SessionStore):
        def finished_candidates(self, now_ms):
            found = super().finished_candidates(now_ms)
            for sid in found:  # a rejoin reopens it right after the candidate list was made
                self.set_state(sid, "recording")
            return found

    racing = Reopening(store.root)
    runner = Runner()
    JobQueue(racing, runner).tick(LATER)
    assert runner.calls == []
    assert racing.get(SID).state == "recording"


def test_session_taken_between_queued_and_processing_is_not_run(store):
    make_session(store, SID)

    class Stealing(SessionStore):
        def set_state(self, sid, state, *, expect=None, **meta):
            ok = super().set_state(sid, state, expect=expect, **meta)
            if state == "queued" and ok:  # someone reopens it after it was queued
                super().set_state(sid, "recording")
            return ok

    racing = Stealing(store.root)
    runner = Runner()
    JobQueue(racing, runner).tick(LATER)
    assert runner.calls == []
    assert racing.get(SID).state == "recording"


# --- restart safety -----------------------------------------------------------------------


def test_processing_on_start_requeued(store):
    make_session(store, SID)
    store.set_state(SID, "processing")
    runner = Runner()
    queue = JobQueue(store, runner)
    assert store.get(SID).state == "queued"
    queue.tick(NOW)  # not even a candidate by time: it is simply queued
    assert runner.calls == [store.root / SID]
    assert store.get(SID).state == "done"


def test_start_also_requeues_processing(store):
    make_session(store, SID)
    runner = Runner()
    queue = JobQueue(store, runner)
    store.set_state(SID, "processing")  # left over from a crashed predecessor
    queue.start()
    try:
        wait_for(lambda: store.get(SID).state == "done")
    finally:
        queue.stop()
    assert len(runner.calls) == 1


# --- retry --------------------------------------------------------------------------------


def test_retry_failed(store):
    make_session(store, SID)
    runner = Runner(RunResult(ok=False, outputs=[], error="nope"))
    queue = JobQueue(store, runner)
    queue.tick(LATER)
    assert store.get(SID).state == "failed"
    queue.retry(SID)
    info = store.get(SID)
    assert (info.state, info.error) == ("queued", None)
    runner.result = RunResult(ok=True, outputs=["x.md"], error=None)
    queue.tick(LATER + 5000)
    assert store.get(SID).state == "done"
    assert len(runner.calls) == 2


def test_retry_done_reprocesses_and_clears_done_at(store):
    make_session(store, SID)
    runner = Runner()
    queue = JobQueue(store, runner, clock=lambda: LATER)
    queue.tick(LATER)
    assert store.get(SID).done_at == LATER
    queue.retry(SID)
    info = store.get(SID)
    assert (info.state, info.done_at) == ("queued", None)


def test_retry_done_refuses_when_audio_was_removed(store):
    make_session(store, SID)
    queue = JobQueue(store, Runner())
    queue.tick(LATER)
    shutil.rmtree(store.root / SID / "streams")
    with pytest.raises(NotRetryable, match="audio already removed"):
        queue.retry(SID)
    assert store.get(SID).state == "done"


def test_retry_done_refuses_when_streams_hold_no_audio(store):
    make_session(store, SID)
    queue = JobQueue(store, Runner())
    queue.tick(LATER)
    for webm in (store.root / SID / "streams").glob("*.webm"):
        webm.unlink()
    with pytest.raises(NotRetryable, match="audio already removed"):
        queue.retry(SID)


def test_retry_failed_does_not_need_audio_check_to_pass_when_audio_is_there(store):
    make_session(store, SID)
    queue = JobQueue(store, Runner(RunResult(ok=False, error="x")))
    queue.tick(LATER)
    queue.retry(SID)
    assert store.get(SID).state == "queued"


@pytest.mark.parametrize("state", ["recording", "ended", "queued", "processing"])
def test_retry_refuses_other_states(store, state):
    make_session(store, SID)
    queue = JobQueue(store, Runner())  # built first: a processing session would be requeued
    store.set_state(SID, state)
    with pytest.raises(NotRetryable):
        queue.retry(SID)
    assert issubclass(NotRetryable, ValueError)
    assert store.get(SID).state == state


def test_retry_unknown_session(store):
    with pytest.raises(UnknownSession):
        JobQueue(store, Runner()).retry(SID)


# --- threads ------------------------------------------------------------------------------


def wait_for(cond, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return
        time.sleep(0.01)
    raise AssertionError("condition not reached")


def test_background_thread_ticks_and_stops_cleanly(store):
    make_session(store, SID)
    runner = Runner()
    queue = JobQueue(store, runner, clock=lambda: LATER, interval_s=0.01)
    queue.start()
    try:
        wait_for(lambda: store.get(SID).state == "done")
    finally:
        queue.stop()
    assert len(runner.calls) == 1
    assert not [t for t in threading.enumerate() if t.name.startswith("pleed-queue")]
    queue.stop()  # idempotent


def test_concurrency_limits_parallel_jobs(store):
    for sid, code in ((SID, "a"), (SID2, "b")):
        make_session(store, sid, code=code)
    gate = threading.Event()
    running = []
    peak = []
    lock = threading.Lock()

    def runner(session_dir):
        with lock:
            running.append(session_dir)
            peak.append(len(running))
        gate.wait(5)
        with lock:
            running.remove(session_dir)
        return RunResult(ok=True, outputs=[], error=None)

    queue = JobQueue(store, runner, concurrency=2, clock=lambda: LATER, interval_s=0.01)
    queue.start()
    try:
        wait_for(lambda: len(running) == 2)
        gate.set()
        wait_for(lambda: all(store.get(s).state == "done" for s in (SID, SID2)))
    finally:
        gate.set()
        queue.stop()
    assert max(peak) == 2


def test_concurrency_one_runs_jobs_one_at_a_time(store):
    for sid, code in ((SID, "a"), (SID2, "b")):
        make_session(store, sid, code=code)
    active = []
    peak = []
    lock = threading.Lock()

    def runner(session_dir):
        with lock:
            active.append(1)
            peak.append(len(active))
        time.sleep(0.05)
        with lock:
            active.pop()
        return RunResult(ok=True, outputs=[], error=None)

    queue = JobQueue(store, runner, concurrency=1, clock=lambda: LATER, interval_s=0.01)
    queue.start()
    try:
        wait_for(lambda: all(store.get(s).state == "done" for s in (SID, SID2)))
    finally:
        queue.stop()
    assert max(peak) == 1


# --- subprocess runner --------------------------------------------------------------------


def run(tmp_path, code, **kw):
    return subprocess_runner(tmp_path, argv=[sys.executable, "-c", code], **kw)


def test_subprocess_runner_parses_the_last_json_line(tmp_path):
    code = (
        "import json,sys\n"
        "print('progress...')\n"
        "print(json.dumps({'outputs': ['a.md', 'a.json'], 'error': None}))\n"
    )
    result = run(tmp_path, code)
    assert result == RunResult(ok=True, outputs=["a.md", "a.json"], error=None)


def test_subprocess_runner_passes_the_session_dir_last(tmp_path):
    code = "import json,sys; print(json.dumps({'outputs': [sys.argv[-1]], 'error': None}))"
    assert run(tmp_path, code).outputs == [str(tmp_path)]


def test_subprocess_runner_nonzero_exit_is_failure_with_stderr(tmp_path):
    code = "import sys; sys.stderr.write('x' * 5000 + 'BOOM'); sys.exit(3)"
    result = run(tmp_path, code)
    assert result.ok is False
    assert result.outputs == []
    assert len(result.error.encode()) <= 2048
    assert "BOOM" in result.error and "pipeline.log" in result.error  # the reason, and where the rest is
    assert (tmp_path / "pipeline.log").read_text().endswith("BOOM")


def test_subprocess_runner_unparsable_output_is_failure(tmp_path):
    code = "import sys; print('not json'); sys.stderr.write('warn: odd')"
    result = run(tmp_path, code)
    assert result.ok is False
    assert "warn: odd" in result.error


def test_subprocess_runner_reported_error_is_failure(tmp_path):
    code = "import json; print(json.dumps({'outputs': [], 'error': 'engine missing'}))"
    result = run(tmp_path, code)
    assert result.ok is False
    assert "engine missing" in result.error


def test_subprocess_runner_failure_without_stderr_still_has_a_reason(tmp_path):
    result = run(tmp_path, "import sys; sys.exit(2)")
    assert result.ok is False
    assert result.error
    assert not (tmp_path / "pipeline.log").exists()


def test_subprocess_runner_success_leaves_no_stale_log(tmp_path):
    (tmp_path / "pipeline.log").write_text("old failure")
    code = (
        "import json, sys; sys.stderr.write('INFO fine'); print(json.dumps({'outputs': [], 'error': None}))"
    )
    assert run(tmp_path, code).ok
    assert not (tmp_path / "pipeline.log").exists()


def test_subprocess_runner_timeout(tmp_path):
    result = run(tmp_path, "import time; time.sleep(30)", timeout=0.5)
    assert result == RunResult(ok=False, outputs=[], error="timeout")


@pytest.mark.skipif(os.name != "posix", reason="process groups are POSIX")
def test_subprocess_runner_timeout_kills_grandchildren(tmp_path):
    pid_file = tmp_path / "grandchild.pid"
    code = (
        "import subprocess, sys, time\n"
        "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        f"open({str(pid_file)!r}, 'w').write(str(g.pid))\n"
        "time.sleep(30)\n"
    )
    started = time.monotonic()
    try:
        result = run(tmp_path, code, timeout=2)
        assert result == RunResult(ok=False, outputs=[], error="timeout")
        assert time.monotonic() - started < 15  # not held up by the grandchild's open pipes
        grandchild = int(pid_file.read_text())

        def gone():
            try:
                os.kill(grandchild, 0)
            except ProcessLookupError:
                return True
            return False

        wait_for(gone)
    finally:
        if pid_file.exists():
            with contextlib.suppress(ProcessLookupError):
                os.kill(int(pid_file.read_text()), signal.SIGKILL)


def pid_gone(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


SLEEPER = (
    "import os, subprocess, sys, time\n"
    "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
    "open(os.path.join(sys.argv[1], 'child.pid'), 'w').write(f'{os.getpid()} {g.pid}')\n"
    "time.sleep(60)\n"
)


def sleeping_runner(session_dir):
    return subprocess_runner(session_dir, argv=[sys.executable, "-c", SLEEPER])


@pytest.mark.skipif(os.name != "posix", reason="process groups are POSIX")
def test_stop_kills_running_pipelines_and_the_session_runs_again_after_a_restart(store):
    make_session(store, SID)
    pid_file = store.root / SID / "child.pid"
    queue = JobQueue(store, sleeping_runner, clock=lambda: LATER, interval_s=0.01)
    queue.start()
    pids = []
    try:
        wait_for(lambda: store.get(SID).state == "processing" and pid_file.exists() and pid_file.read_text())
        pids = [int(p) for p in pid_file.read_text().split()]
        started = time.monotonic()
        queue.stop(grace_s=0.2)
        assert time.monotonic() - started < KILL_WAIT_S + 2  # bounded, not the 4 h job timeout
    finally:
        for pid in pids:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
    assert all(pid_gone(pid) for pid in pids)  # the pipeline and its grandchild: no orphan
    assert store.get(SID).state == "processing"  # not recorded as failed
    assert store.get(SID).error is None
    JobQueue(store, Runner())  # the next start
    assert store.get(SID).state == "queued"


def test_stop_lets_a_job_finish_within_the_grace(store):
    make_session(store, SID)

    def slow(session_dir):
        time.sleep(0.4)
        return RunResult(ok=True, outputs=["a.md"])

    queue = JobQueue(store, slow, clock=lambda: LATER, interval_s=0.01)
    queue.start()
    wait_for(lambda: store.get(SID).state == "processing")
    queue.stop(grace_s=10)
    assert store.get(SID).state == "done"


@pytest.mark.skipif(os.name != "posix", reason="process groups are POSIX")
def test_subprocess_runner_kills_its_child_when_interrupted(tmp_path):
    pid_file = tmp_path / "child.pid"
    code = f"import os, time; open({str(pid_file)!r}, 'w').write(str(os.getpid())); time.sleep(60)"
    main = threading.get_ident()
    assert main == threading.main_thread().ident  # the interrupt below must land in this thread

    def interrupt_when_started():
        wait_for(lambda: pid_file.exists() and pid_file.read_text())
        signal.pthread_kill(main, signal.SIGINT)

    helper = threading.Thread(target=interrupt_when_started)
    helper.start()
    try:
        with pytest.raises(KeyboardInterrupt):
            run(tmp_path, code, timeout=60)
    finally:
        helper.join()
    child = int(pid_file.read_text())
    try:
        wait_for(lambda: pid_gone(child))
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(child, signal.SIGKILL)


def test_subprocess_runner_nonzero_exit_uses_the_printed_error_when_stderr_is_empty(tmp_path):
    code = "import json, sys; print(json.dumps({'outputs': [], 'error': 'no engine'})); sys.exit(1)"
    assert run(tmp_path, code) == RunResult(ok=False, outputs=[], error="no engine")


def test_subprocess_runner_printed_error_wins_over_stderr_which_goes_to_the_log(tmp_path):
    code = (
        "import json, sys; sys.stderr.write('INFO loading\\nTraceback...\\nValueError: x')\n"
        "print(json.dumps({'outputs': [], 'error': 'no transcription engine usable'})); sys.exit(1)"
    )
    assert run(tmp_path, code).error == "no transcription engine usable"
    assert (tmp_path / "pipeline.log").read_text().endswith("ValueError: x")


@pytest.mark.parametrize("outputs", ['"a.md"', "[1, 2]", "{}", "null"])
def test_subprocess_runner_invalid_outputs_is_a_specific_failure(tmp_path, outputs):
    code = f"import json; print(json.dumps({{'outputs': json.loads('{outputs}'), 'error': None}}))"
    assert run(tmp_path, code) == RunResult(ok=False, outputs=[], error="pipeline returned invalid outputs")


def test_default_command_runs_the_pipeline_module_with_the_session_dir(tmp_path):
    assert tuple(_PIPELINE_ARGV) == (sys.executable, "-m", "pleed.pipeline.run")
    assert _command(tmp_path, None) == [sys.executable, "-m", "pleed.pipeline.run", str(tmp_path)]
    assert _command(tmp_path, ["x", "y"]) == ["x", "y", str(tmp_path)]


# --- late writes ----------------------------------------------------------------------------


def test_a_write_while_processing_requeues_the_session_once_after_its_job(store):
    make_session(store, SID)
    calls = []

    def runner(session_dir):
        calls.append(session_dir)
        if len(calls) == 1:  # the browser delivers a backlog chunk while the job runs
            store.put_chunk(SID, "lane0", 1, T0 + 2000, b"LATE", now_ms=LATER + 1)
        return RunResult(ok=True, outputs=["out.md"])

    queue = JobQueue(store, runner, clock=lambda: LATER + 2)
    queue.tick(LATER)
    info = store.get(SID)
    assert info.state == "ended" and not info.stale and info.done_at is None
    queue.tick(LATER + 60_000)  # still inside the quiet time after the late write
    assert len(calls) == 1
    queue.tick(LATER + 1 + 121_000)
    assert len(calls) == 2
    assert store.get(SID).state == "done" and not store.get(SID).stale


def test_a_late_write_to_a_done_session_requeues_it(store):
    make_session(store, SID)
    runner = Runner()
    queue = JobQueue(store, runner)
    queue.tick(LATER)
    store.put_chunk(SID, "lane0", 1, T0 + 2000, b"LATE", now_ms=LATER + 10)
    queue.tick(LATER + 20)
    assert store.get(SID).state == "ended" and not store.get(SID).stale
    queue.tick(LATER + 10 + 121_000)
    assert len(runner.calls) == 2 and store.get(SID).state == "done"


def test_a_stale_session_without_audio_keeps_done_and_its_outputs_say_incomplete(store):
    make_session(store, SID)
    marked = []
    queue = JobQueue(store, Runner(), on_unprocessable=marked.append)
    queue.tick(LATER)
    shutil.rmtree(store.root / SID / "streams")  # retention removed the audio
    store.put_chunk(SID, "lane0", 1, T0 + 2000, b"LATE", now_ms=LATER + 10)
    queue.tick(LATER + 20)
    info = store.get(SID)
    assert info.state == "done" and not info.stale and info.incomplete
    assert marked == [store.root / SID]


def test_a_failed_job_clears_the_stale_flag(store):
    make_session(store, SID)

    def runner(session_dir):
        store.append_events(SID, [{"type": "title", "t": T0 + 1, "title": "x"}], now_ms=LATER + 1)
        return RunResult(ok=False, error="boom")

    JobQueue(store, runner).tick(LATER)
    info = store.get(SID)
    assert info.state == "failed" and not info.stale  # a retry processes everything anyway


# --- refine lane --------------------------------------------------------------------------


REFINED = RunResult(
    ok=True,
    outputs=["r.md"],
    refine={"status": "refined", "edits": 3, "reason": None, "chunks": 1, "chunks_done": 1},
)


def plain_result(reason):
    return RunResult(
        ok=True,
        outputs=["p.md"],
        refine={"status": "fallback", "edits": 0, "reason": reason, "chunks": 0, "chunks_done": 0},
    )


def write_transcript(store, sid, language="en"):
    (store.root / sid / "transcript.json").write_text(json.dumps({"language": language}), encoding="utf-8")


class PendingRunner(Runner):
    """The pipeline with refine on: writes ``transcript.json`` and the marker, no outputs."""

    def __init__(self, store, language="en"):
        super().__init__(RunResult(ok=True, refine_pending=True))
        self.store = store
        self.language = language
        self.phases = []

    def __call__(self, session_dir):
        self.phases.append(self.store.get(session_dir.name).phase)
        write_transcript(self.store, session_dir.name, self.language)
        (session_dir / "refine.pending").write_text("", encoding="utf-8")
        return super().__call__(session_dir)


class RefineRunner:
    # Every fake made in a test: ``_refine_invariants`` checks them after it. An assert inside the call
    # would be caught by the queue (``_call`` turns any exception into a failed run) and never fail.
    made: list[RefineRunner] = []

    def __init__(self, results=None):
        self.calls = []  # (session_dir, mode, reason, timeout)
        self.results = results or {}
        self.violations = []
        RefineRunner.made.append(self)

    def __call__(self, session_dir, mode, reason=None, *, timeout):
        if mode == "plain" and not reason:
            self.violations.append("a fallback always says why")
        self.calls.append((session_dir, mode, reason, timeout))
        found = self.results.get(mode, REFINED if mode == "refine" else plain_result(reason))
        return found(session_dir) if callable(found) else found

    @property
    def modes(self):
        return [c[1] for c in self.calls]


@pytest.fixture(autouse=True)
def _refine_invariants():
    RefineRunner.made.clear()
    yield
    assert [v for fake in RefineRunner.made for v in fake.violations] == []


def test_a_refine_invariant_broken_inside_the_queue_is_still_seen(store):
    make_session(store, SID)
    fake = RefineRunner()
    JobQueue(store, no_stt, refine_runner=fake)  # the queue swallows exceptions of a runner
    fake(store.root / SID, "plain", None, timeout=1)
    assert fake.violations == ["a fallback always says why"]
    fake.violations.clear()  # seen: the fixture must not fail this test


def refine_on(timeout_s=600, enabled=True):
    return lambda: Refine(enabled=enabled, timeout_s=timeout_s)


def no_stt(session_dir):
    raise AssertionError("the STT pipeline must not run")


def test_refine_pending_goes_to_refine_lane_and_stt_lane_moves_on(store):
    make_session(store, SID, started_at=T0, code="a")
    make_session(store, SID2, started_at=T0 + 500, code="b")
    gate, entered = threading.Event(), threading.Event()
    pending = PendingRunner(store)

    def stt(session_dir):
        if session_dir.name == SID:
            return pending(session_dir)
        return RunResult(ok=True, outputs=["b.md"])

    def refine(session_dir, mode, reason=None, *, timeout):
        entered.set()
        gate.wait(5)
        return REFINED

    queue = JobQueue(
        store, stt, concurrency=1, refine_runner=refine, refine_settings=refine_on(),
        clock=lambda: LATER, interval_s=0.01,
    )  # fmt: skip
    queue.start()
    try:
        wait_for(entered.is_set)
        wait_for(lambda: store.get(SID2).state == "done")  # transcribed while SID's refine is held
        info = store.get(SID)
        assert (info.state, info.phase, info.outputs) == ("processing", "refine", [])
        gate.set()
        wait_for(lambda: store.get(SID).state == "done")
    finally:
        gate.set()
        queue.stop()
    info = store.get(SID)
    assert info.phase is None and info.outputs == ["r.md"] and info.error is None
    assert info.refine == REFINED.refine
    assert pending.phases == ["stt"]


def test_refine_failure_falls_back_to_plain_done(store):
    make_session(store, SID)
    refine = RefineRunner({"refine": RunResult(ok=False, error="Traceback: KeyError 'sk-secret'")})
    queue = JobQueue(store, PendingRunner(store), refine_runner=refine, refine_settings=refine_on(600))
    queue.tick(LATER)
    info = store.get(SID)
    assert (info.state, info.error, info.phase) == ("done", None, None)
    assert info.refine["status"] == "fallback"
    assert refine.modes == ["refine", "plain"]
    _, _, reason, timeout = refine.calls[1]
    assert reason == "AI error"  # plain words in the call's language, never the stderr
    # refine.timeout_s + 300 for the outputs + what the configured hooks may take (none here)
    assert {c[3] for c in refine.calls} == {600 + REFINE_GRACE_S + hook_budget_s(Hooks())}


def test_refine_timeout_falls_back_with_the_time_limit_in_the_call_language(store):
    make_session(store, SID)
    refine = RefineRunner({"refine": RunResult(ok=False, error="timeout")})
    queue = JobQueue(store, PendingRunner(store, "ru"), refine_runner=refine, refine_settings=refine_on())
    queue.tick(LATER)
    assert store.get(SID).state == "done"
    assert refine.calls[1][1:3] == ("plain", "лимит времени")


def test_refine_and_plain_both_fail_is_failed(store):
    make_session(store, SID)
    refine = RefineRunner(
        {"refine": RunResult(ok=False, error="boom"), "plain": RunResult(ok=False, error="disk full")}
    )
    JobQueue(store, PendingRunner(store), refine_runner=refine, refine_settings=refine_on()).tick(LATER)
    info = store.get(SID)
    assert (info.state, info.error, info.phase) == ("failed", "disk full", None)


def test_refine_crash_falls_back_too(store):
    make_session(store, SID)

    def crash(session_dir):
        raise RuntimeError("kaput")

    refine = RefineRunner({"refine": crash})
    JobQueue(store, PendingRunner(store), refine_runner=refine, refine_settings=refine_on()).tick(LATER)
    assert store.get(SID).state == "done"
    assert refine.modes == ["refine", "plain"]


def test_refine_off_never_reaches_the_refine_runner(store):
    make_session(store, SID)

    def refine(*a, **kw):
        raise AssertionError("refine must not run")

    JobQueue(store, Runner(), refine_runner=refine, refine_settings=refine_on(enabled=False)).tick(LATER)
    info = store.get(SID)
    assert (info.state, info.outputs, info.refine, info.phase) == ("done", ["out.md", "out.json"], None, None)


def test_restart_resumes_refine_without_stt(store):
    make_session(store, SID)
    write_transcript(store, SID)
    (store.root / SID / "refine.pending").write_text("", encoding="utf-8")
    store.set_state(SID, "processing", phase="refine")  # the daemon died during the refine
    refine = RefineRunner()
    queue = JobQueue(store, no_stt, refine_runner=refine, refine_settings=refine_on())
    assert (store.get(SID).state, store.get(SID).phase) == ("processing", "refine")  # not re-queued
    queue.tick(NOW)
    assert refine.modes == ["refine"]
    assert store.get(SID).state == "done"


def test_start_resumes_refine_in_its_lane(store):
    make_session(store, SID)
    write_transcript(store, SID)
    refine = RefineRunner()
    queue = JobQueue(store, no_stt, refine_runner=refine, refine_settings=refine_on(), interval_s=0.01)
    store.set_state(SID, "processing", phase="refine")
    queue.start()
    try:
        wait_for(lambda: store.get(SID).state == "done")
    finally:
        queue.stop()
    assert refine.modes == ["refine"]


def test_refine_turned_off_while_waiting_writes_the_outputs_as_the_pipeline_does(store):
    make_session(store, SID)
    write_transcript(store, SID)
    (store.root / SID / "refine.pending").write_text("", encoding="utf-8")
    store.set_state(SID, "processing", phase="refine")
    seen = []

    def pipeline(session_dir):  # reuses transcript.json (refine None): no «without AI» line
        seen.append((session_dir / "outputs.failed").exists())
        return RunResult(ok=True, outputs=["x.md"])

    refine = RefineRunner()
    JobQueue(store, pipeline, refine_runner=refine, refine_settings=refine_on(enabled=False)).tick(NOW)
    assert refine.calls == [] and seen == [True]
    info = store.get(SID)
    assert (info.state, info.outputs, info.refine) == ("done", ["x.md"], None)


def test_refine_turned_back_on_before_the_lane_ran_refines_after_all(store):
    make_session(store, SID)
    write_transcript(store, SID)
    (store.root / SID / "refine.pending").write_text("", encoding="utf-8")
    store.set_state(SID, "processing", phase="refine")
    refine = RefineRunner()
    pipeline = Runner(RunResult(ok=True, refine_pending=True))  # the settings changed again meanwhile
    JobQueue(store, pipeline, refine_runner=refine, refine_settings=refine_on(enabled=False)).tick(NOW)
    assert refine.modes == ["refine"] and store.get(SID).state == "done"


def refined_transcript(session_dir, status="refined"):
    summary = {"status": status, "provider": "Claude Code", "model": "haiku", "edits": 2,
               "guarded": 0, "chunks": 1, "chunks_done": 1, "reason": None}  # fmt: skip
    (session_dir / "transcript.json").write_text(
        json.dumps({"language": "en", "refine": summary}), encoding="utf-8"
    )


@pytest.mark.parametrize("marker_written", [True, False])
def test_an_output_failure_after_the_pass_is_not_a_fallback(store, marker_written):
    make_session(store, SID)

    def outputs_fail(session_dir):  # the pass finished, writing the outputs did not
        refined_transcript(session_dir)
        if marker_written:
            (session_dir / "outputs.failed").touch()
        return RunResult(ok=False, error="outputs: disk full")

    refine = RefineRunner({"refine": outputs_fail})
    JobQueue(store, PendingRunner(store), refine_runner=refine, refine_settings=refine_on()).tick(LATER)
    assert refine.modes == ["refine"]  # the refined transcript is not overwritten by plain text
    info = store.get(SID)
    assert (info.state, info.error) == ("failed", "outputs: disk full")
    session_dir = store.root / SID
    assert (session_dir / "outputs.failed").exists()  # the retry writes the refined text
    assert json.loads((session_dir / "transcript.json").read_text())["refine"]["status"] == "refined"


def test_a_kill_during_the_hooks_after_the_pass_keeps_the_refined_outputs(store):
    from pleed import config

    config.save(config.Settings.model_validate({"hooks": {"run_command": ["true"]}}))
    make_session(store, SID)

    def killed_in_hooks(session_dir):  # outputs written, marker removed, then the cap came
        refined_transcript(session_dir, status="partial")
        (session_dir / "outputs.json").write_text(
            json.dumps({"0:markdown": {"path": "/out/a.md"}, "1:json": {"path": "/out/a.json"}}),
            encoding="utf-8",
        )
        (session_dir / "refine.pending").unlink()
        return RunResult(ok=False, error="timeout")

    refine = RefineRunner({"refine": killed_in_hooks})
    JobQueue(store, PendingRunner(store), refine_runner=refine, refine_settings=refine_on()).tick(LATER)
    assert refine.modes == ["refine"]
    info = store.get(SID)
    assert (info.state, info.outputs, info.phase) == ("done", ["/out/a.md", "/out/a.json"], None)
    assert info.refine["status"] == "partial" and info.refine["edits"] == 2
    assert [(e.hook, e.error) for e in info.hook_errors] == [("run_command", "timeout")]
    assert json.loads((store.root / SID / "hooks.failed").read_text()) == ["run_command"]


@pytest.mark.parametrize("status", ["refined", "partial", "fallback", "reverted"])
def test_a_missing_marker_after_a_finished_pass_writes_the_stored_transcript(store, status):
    """refine.run removes the marker right after the outputs: the pass is done, only the outputs and
    hooks are redone, from the stored transcript, without asking the model again."""
    make_session(store, SID)
    refined_transcript(store.root / SID, status=status)
    store.set_state(SID, "processing", phase="refine")
    seen = []
    summary = {"status": status, "edits": 2, "reason": None, "chunks": 1, "chunks_done": 1}

    def pipeline(session_dir):
        seen.append((session_dir / "outputs.failed").exists())
        return RunResult(ok=True, outputs=["x.md"], refine=summary)

    refine = RefineRunner()
    JobQueue(store, pipeline, refine_runner=refine, refine_settings=refine_on()).tick(NOW)
    assert refine.calls == [] and seen == [True]
    info = store.get(SID)
    assert (info.state, info.outputs, info.refine) == ("done", ["x.md"], summary)


AFTER_THE_PASS = (
    "import json, os, pathlib, sys, time\n"
    "d = pathlib.Path(sys.argv[1])\n"
    "r = {'status': 'refined', 'provider': 'x', 'model': 'y', 'edits': 2, 'chunks': 1, 'chunks_done': 1}\n"
    "(d / 'transcript.json').write_text(json.dumps({'language': 'en', 'refine': r}))\n"
    "(d / 'outputs.json').write_text(json.dumps({'0:markdown': {'path': '/out/a.md'}}))\n"
    "(d / 'refine.pending').unlink()\n"
    "(d / 'child.pid').write_text(str(os.getpid()))\n"
    "time.sleep(60)  # in the hooks\n"
)


@pytest.mark.skipif(os.name != "posix", reason="process groups are POSIX")
def test_a_shutdown_kill_in_the_hooks_stays_in_the_refine_lane_and_finishes_without_the_model(store):
    make_session(store, SID)
    pid_file = store.root / SID / "child.pid"
    llm_calls = []

    def refine_in_hooks(session_dir, mode, reason=None, *, timeout):
        llm_calls.append(mode)
        return refine_runner(
            session_dir, mode, reason, timeout=timeout, argv=[sys.executable, "-c", AFTER_THE_PASS]
        )

    queue = JobQueue(
        store, PendingRunner(store), refine_runner=refine_in_hooks, refine_settings=refine_on(),
        clock=lambda: LATER, interval_s=0.01,
    )  # fmt: skip
    queue.start()
    pid = None
    try:
        wait_for(lambda: pid_file.exists() and pid_file.read_text())
        pid = int(pid_file.read_text())
        queue.stop(grace_s=0.2)
    finally:
        if pid is not None:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
    info = store.get(SID)
    assert (info.state, info.phase, info.hook_errors) == ("processing", "refine", [])  # binding item 7
    assert not (store.root / SID / "hooks.failed").exists()

    finished = RunResult(ok=True, outputs=["/out/a.md"], refine={"status": "refined", "edits": 2})
    pipeline = Runner(finished)
    refine = RefineRunner()
    JobQueue(store, pipeline, refine_runner=refine, refine_settings=refine_on()).tick(LATER)
    assert refine.calls == [] and llm_calls == ["refine"]  # no second pass
    assert len(pipeline.calls) == 1
    info = store.get(SID)
    assert (info.state, info.phase, info.outputs) == ("done", None, ["/out/a.md"])


def test_late_data_during_stt_skips_the_refine_and_runs_again(store):
    make_session(store, SID)
    pending = PendingRunner(store)

    def stt(session_dir):
        store.append_events(SID, [{"type": "title", "t": T0 + 1, "title": "Later"}], now_ms=NOW)
        return pending(session_dir)

    def refine(*a, **kw):
        raise AssertionError("an outdated transcript is not refined")

    JobQueue(store, stt, refine_runner=refine, refine_settings=refine_on()).tick(LATER)
    info = store.get(SID)
    assert (info.state, info.stale, info.phase) == ("ended", False, None)
    assert not (store.root / SID / "refine.pending").exists()


def done_with_transcript(store, sid=SID, language="en"):
    make_session(store, sid)
    JobQueue(store, Runner(), refine_runner=RefineRunner(), refine_settings=refine_on(enabled=False)).tick(
        LATER
    )
    write_transcript(store, sid, language)
    assert store.get(sid).state == "done"


def test_refine_again_revert_without_audio(store):
    done_with_transcript(store)
    shutil.rmtree(store.root / SID / "streams")  # retention removed the audio
    refine = RefineRunner({"revert": plain_result(None)})
    queue = JobQueue(store, no_stt, refine_runner=refine, refine_settings=refine_on())
    queue.refine_again(SID, "revert")
    info = store.get(SID)
    assert (info.state, info.phase, info.done_at) == ("processing", "refine", None)
    queue.tick(LATER)
    assert [c[1] for c in refine.calls] == ["revert"]
    assert store.get(SID).state == "done"


def test_refine_again_mode_survives_a_restart(store):
    done_with_transcript(store)
    JobQueue(store, no_stt, refine_runner=RefineRunner(), refine_settings=refine_on()).refine_again(
        SID, "revert"
    )
    refine = RefineRunner()
    JobQueue(store, no_stt, refine_runner=refine, refine_settings=refine_on()).tick(LATER)
    assert refine.modes == ["revert"]


def test_refine_again_refine_runs_even_with_refine_turned_off(store):
    done_with_transcript(store)
    refine = RefineRunner()
    queue = JobQueue(store, no_stt, refine_runner=refine, refine_settings=refine_on(enabled=False))
    queue.refine_again(SID, "refine")
    queue.tick(LATER)
    assert refine.modes == ["refine"]


@pytest.mark.parametrize("state", ["recording", "ended", "queued", "processing", "failed"])
def test_refine_again_refused_while_processing(store, state):
    done_with_transcript(store)
    queue = JobQueue(store, no_stt, refine_runner=RefineRunner(), refine_settings=refine_on())
    store.set_state(SID, state)
    with pytest.raises(NotRetryable):
        queue.refine_again(SID, "refine")
    assert store.get(SID).state == state


def test_refine_again_refused_without_a_transcript(store):
    done_with_transcript(store)
    (store.root / SID / "transcript.json").unlink()
    queue = JobQueue(store, no_stt, refine_runner=RefineRunner(), refine_settings=refine_on())
    with pytest.raises(NotRetryable, match="transcript"):
        queue.refine_again(SID, "revert")
    assert not (store.root / SID / "refine.pending").exists()


def test_refine_again_refused_for_an_excluded_call(store):
    make_session(store, SID)
    JobQueue(store, Runner(RunResult(ok=True, excluded=True))).tick(LATER)
    with pytest.raises(NotRetryable, match="excluded"):
        JobQueue(store, no_stt).refine_again(SID, "refine")


@pytest.mark.parametrize("mode", ["louder", "plain"])  # plain is the lane's own, always with a reason
def test_refine_again_refuses_an_unknown_mode(store, mode):
    done_with_transcript(store)
    with pytest.raises(ValueError):
        JobQueue(store, no_stt).refine_again(SID, mode)
    assert store.get(SID).state == "done"


def test_retry_full_reprocess_drops_the_refine_files(store):
    done_with_transcript(store)
    for name in ("refine.pending", "refine.partial.jsonl"):
        (store.root / SID / name).write_text("x", encoding="utf-8")
    JobQueue(store, Runner()).retry(SID)
    assert not (store.root / SID / "refine.pending").exists()
    assert not (store.root / SID / "refine.partial.jsonl").exists()
    assert store.get(SID).refine is None


@pytest.mark.skipif(os.name != "posix", reason="process groups are POSIX")
def test_stop_kills_a_running_refine_and_the_next_start_resumes_it(store):
    make_session(store, SID)
    pid_file = store.root / SID / "child.pid"

    def sleeping_refine(session_dir, mode, reason=None, *, timeout):
        return refine_runner(session_dir, mode, reason, timeout=timeout, argv=[sys.executable, "-c", SLEEPER])

    queue = JobQueue(
        store, PendingRunner(store), refine_runner=sleeping_refine, refine_settings=refine_on(),
        clock=lambda: LATER, interval_s=0.01,
    )  # fmt: skip
    queue.start()
    pids = []
    try:
        wait_for(lambda: pid_file.exists() and pid_file.read_text())
        pids = [int(p) for p in pid_file.read_text().split()]
        queue.stop(grace_s=0.2)
    finally:
        for pid in pids:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
    assert all(pid_gone(pid) for pid in pids)
    info = store.get(SID)
    assert (info.state, info.phase, info.error) == ("processing", "refine", None)  # no fallback ran
    refine = RefineRunner()
    JobQueue(store, no_stt, refine_runner=refine, refine_settings=refine_on()).tick(LATER)
    assert refine.modes == ["refine"]


def test_subprocess_runner_reports_refine_pending_and_the_refine_summary(tmp_path):
    pending = run(tmp_path, 'print(\'{"outputs": [], "error": null, "refine": "pending"}\')')
    assert pending.ok and pending.refine_pending and pending.refine is None
    code = (
        "import json; print(json.dumps({'outputs': ['a.md'], 'error': None, 'refine': "
        "{'status': 'partial', 'edits': 4, 'reason': 'time limit', 'chunks': 9, 'chunks_done': 3, 'x': 1}}))"
    )
    done = run(tmp_path, code)
    assert done.ok and not done.refine_pending
    assert done.refine == {
        "status": "partial",
        "edits": 4,
        "reason": "time limit",
        "chunks": 9,
        "chunks_done": 3,
    }


def test_refine_runner_passes_the_mode_and_reason_after_the_session_dir(tmp_path):
    code = "import json, sys; print(json.dumps({'outputs': sys.argv[1:], 'error': None}))"
    result = refine_runner(tmp_path, "plain", "-AI error", timeout=30, argv=[sys.executable, "-c", code])
    assert result.outputs == [str(tmp_path), "--mode=plain", "--reason=-AI error"]


def test_a_failed_refine_keeps_its_own_log_after_the_fallback(tmp_path):
    code = "import sys; sys.stderr.write('provider said no'); sys.exit(1)"
    failed = refine_runner(tmp_path, "refine", timeout=30, argv=[sys.executable, "-c", code])
    assert not failed.ok and "refine.log" in failed.error
    ok = 'print(\'{"outputs": [], "error": null}\')'
    assert refine_runner(tmp_path, "plain", "AI error", timeout=30, argv=[sys.executable, "-c", ok]).ok
    assert "provider said no" in (tmp_path / "refine.log").read_text()


def test_a_pass_that_fell_back_keeps_why_in_the_refine_log(tmp_path):
    # The pass itself succeeds (outputs written, status fallback or partial): the provider's own words
    # for what went wrong exist only on its stderr, and «подробности в журнале» must find them.
    for status in ("fallback", "partial"):
        result_line = json.dumps({"outputs": [], "error": None, "refine": {"status": status, "reason": "x"}})
        code = f"import sys; sys.stderr.write('Claude Code is not logged in'); print({result_line!r})"
        result = refine_runner(tmp_path, "refine", timeout=30, argv=[sys.executable, "-c", code])
        assert result.ok and result.refine["status"] == status
        assert "not logged in" in (tmp_path / "refine.log").read_text()
    refined = json.dumps({"outputs": [], "error": None, "refine": {"status": "refined"}})
    code = f"import sys; sys.stderr.write('chatter'); print({refined!r})"
    assert refine_runner(tmp_path, "refine", timeout=30, argv=[sys.executable, "-c", code]).ok
    assert not (tmp_path / "refine.log").exists()  # a full pass has nothing to explain: the old log goes


# A refine child whose provider program hangs: the provider leads a session of its own (POSIX), out of
# reach of the refine process's group kill, so only its pid file lets the queue reach it.
PROVIDER_SLEEPER = (
    "import os, sys\n"
    "from pleed.refine.providers import CommandProvider\n"
    "sleeper = (\"import os, sys, time; \"\n"
    "    \"open(os.path.join(sys.argv[1], 'provider.pid'), 'w').write(str(os.getpid())); time.sleep(60)\")\n"
    "CommandProvider([sys.executable, '-c', sleeper, sys.argv[1]]).complete('prompt', 60)\n"
)


def _provider_pid(session_dir):
    path = session_dir / "provider.pid"
    wait_for(lambda: path.exists() and path.read_text())
    return int(path.read_text())


@pytest.mark.skipif(os.name != "posix", reason="process groups are POSIX")
def test_a_refine_killed_at_its_cap_takes_the_provider_program_with_it(tmp_path):
    argv = [sys.executable, "-c", PROVIDER_SLEEPER]
    result = {}
    worker = threading.Thread(
        target=lambda: result.update(r=refine_runner(tmp_path, "refine", timeout=3, argv=argv))
    )
    worker.start()
    pid = _provider_pid(tmp_path)
    try:
        worker.join(30)
        assert result["r"].error == "timeout"
        wait_for(lambda: pid_gone(pid))
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)
    assert not (tmp_path / "refine-provider.pid").exists()


@pytest.mark.skipif(os.name != "posix", reason="process groups are POSIX")
def test_stop_kills_the_provider_program_of_a_running_refine(store):
    make_session(store, SID)

    def hanging_refine(session_dir, mode, reason=None, *, timeout):
        return refine_runner(
            session_dir, mode, reason, timeout=timeout, argv=[sys.executable, "-c", PROVIDER_SLEEPER]
        )

    queue = JobQueue(
        store, PendingRunner(store), refine_runner=hanging_refine, refine_settings=refine_on(),
        clock=lambda: LATER, interval_s=0.01,
    )  # fmt: skip
    queue.start()
    pid = None
    try:
        pid = _provider_pid(store.root / SID)
        queue.stop(grace_s=0.2)
        wait_for(lambda: pid_gone(pid))
    finally:
        queue.stop(grace_s=0)
        if pid is not None:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)


def test_the_queue_names_the_provider_pid_file_the_way_the_providers_read_it():
    from pleed import queue as queue_module
    from pleed.refine import providers

    assert queue_module._PROVIDER_PID_ENV == providers.PID_FILE_ENV


def test_hook_budget_counts_only_the_configured_hooks():
    assert hook_budget_s(Hooks()) == 0
    assert hook_budget_s(Hooks(run_command=["notify"], run_timeout_s=900)) == 900
    webhook = hook_budget_s(Hooks(webhook_url="https://example.com/hook"))
    assert webhook >= 3 * 15 + 2 + 8  # three attempts of 15 s and the waits between them
    both = Hooks(run_command=["notify"], run_timeout_s=900, webhook_url="https://example.com/hook")
    assert hook_budget_s(both) == 900 + webhook


def test_the_refine_process_gets_the_hooks_time_on_top_of_its_cap(store):
    # A slow run-command (an LLM summary, say) must not be killed as «timeout» because the pass used its cap.
    config.save(config.Settings(hooks=Hooks(run_command=["notify"], run_timeout_s=1000)))
    make_session(store, SID)
    refine = RefineRunner()
    queue = JobQueue(store, PendingRunner(store), refine_runner=refine, refine_settings=refine_on(600))
    queue.tick(LATER)
    assert [c[3] for c in refine.calls] == [600 + REFINE_GRACE_S + 1000]


def test_refine_again_refuses_a_session_that_got_new_data(store):
    # Late data: it is transcribed again next (``_requeue_stale`` drops the markers), so an undo or a
    # refine on the old text is pointless and its marker could be lost to that requeue.
    done_with_transcript(store)
    assert store.set_state(SID, "done", expect="done", stale=True)
    queue = JobQueue(store, no_stt, refine_runner=RefineRunner(), refine_settings=refine_on())
    with pytest.raises(NotRetryable, match="new data"):
        queue.refine_again(SID, "revert")
    assert not (store.root / SID / "refine.pending").exists()


def test_concurrent_refine_again_requests_keep_the_first_ones_marker(store):
    done_with_transcript(store)
    queue = JobQueue(store, no_stt, refine_runner=RefineRunner(), refine_settings=refine_on())
    real_set_state = store.set_state
    entered, release = threading.Event(), threading.Event()

    def slow_first_move(sid, state, **kwargs):
        if kwargs.get("phase") == "refine" and not entered.is_set():
            entered.set()
            release.wait(5)
        return real_set_state(sid, state, **kwargs)

    store.set_state = slow_first_move
    errors = []

    def ask(mode):
        try:
            queue.refine_again(SID, mode)
        except NotRetryable as exc:
            errors.append((mode, str(exc)))

    first = threading.Thread(target=ask, args=("refine",))
    first.start()
    assert entered.wait(5)
    second = threading.Thread(target=ask, args=("revert",))
    second.start()
    second.join(0.3)  # without a lock it would overwrite the marker and win the move meanwhile
    release.set()
    first.join(5)
    second.join(5)
    assert [mode for mode, _ in errors] == ["revert"]
    assert (store.root / SID / "refine.pending").read_text(encoding="utf-8") == "refine"
    assert store.get(SID).phase == "refine"


def test_a_refine_whose_result_cannot_be_stored_is_not_run_again_and_again(store):
    # The outputs and the hooks ran; while the store cannot record that, a redispatch every tick would
    # run the hooks every few seconds. It waits for the next start instead.
    make_session(store, SID)
    refine = RefineRunner()
    queue = JobQueue(store, PendingRunner(store), refine_runner=refine, refine_settings=refine_on())
    real_set_state = store.set_state

    def broken_done(sid, state, **kwargs):
        if state == "done":
            raise OSError("disk full")
        return real_set_state(sid, state, **kwargs)

    store.set_state = broken_done
    for k in range(3):
        queue.tick(LATER + k)
    assert refine.modes == ["refine"]
    store.set_state = real_set_state
    JobQueue(store, no_stt, refine_runner=refine, refine_settings=refine_on()).tick(LATER + 10)  # restart
    assert refine.modes == ["refine", "refine"]
    assert store.get(SID).state == "done"
