"""Pipeline runner: one stored session -> speaker-attributed transcript.

decode -> speaker timeline -> voice activity per speaker -> bleed filter on the mic ->
utterances -> engine -> clean-up -> calendar event (local cache only) -> transcript.
Attribution is structural: a speaker is whatever the timeline says (a stream of their own, or
the platform's activity signal on a shared lane), never a voice; a calendar names the call, never
a speaker (its invitees are listed apart). Lane speech the signal names nobody for is kept as
``unattributed`` (``pleed.pipeline.unnamed``), and ``coverage`` is measured against all the speech heard.

Segment times are milliseconds since ``Transcript.started_at`` (client clock).

Run as ``python -m pleed.pipeline.run <session_dir>``: writes ``transcript.json`` (internal)
into the session directory, then every configured output (Markdown, JSON, SRT, VTT, TXT;
``outputs.json`` there remembers which files, so a re-run overwrites them) and prints one last stdout line,
``{"outputs": [...user-written files...], "error": null, "hook_errors": [...]}`` (failed hooks never fail
the run; or ``{"outputs": [], "error": "..."}`` and exit status 1). Logging goes to stderr. A transcript
that has been through the refine pass adds ``"refine": {status, edits, reason, chunks, chunks_done}``.

With ``refine.enabled`` the run stops after ``transcript.json``: it writes the ``refine.pending`` marker,
no output and no hook, and prints ``{"outputs": [], "error": null, "refine": "pending"}``; the queue's
refine lane (``pleed.refine.run``) writes the outputs and runs the hooks once, from the final text.

A call whose title or meeting code matches ``recording.exclude`` (the extension's rule, see
``pleed.exclude``) is dropped before anything is decoded: an ``excluded`` marker file is written
(the store drops late data from then on), then every file of the session but ``session.json`` and the
marker is deleted (audio, events, logs); no output is written, no hook runs, and the result line is
``{"outputs": [], "error": null, "hook_errors": [], "excluded": true}``; ``run_session`` and
``run_session_with_hooks`` raise :class:`SessionExcluded`.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sys
from collections import Counter, defaultdict
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np

from pleed import _fs, config, engines, hooks, outputs
from pleed.config import Settings
from pleed.engines.base import (
    AllEnginesFailed,
    Engine,
    NoEngineAvailable,
    PermanentEngineError,
    Progress,
)
from pleed.exclude import is_excluded
from pleed.model import RefineInfo, Transcript
from pleed.pipeline import meeting_info, timeline, unnamed, vad
from pleed.pipeline.assemble import (
    SR,
    Piece,
    Span,
    Utterance,
    build_speakers,
    group,
    is_resolved,
    segments_of,
)
from pleed.pipeline.decode import DecodeError, StreamAudio, open_stream
from pleed.pipeline.echo import is_bleed
from pleed.store import EXCLUDED_MARKER, REFINE_PENDING, purge_session_files

__all__ = [
    "RefinePending",
    "SessionExcluded",
    "main",
    "mark_incomplete",
    "process",
    "record_hook_results",
    "refine_summary",
    "run_session",
    "run_session_with_hooks",
    "write_outputs",
    "write_transcript",
]

log = logging.getLogger("pleed.pipeline")

TRANSCRIPT_FILENAME = "transcript.json"
OUTPUTS_MANIFEST = "outputs.json"
OUTPUTS_FAILED = "outputs.failed"  # marker: transcript.json is good, the outputs were not written


_NOBODY = timeline.Participant("", None, False, "unresolved")


class SessionExcluded(Exception):
    """The call is on the exclude list: its audio was deleted and nothing is written."""


class RefinePending(Exception):
    """Refine is on and the transcript has not been through it: ``transcript.json`` and the
    ``refine.pending`` marker are written, no output and no hook (they are written once, from the
    final text, by the queue's refine lane)."""


def process(session_dir: Path, settings: Settings, events: list[dict[str, Any]] | None = None) -> Transcript:
    """Transcribe the session stored in ``session_dir`` (``events``: its events, when already read)."""
    session_dir = Path(session_dir)
    if not session_dir.is_dir():
        raise FileNotFoundError(f"no session directory {session_dir.name!r}")
    if events is None:
        events = timeline.load_events(session_dir)
    meta = _meta(events)
    # The platform's own engine list, when it has one. Fail fast on a broken engine setting.
    chain = _Chain(engines.resolve_chain(settings, meta["platform"]))

    opened, ends, problems = _open_streams(session_dir, timeline.build(events).streams)
    tl = timeline.build(events, stream_end_ms=ends)
    far = [a for key, a in opened.items() if tl.streams[key].kind != "mic"]

    per_speaker: dict[str, list[Piece]] = defaultdict(list)
    echo_dropped = 0.0
    for pid, intervals in tl.intervals.items():
        for stream, w0, w1 in intervals:
            audio = opened.get(stream)
            if audio is None:
                continue
            is_mic = stream in tl.streams and tl.streams[stream].kind == "mic"
            for r0, r1, span in _speech(audio, w0, w1):
                # The cuts are read for this check only: nothing of the call is kept in memory.
                if is_mic and is_bleed(span.read(), [f.cut(r0, r1) for f in far]):
                    echo_dropped += (r1 - r0) / 1000
                    continue
                per_speaker[pid].append((r0, r1, span))
    utts = [u for pid, pieces in per_speaker.items() for u in group(pieces, pid)]
    scraps_s = 0.0
    for stream, stretches in tl.unnamed.items():
        if stream in opened:
            found = unnamed.find(opened[stream], stretches)
            utts += found.utterances
            scraps_s += found.scraps_s
    utts.sort(key=lambda u: (u.w0, u.w1))

    language = settings.general.language.strip() or "auto"
    stt_language = None if language.lower() == "auto" else language
    second = _second_run(settings, chain)
    stt_errors = _transcribe(chain, utts, stt_language, second)
    if utts and stt_errors == len(utts):  # nothing was transcribed: a failed job, not an empty transcript
        raise AllEnginesFailed(chain.failure_summary())

    # A stream_added without a usable recorder_start must not drag the origin to the epoch.
    starts = [s.recorder_start for s in tl.streams.values() if s.recorder_start > 0]
    origin = min([meta["started_at"], *starts])
    origin = 0.0 if origin == float("inf") else origin  # no start event and no stream
    main_name = (chain.used or chain.chain[0]).info.name
    # A main chain that fell back onto the second engine's own name has no second opinion left.
    engines_pair = (main_name, second.name) if second and second.name != main_name else None
    pairs, dropped = segments_of(
        utts,
        origin,
        stt_language,
        keep_reactions=settings.transcription.keep_reactions,
        engines=engines_pair,
    )
    segments = [seg for seg, _ in pairs]
    own_name = settings.general.own_name.strip()
    speakers = build_speakers(segments, tl.participants, own_name=own_name, language=language)

    speech: dict[str, float] = defaultdict(float)
    for seg, seconds in pairs:
        speech[seg.speaker_id] += seconds
    total = sum(speech.values()) + scraps_s  # everything heard, transcribed or not
    resolved = sum(s for pid, s in speech.items() if is_resolved(tl.participants.get(pid)))

    stats: dict[str, Any] = {
        "speech_s": {pid: round(s, 1) for pid, s in speech.items()},
        "echo_dropped_s": round(echo_dropped, 1),
        "utterances": len(utts),
        "hallucinations_dropped": dropped["hallucinations"],
        "reactions_dropped": dropped["reactions"],
    }
    # Mixed-lane speech the signal named several people (or nobody) for: reported apart, and it
    # counts as unresolved in the coverage above.
    overlap_s = sum(s for pid, s in speech.items() if tl.participants.get(pid, _NOBODY).members)
    if overlap_s:
        stats["overlap_s"] = round(overlap_s, 1)
    if speech.get(timeline.UNATTRIBUTED_ID):
        stats["unattributed_s"] = round(speech[timeline.UNATTRIBUTED_ID], 1)
    if round(scraps_s, 1):
        stats["unattributed_dropped_s"] = round(scraps_s, 1)
    if tl.gaps:  # [from, to] in ms since the start, like the segments
        stats["recording_gaps"] = [[round(a - origin), round(b - origin)] for a, b in tl.gaps]
    stored = _session_flags(session_dir)
    incomplete = bool(problems["errors"] or problems["warnings"] or stored["incomplete"] or tl.gaps)
    if stored["incomplete"] and tl.end_ms > 0:  # no end ever came: the call may have gone on
        stats["cut_off_ms"] = round(tl.end_ms - origin)
    if stored["lost_audio"]:
        stats["lost_audio"] = True
        incomplete = True
    if problems["errors"]:
        stats["decode_errors"] = problems["errors"]
    if problems["warnings"]:
        stats["decode_warnings"] = problems["warnings"]
    if stt_errors:
        stats["stt_errors"] = stt_errors
        incomplete = True
    if chain.error_samples:
        stats["stt_error_samples"] = chain.error_samples
    if chain.fallbacks:
        stats["engine_fallbacks"] = chain.fallbacks
    if second and second.errors:
        stats["second_errors"] = second.errors
    if second and second.unusable:
        stats["second_engine_unusable"] = second.unusable

    ended_at = int(tl.end_ms) if tl.end_ms > 0 else None
    # The calendar names the call when one of its events matches (cache only, never the network).
    call = {
        "meeting_code": meta["meeting_code"],
        "platform": meta["platform"],
        "started_at": origin,
        "ended_at": ended_at,
    }
    calendar = meeting_info.lookup(session_dir, call, settings)

    used = chain.used
    return Transcript(
        session_id=meta["session_id"] or session_dir.name,
        platform=meta["platform"],
        title=(calendar.event_title if calendar else "") or meta["title"],
        meeting_code=meta["meeting_code"],
        started_at=int(origin),
        ended_at=ended_at,
        incomplete=incomplete,
        language=stt_language,
        engine=used.info.name if used else "",
        model=str(getattr(used, "model", "") or ""),
        second_engine=second.name if second and engines_pair and second.chain.done else "",
        speakers=speakers,
        segments=segments,
        coverage=round(resolved / total, 4) if total else 0.0,
        stats=stats,
        calendar=calendar,
    )


def _open_streams(
    session_dir: Path, streams: dict[str, timeline.StreamInfo]
) -> tuple[dict[str, StreamAudio], dict[str, float], dict[str, list[dict[str, str]]]]:
    """Open every stream; one that cannot be decoded is skipped and reported, one that decoded
    partly is kept and reported."""
    opened: dict[str, StreamAudio] = {}
    ends: dict[str, float] = {}
    problems: dict[str, list[dict[str, str]]] = {"errors": [], "warnings": []}
    for key, info in streams.items():
        if info.recorder_start <= 0:  # no time to place its audio on the call's clock
            problems["errors"].append({"stream": key, "reason": "no recorder_start"})
            continue
        try:
            audio = open_stream(session_dir, key, start_ms=info.recorder_start)
            ends[key] = audio.end_wall  # decodes the stream
            warning = audio.decode_warning
        except DecodeError as exc:
            log.warning("skipping stream %s: %s", key, exc.reason)
            problems["errors"].append({"stream": key, "reason": exc.reason})
            continue
        opened[key] = audio
        if warning:
            problems["warnings"].append({"stream": key, "warning": warning})
    return opened, ends, problems


def _blocks(audio: StreamAudio, a: int, b: int) -> Iterator[np.ndarray]:
    for i in range(a, b, vad.BLOCK_SAMPLES):
        yield audio.samples(i, min(i + vad.BLOCK_SAMPLES, b))


def _speech(audio: StreamAudio, w0: float, w1: float) -> list[Piece]:
    """Speech regions of ``audio`` between two wall-clock times: (w0, w1, span) each; the span
    refers to the stream's audio, which is read later, one utterance at a time."""
    a, b = audio.index(w0), audio.index(w1)
    if b <= a:
        return []
    out = []
    for i0, i1 in vad.speech_regions_blocks(_blocks(audio, a, b)):
        out.append((audio.wall((a + i0) / SR), audio.wall((a + i1) / SR), Span(audio, a + i0, a + i1)))
    return out


def _log_progress(name: str) -> Progress:
    def report(done: int | None, total: int | None, message: str) -> None:
        percent = f" {done * 100 // total}%" if done is not None and total else ""
        log.info("preparing %s: %s%s", name, message, percent)

    return report


MAX_CONSECUTIVE_FAILURES = 3  # an engine that fails this many utterances in a row is dropped
ERROR_SAMPLE_CHARS = 300


class _Chain:
    """The configured engines, tried in order. Engines are checked and prepared on first use.

    An engine that raises :class:`PermanentEngineError`, or fails three utterances in a row,
    is dead for the rest of the run; an utterance one engine fails on goes to the next one.
    """

    def __init__(self, chain: list[Engine]) -> None:
        self.chain = chain
        self._ready_state: dict[int, bool] = {}
        self._dead: set[int] = set()
        self._failures: dict[int, int] = defaultdict(int)  # consecutive, per engine
        self._reasons: list[str] = []
        self._primary: int | None = None  # first usable engine: the one that should do the work
        self.done: Counter[int] = Counter()  # utterances transcribed, per engine
        self.fallbacks = 0
        self.error_samples: dict[str, str] = {}  # first error message per engine

    @property
    def used(self) -> Engine | None:
        """The engine that transcribed the most utterances."""
        return self.chain[self.done.most_common(1)[0][0]] if self.done else None

    def failure_summary(self) -> str:
        """Why the chain gave nothing: engines that were not usable, then the first error of each
        engine that failed on an utterance."""
        reasons = list(self._reasons)
        reasons += [f"{name}: {sample}" for name, sample in self.error_samples.items()]
        return "all engines failed: " + "; ".join(reasons or ["no engine produced text"])

    def _ready(self, index: int, language: str | None) -> bool:
        """Whether engine ``index`` can take this call. ``language`` is the same for the whole run, so
        the answer is kept; an engine may decline a language (``language_reason``, optional) before
        anything is downloaded or loaded for it."""
        if index not in self._ready_state:
            engine = self.chain[index]
            name = engine.info.name
            ok, why = engine.available()
            declined = getattr(engine, "language_reason", None)
            if ok and callable(declined) and (reason := declined(language)):
                ok, why = False, reason
            if ok:
                try:
                    engine.prepare(_log_progress(name))
                except Exception as exc:
                    ok, why = False, f"cannot prepare: {exc}"
            if not ok:
                log.warning("engine %s is not usable: %s", name, why)
                self._reasons.append(f"{name}: {why}")
            self._ready_state[index] = ok
        return self._ready_state[index]

    def _fail(self, index: int, exc: Exception) -> None:
        name = self.chain[index].info.name
        log.warning("engine %s failed on an utterance: %s", name, exc)
        log.debug("engine %s traceback", name, exc_info=exc)
        self.error_samples.setdefault(name, str(exc)[:ERROR_SAMPLE_CHARS] or type(exc).__name__)
        self._failures[index] += 1
        if isinstance(exc, PermanentEngineError) or self._failures[index] >= MAX_CONSECUTIVE_FAILURES:
            log.warning("engine %s is dropped for this run", name)
            self._dead.add(index)

    def transcribe(self, audio: np.ndarray, language: str | None) -> str:
        last: Exception | None = None
        for index, engine in enumerate(self.chain):
            if index in self._dead or not self._ready(index, language):
                continue
            if self._primary is None:
                self._primary = index
            try:
                text = engine.transcribe(audio, language)
            except Exception as exc:
                self._fail(index, exc)
                last = exc
                continue
            self._failures[index] = 0
            self.done[index] += 1
            if index != self._primary:
                self.fallbacks += 1
            return text
        if self._primary is None:  # no engine was ever usable
            raise NoEngineAvailable("no transcription engine usable: " + "; ".join(self._reasons))
        raise last or RuntimeError("every engine of the chain has failed")


class _Second:
    """The second recognition engine of a run (``refine.second_engine``): its own one-engine
    chain, whose failures are counted and never raised, a session does not fail on a spare opinion."""

    def __init__(self, engine: Engine) -> None:
        self.name = engine.info.name
        self.chain = _Chain([engine])
        self.errors = 0  # utterances it failed on
        self.unusable = ""  # why it could not be used at all (reported once, then it is not asked again)

    def transcribe(self, audio: np.ndarray, language: str | None) -> str:
        if self.unusable:
            return ""
        try:
            return self.chain.transcribe(audio, language).strip()
        except NoEngineAvailable as exc:
            self.unusable = str(exc)
        except Exception:
            self.errors += 1
        return ""


def _second_run(settings: Settings, chain: _Chain) -> _Second | None:
    """The second engine, when ``refine.second_engine`` names one that is not the engine the main
    chain starts with. It runs whether or not the refine pass is on: the pass can be turned on
    later for a transcript that already holds both hypotheses."""
    configured = (settings.refine.second_engine or "").strip()
    if not configured:
        return None
    name = engines.auto_engine() if configured == "auto" else configured
    if name == chain.chain[0].info.name:
        return None
    cls = engines.registry.get(name)
    if cls is None:
        log.warning("skipping second engine %s: not installed (no engine of that name is registered)", name)
        return None
    return _Second(cls(settings.transcription.options.get(name, {})))


def _transcribe(
    chain: _Chain, utts: list[Utterance], language: str | None, second: _Second | None = None
) -> int:
    """Fill in ``text`` (and ``second``) of every utterance; returns how many the main chain could
    not transcribe. Each utterance's audio is read once, just before the engines get it, and
    dropped right after."""
    errors = 0
    for u in utts:
        audio = u.read()
        try:
            u.text = chain.transcribe(audio, language).strip()
        except NoEngineAvailable:
            raise
        except Exception:
            errors += 1
        if second:
            u.second = second.transcribe(audio, language)
    return errors


def _session_flags(session_dir: Path) -> dict[str, bool]:
    """``incomplete`` (no ``session_end`` ever came) and ``lost_audio`` (a chunk gap that was never
    filled, or the extension's marker) from the store's ``session.json``; both false when it is
    missing or unreadable."""
    try:
        meta = json.loads((session_dir / "session.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = None
    if not isinstance(meta, dict):
        meta = {}
    return {key: meta.get(key) is True for key in ("incomplete", "lost_audio")}


def _meta(events: list[dict[str, Any]]) -> dict[str, Any]:
    start = next((e for e in events if e.get("type") == "session_start"), {})
    title = str(start.get("title") or "")
    titles = sorted(
        (e for e in events if e.get("type") == "title" and isinstance(e.get("title"), str) and e["title"]),
        key=lambda e: e.get("t") or 0,
    )
    if titles:
        title = titles[-1]["title"]
    # A code learnt after the start (Meet's new-meeting page) comes in a `title` event, as the store,
    # exclude and the calendar lookup already follow (the first one, like the store: never replaced).
    late_codes = [
        e["meeting_code"]
        for e in sorted((e for e in events if e.get("type") == "title"), key=lambda e: e.get("t") or 0)
        if isinstance(e.get("meeting_code"), str) and e["meeting_code"]
    ]
    started = start.get("started_at")
    return {
        "session_id": str(start.get("session") or ""),
        "platform": str(start.get("platform") or "unknown"),
        "meeting_code": str(start.get("meeting_code") or "") or (late_codes[0] if late_codes else ""),
        "title": title,
        "started_at": float(started) if isinstance(started, (int, float)) else float("inf"),
    }


def _reusable_transcript(session_dir: Path) -> Transcript | None:
    """The stored transcript when the last run only failed at writing the outputs or at the hooks.

    Needs the ``outputs.failed`` or ``hooks.failed`` marker and a readable ``transcript.json`` that is
    not older than the session's events or than any file under ``streams/`` (an event or a chunk
    written since then means new material to transcribe). The queue and the store also drop the
    markers when late data arrives; this is the second guard.
    """
    if not ((session_dir / OUTPUTS_FAILED).exists() or (session_dir / hooks.HOOKS_FAILED).exists()):
        return None
    stored = session_dir / TRANSCRIPT_FILENAME
    events = session_dir / "events.jsonl"
    try:
        written = stored.stat().st_mtime
        if events.exists() and written < events.stat().st_mtime:
            return None
        if written < _newest_stream_mtime(session_dir / "streams"):
            return None
        return Transcript.model_validate_json(stored.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _newest_stream_mtime(streams: Path) -> float:
    """Newest modification time of any file under ``streams/`` (parked chunks included); 0 if none."""
    newest = 0.0
    for root, _, names in os.walk(streams):
        for name in names:
            with contextlib.suppress(OSError):
                newest = max(newest, (Path(root) / name).stat().st_mtime)
    return newest


def run_session(session_dir: Path, settings: Settings) -> list[Path]:
    """Transcribe the session (unless a failed-outputs or failed-hooks retry can reuse its
    transcript) and write every configured output; returns the written files. No hooks run here."""
    return _transcribe_and_write(Path(session_dir), settings)[1]


def run_session_with_hooks(
    session_dir: Path, settings: Settings
) -> tuple[list[Path], list[hooks.HookResult]]:
    """``run_session`` followed by the configured hooks (webhook, run-command).

    Hooks never raise and never fail the run: their failures come back as results, and a
    ``hooks.failed`` marker in the session directory makes a retry run only the hooks again.
    Raises :class:`SessionExcluded` (no output, no hook) for a call on the exclude list, and
    :class:`RefinePending` (no output, no hook) when the refine pass has to finish the session.
    """
    _, written, results = _run_with_hooks(Path(session_dir), settings)
    return written, results


def _run_with_hooks(
    session_dir: Path, settings: Settings
) -> tuple[Transcript, list[Path], list[hooks.HookResult]]:
    marker = session_dir / hooks.HOOKS_FAILED
    failed_before = hooks.failed_hooks(marker)
    transcript, written, reused = _transcribe_and_write(session_dir, settings)
    # A run that reused the transcript after failed hooks redoes only those: a webhook that already
    # got `transcript.ready` does not get it twice.
    only = failed_before if reused else None
    results = hooks.run_all(
        transcript, written, settings, pid_file=session_dir / hooks.COMMAND_PID_FILE, only=only
    )
    record_hook_results(session_dir, results)
    return transcript, written, results


def record_hook_results(session_dir: Path, results: list[hooks.HookResult]) -> None:
    """Keep the ``hooks.failed`` marker naming the hooks that failed (a retry runs only those), or
    remove it when none did."""
    marker = Path(session_dir) / hooks.HOOKS_FAILED
    failed = [r.hook for r in results if not r.ok]
    if failed:
        with contextlib.suppress(OSError):
            marker.write_text(json.dumps(failed), encoding="utf-8")
    else:
        marker.unlink(missing_ok=True)


def _exclude_if_listed(session_dir: Path, settings: Settings) -> list[dict[str, Any]] | None:
    """Raise :class:`SessionExcluded` when the session's title or meeting code matches
    ``recording.exclude`` (or a previous run already decided so: the marker file); the calendar event
    the call matches counts as its title too. The decision is
    written down first, then the session's files are deleted. The title and code come from the store's
    ``session.json`` (which follows ``title`` events and a late ``meeting_code``) and from the events.

    Returns the events it had to read (None when it read none), so the run reads them once.
    """
    if (session_dir / EXCLUDED_MARKER).exists():
        _exclude(session_dir)
    patterns = settings.recording.exclude
    if not any(p.strip() for p in patterns):
        return None
    events = timeline.load_events(session_dir)
    meta = _meta(events)
    try:
        stored = json.loads((session_dir / "session.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        stored = None
    if not isinstance(stored, dict):
        stored = {}
    texts = [str(v) for v in (stored.get("title"), stored.get("meeting_code")) if isinstance(v, str)]
    # The calendar's name for the meeting counts too (the page title is often generic): the transcript
    # would be written under it. Cache only, as in ``process``.
    call = {
        "meeting_code": meta["meeting_code"] or stored.get("meeting_code") or "",
        "platform": meta["platform"],
        "started_at": meta["started_at"],
        "ended_at": stored.get("ended_at"),
    }
    found = meeting_info.lookup(session_dir, call, settings)
    if found is not None:
        texts.append(found.event_title)
    if is_excluded(patterns, meta["title"], meta["meeting_code"], *texts):
        _exclude(session_dir)
    return events


def _exclude(session_dir: Path) -> None:
    (session_dir / EXCLUDED_MARKER).touch()  # the store drops late data from this moment on
    purge_session_files(session_dir, keep=("session.json", EXCLUDED_MARKER))
    raise SessionExcluded(session_dir.name)


def _transcribe_and_write(session_dir: Path, settings: Settings) -> tuple[Transcript, list[Path], bool]:
    """``(transcript, written files, whether the stored transcript was reused)``.

    With refine on, a transcript that has not been through the pass (a fresh one, or one reused from
    before refine was turned on) stops here: :class:`RefinePending`. A reused transcript that already
    has its ``refine`` (a retry after the refine lane failed at the outputs or hooks) is written as is.
    """
    session_dir = Path(session_dir)
    events = _exclude_if_listed(session_dir, settings)
    transcript = _reusable_transcript(session_dir)
    reused = transcript is not None
    if transcript is None:
        transcript = process(session_dir, settings, events)
        write_transcript(session_dir, transcript)  # internal artifact, not reported
    pending = session_dir / REFINE_PENDING
    if settings.refine.enabled and transcript.refine is None:
        pending.write_text("", encoding="utf-8")  # empty: the automatic pass (see the store)
        raise RefinePending(session_dir.name)
    written = write_outputs(session_dir, transcript, settings)
    pending.unlink(missing_ok=True)  # the session has its final outputs: nothing waits any more
    return transcript, written, reused


def refine_summary(info: RefineInfo | None) -> dict[str, Any] | None:
    """What the result line (and the session's ``refine``) says about the refine pass."""
    if info is None:
        return None
    return {
        "status": info.status,
        "edits": info.edits,
        "reason": info.reason,
        "chunks": info.chunks,
        "chunks_done": info.chunks_done,
    }


def write_outputs(session_dir: Path, transcript: Transcript, settings: Settings) -> list[Path]:
    """Every configured output of the session (``outputs.json`` remembers them). On a failure the
    ``outputs.failed`` marker is left, so a retry redoes only the outputs from ``transcript.json``,
    not decode/VAD/STT (nor the refine pass); the error is raised."""
    session_dir = Path(session_dir)
    marker = session_dir / OUTPUTS_FAILED
    try:
        written = outputs.write_all(transcript, settings, session_dir / OUTPUTS_MANIFEST)
    except Exception:
        marker.touch()
        raise
    marker.unlink(missing_ok=True)
    return written


def mark_incomplete(session_dir: Path, settings: Settings) -> list[Path]:
    """Data arrived for a processed session after its audio was removed, so it cannot run again:
    flag the stored transcript incomplete (``stats.late_data_dropped``) and rewrite the outputs from
    it. Nothing is transcribed."""
    session_dir = Path(session_dir)
    stored = Transcript.model_validate_json((session_dir / TRANSCRIPT_FILENAME).read_text(encoding="utf-8"))
    transcript = stored.model_copy(
        update={"incomplete": True, "stats": {**stored.stats, "late_data_dropped": True}}
    )
    write_transcript(session_dir, transcript)
    return outputs.write_all(transcript, settings, session_dir / OUTPUTS_MANIFEST)


def write_transcript(session_dir: Path, transcript: Transcript) -> Path:
    """Write ``<session_dir>/transcript.json`` atomically; returns its path."""
    target = Path(session_dir) / TRANSCRIPT_FILENAME
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(transcript.model_dump_json(indent=2), encoding="utf-8")
        _fs.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    return target


@contextlib.contextmanager
def _stdout_to_stderr() -> Iterator[None]:
    """Point file descriptor 1 at stderr for the duration: a library's ``print`` or a child
    process's write must not reach the result line. (Restored on exit.)"""
    sys.stdout.flush()
    saved = os.dup(1)
    os.dup2(2, 1)
    try:
        yield
    finally:
        sys.stdout.flush()
        os.dup2(saved, 1)
        os.close(saved)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    result: dict[str, Any]
    try:
        if len(args) != 1:
            raise SystemExit("usage: python -m pleed.pipeline.run <session_dir>")
        session_dir = Path(args[0]).absolute()
        try:
            with _stdout_to_stderr():
                transcript, written, hook_results = _run_with_hooks(session_dir, config.load())
            result = {
                "outputs": [str(p) for p in written],
                "error": None,
                "hook_errors": hooks.errors_of(hook_results),
            }
            if transcript.refine is not None:  # refine off and never run: the line stays as it was
                result["refine"] = refine_summary(transcript.refine)
        except RefinePending:
            log.info("session %s waits for its refine pass: no outputs yet", session_dir.name)
            result = {"outputs": [], "error": None, "refine": "pending"}
        except SessionExcluded:
            log.info("session %s is on the exclude list: audio deleted, nothing written", session_dir.name)
            result = {"outputs": [], "error": None, "hook_errors": [], "excluded": True}
        status = 0
    except (Exception, SystemExit) as exc:
        log.exception("processing failed")
        result, status = {"outputs": [], "error": str(exc) or type(exc).__name__}, 1
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return status


if __name__ == "__main__":
    sys.exit(main())
