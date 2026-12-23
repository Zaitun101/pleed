"""Speaker timeline: who is audible on which stream, and when, from protocol events.

Attribution is structural, never from a voice:

* a ``mic`` stream is entirely the self participant, a ``participant`` stream entirely the
  participant it names (attribution ``stream``);
* a ``lane`` mixes several people, so the platform's activity signal (the source ids audible
  on it, e.g. Meet CSRCs) cuts it up, and the directory (``sources`` of each entry) names
  the sources (attribution ``signal``);
* a source the directory never mapped becomes participant ``src:<id>``, attribution
  ``unresolved``;
* a lane whose ``stream_added`` carries ``mixed`` is a server mix of several people (Telemost,
  Zoom WASM): ``mixlane.pieces`` cuts it from the speaking signal (lags compensated) and every
  moment of it goes to someone. One named person: attribution ``mixed``; several at once: one
  ``overlap:<pid>+<pid>…`` participant listing them in ``members`` (attribution ``overlap``);
  nobody named: the pseudo-speaker ``unattributed``. The self participant is never a speaker on
  a mixed lane (self is on the mic), and no source is filtered as a helper there.

Rules for plain lanes, ported from the v1 prototype: every activity interval is widened by
250 ms each side (poll lag and playout jitter); when a mapped source is audible on a lane,
unmapped ones on it are platform helper streams and are ignored; a lane carries one speaker at
a time, so the newest arrival closes the previous one; an interval still open at the end of its
join closes there.

A plain lane can carry speech while the platform names nobody for it (Meet sometimes stops stamping a
speaker for a minute). Those stretches are not dropped: ``Timeline.unnamed`` lists, per plain lane, every
moment no interval covers, and the pipeline looks for speech there (``unattributed``, never a guess).

Rejoin: events of the k-th join (``"join": k``, k >= 1) name streams as the client does; the
store keeps their files as ``<stream>~k``, so the timeline uses that name. Directory
mappings are per join (a new page load means new source ids).
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from pleed.model import Attribution
from pleed.pipeline.mixlane import MixSpec, pieces

__all__ = [
    "OVERLAP_PREFIX",
    "PAD_MS",
    "UNATTRIBUTED_ID",
    "Interval",
    "Participant",
    "StreamInfo",
    "Timeline",
    "build",
    "load_events",
    "stream_key",
]

log = logging.getLogger("pleed.timeline")

PAD_MS = 250
MIN_GAP_MS = 10_000  # a page reload takes a few seconds; a longer hole between two joins is lost talk
SELF_FALLBACK_ID = "self"
# Bound of a mixed lane's signal lags; = protocol ``LagMs`` (0..10 s): a lag beyond it is not a lag.
MAX_LAG_MS = 10_000
UNATTRIBUTED_ID = "unattributed"  # lane speech the signal names nobody for
OVERLAP_PREFIX = "overlap:"  # + "+".join(sorted member pids): several people named at once

Interval = tuple[str, float, float]  # (stream, w0_ms, w1_ms)
_RANK: dict[str, int] = {"unresolved": 0, "overlap": 1, "mixed": 2, "signal": 3, "stream": 4}


@dataclass(frozen=True)
class Participant:
    id: str
    name: str | None
    is_self: bool
    attribution: Attribution
    members: tuple[str, ...] = ()  # an overlap speaker: the participants it lists


@dataclass(frozen=True)
class StreamInfo:
    name: str  # stored name: ``<client name>`` or ``<client name>~k``
    kind: str  # lane | participant | mic
    participant: str | None
    recorder_start: float
    join: int
    mixed: MixSpec | None = None  # a lane that mixes several people


@dataclass
class Timeline:
    intervals: dict[str, list[Interval]] = field(default_factory=dict)
    participants: dict[str, Participant] = field(default_factory=dict)
    self_id: str | None = None
    streams: dict[str, StreamInfo] = field(default_factory=dict)
    # plain lane -> the stretches (w0_ms, w1_ms) of its life that no interval covers, in order
    unnamed: dict[str, list[tuple[float, float]]] = field(default_factory=dict)
    # (from_ms, to_ms) where the recording broke off without an end and a later join resumed it
    gaps: list[tuple[float, float]] = field(default_factory=list)
    end_ms: float = 0.0  # last moment of the session (latest join end)


def stream_key(stream: str, join: int) -> str:
    """Stored stream name for the client's ``stream`` in the ``join``-th join."""
    return f"{stream}~{join}" if join else stream


def load_events(session_dir: Path) -> list[dict[str, Any]]:
    """Events of a stored session (``events.jsonl``), skipping unreadable lines."""
    out: list[dict[str, Any]] = []
    path = Path(session_dir) / "events.jsonl"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict):
                out.append(rec)
    return out


def _num(value: Any) -> float | None:
    ok = isinstance(value, (int, float)) and not isinstance(value, bool)
    return float(value) if ok else None


def _join(e: Mapping[str, Any]) -> int:
    j = e.get("join", 0)
    return j if isinstance(j, int) and not isinstance(j, bool) and j > 0 else 0


def _mix_spec(value: Any) -> MixSpec | None:
    """``stream_added.mixed`` as a spec; anything malformed means a plain lane."""
    if not isinstance(value, Mapping) or value.get("signal") not in ("multi", "single"):
        return None
    on, off = _num(value.get("on_lag_ms")), _num(value.get("off_lag_ms"))
    if on is None or off is None or not (0 <= on <= MAX_LAG_MS and 0 <= off <= MAX_LAG_MS):
        return None
    return MixSpec("multi" if value["signal"] == "multi" else "single", on, off)


def _normalize(events: Iterable[Any]) -> list[dict[str, Any]]:
    out = []
    for e in events:
        d = e.model_dump() if isinstance(e, BaseModel) else e
        if isinstance(d, dict) and isinstance(d.get("type"), str):
            out.append(d)
    # Stable: events with the same time keep their arrival order.
    out.sort(key=lambda d: _num(d.get("t")) or 0.0)
    return out


@dataclass
class _Directory:
    names: dict[str, str] = field(default_factory=dict)
    self_ids: list[str] = field(default_factory=list)
    sources: dict[tuple[int, str], str] = field(default_factory=dict)  # (join, source) -> participant

    def absorb(self, e: Mapping[str, Any], join: int) -> None:
        """Upsert: a later entry overrides the name, adds sources, never forgets who is self."""
        for entry in e.get("entries") or []:
            if not isinstance(entry, dict) or not isinstance(entry.get("participant"), str):
                continue
            pid = entry["participant"]
            if isinstance(entry.get("name"), str) and entry["name"]:
                self.names[pid] = entry["name"]
            if entry.get("is_self") is True and pid not in self.self_ids:
                self.self_ids.append(pid)
            for src in entry.get("sources") or []:
                if isinstance(src, str):
                    self.sources[(join, src)] = pid


class _Lane:
    """Open activity intervals of one lane (v1 ``lane_intervals``)."""

    def __init__(self) -> None:
        self.open: tuple[str, float] | None = None  # (source, since)
        self.prev: set[str] = set()
        self.runs: list[tuple[str, float, float]] = []

    def _close(self, t: float) -> None:
        if self.open is not None:
            src, since = self.open
            if t > since:
                self.runs.append((src, since, t))
            self.open = None

    def update(self, t: float, active: list[str], mapped: set[str]) -> None:
        real = [s for s in active if s in mapped]
        speakers = real or active  # unmapped sources are helpers while a mapped one is audible
        if self.open is not None and self.open[0] not in speakers:
            self._close(t)
        fresh = [s for s in speakers if s not in self.prev]
        if fresh:
            if self.open is None or self.open[0] != fresh[-1]:
                self._close(t)  # the newest arrival closes the previous speaker
                self.open = (fresh[-1], t)
        elif self.open is None and speakers:
            self.open = (speakers[-1], t)
        self.prev = set(speakers)

    def close(self, t: float) -> None:
        self._close(t)


def build(events: Iterable[Any], *, stream_end_ms: Mapping[str, float] | None = None) -> Timeline:
    """Timeline of one session from its protocol events (dicts or parsed models).

    ``stream_end_ms`` (optional, stored stream name -> wall ms at the end of its audio) keeps
    the last chunk of a mic/participant stream when it ends after the stream's close event.
    """
    evs = _normalize(events)
    stream_end_ms = stream_end_ms or {}

    directory = _Directory()
    streams: dict[str, StreamInfo] = {}
    removed: dict[str, float] = {}
    end_by_join: dict[int, float] = {}
    last_t: dict[int, float] = defaultdict(float)
    last_data_t: dict[int, float] = defaultdict(float)  # the same, session ends left out
    for e in evs:
        join, t = _join(e), _num(e.get("t"))
        kind = e["type"]
        if t is not None:
            last_t[join] = max(last_t[join], t)
            if kind != "session_end":
                last_data_t[join] = max(last_data_t[join], t)
        if kind == "directory":
            directory.absorb(e, join)
        elif kind == "session_end" and t is not None:
            end_by_join[join] = max(end_by_join.get(join, 0.0), t)
        elif kind == "stream_removed" and isinstance(e.get("stream"), str) and t is not None:
            removed.setdefault(stream_key(e["stream"], join), t)
        elif kind == "stream_added" and isinstance(e.get("stream"), str):
            key = stream_key(e["stream"], join)
            start = _num(e.get("recorder_start"))
            start = start if start is not None else (t or 0.0)
            part = e.get("participant")
            stream_kind = str(e.get("kind"))
            mixed = None
            if e.get("mixed") is not None:
                if stream_kind != "lane":
                    msg = "stream %s: mixed is only for lanes, ignored on a %s stream"
                    log.warning(msg, key, stream_kind)
                elif (mixed := _mix_spec(e.get("mixed"))) is None:
                    log.warning("stream %s: unusable mixed spec, treated as a plain lane", key)
            streams.setdefault(
                key,
                StreamInfo(key, stream_kind, part if isinstance(part, str) else None, start, join, mixed),
            )

    def join_end(join: int) -> float:
        audio = [stream_end_ms[k] for k, s in streams.items() if s.join == join and k in stream_end_ms]
        if join in end_by_join:
            end = end_by_join[join]
            # Events stamped after the last end mean that end was spurious (the browser took a
            # same-document navigation for a closed page) and no real one came: the call went on.
            return max([end, last_data_t[join], *audio]) if last_data_t[join] > end else end
        return max([last_t[join], *audio])

    joins = {_join(e) for e in evs} | {s.join for s in streams.values()}
    ends = {j: join_end(j) for j in joins}
    mapped_by_join: dict[int, set[str]] = defaultdict(set)
    for j, src in directory.sources:
        mapped_by_join[j].add(src)

    # ---- who is self ----
    mic = [s for s in streams.values() if s.kind == "mic"]
    self_id: str | None
    if directory.self_ids:
        self_id = directory.self_ids[0]
    elif any(s.participant for s in mic):
        self_id = next(s.participant for s in mic if s.participant)
    else:
        self_id = SELF_FALLBACK_ID if mic else None

    # ---- activity on lanes ----
    lanes: dict[str, _Lane] = {}
    mix_changes: dict[str, list[tuple[float, list[str]]]] = {
        k: [] for k, s in streams.items() if s.mixed is not None
    }
    for e in evs:
        join, t = _join(e), _num(e.get("t"))
        if t is None:
            continue
        if e["type"] == "activity":
            for change in e.get("changes") or []:
                if not isinstance(change, dict) or not isinstance(change.get("stream"), str):
                    continue
                key = stream_key(change["stream"], join)
                info = streams.get(key)
                if info is not None and info.kind != "lane":
                    continue  # a mic or participant stream is attributed as a whole
                sources = change.get("sources") or []
                active = [s for s in sources if isinstance(s, str)]
                if key in mix_changes:
                    mix_changes[key].append((t, active))
                else:
                    lanes.setdefault(key, _Lane()).update(t, active, mapped_by_join[join])
        elif e["type"] == "stream_removed" and isinstance(e.get("stream"), str):
            lane = lanes.get(stream_key(e["stream"], join))
            if lane is not None:
                lane.close(t)
    for key, lane in lanes.items():
        info = streams.get(key)
        lane.close(ends[info.join if info else _join_of(key)])

    # ---- intervals and participants ----
    intervals: dict[str, list[Interval]] = defaultdict(list)
    best: dict[str, Attribution] = {}
    members: dict[str, tuple[str, ...]] = {}  # overlap pid -> the participants it lists

    def note(pid: str, attribution: Attribution) -> None:
        if pid not in best or _RANK[attribution] > _RANK[best[pid]]:
            best[pid] = attribution

    for key, changes in mix_changes.items():
        info = streams[key]
        assert info.mixed is not None
        # The lane ends at its removal (not a signal off: no off-lag), else with its join.
        lane_end = removed.get(key, ends[info.join])
        # Self is on the mic, the mix carries other people: a source of self is silence here.
        own = {src for (j, src), pid in directory.sources.items() if j == info.join and pid == self_id}
        not_self = [(t, [s for s in active if s not in own]) for t, active in changes]
        for piece in pieces(not_self, info.recorder_start, lane_end, info.mixed, pad_ms=PAD_MS):
            pid, attribution, group = _mix_speaker(piece.sources, info.join, directory)
            ivs = intervals[pid]
            if ivs and ivs[-1][0] == key and ivs[-1][2] == piece.w0:  # two sources of one person
                ivs[-1] = (key, ivs[-1][1], piece.w1)
            else:
                ivs.append((key, piece.w0, piece.w1))
            note(pid, attribution)
            if group:
                members[pid] = group
                for member in group:  # named by the signal, even if never alone on the lane
                    note(member, "mixed" if member in directory.sources.values() else "unresolved")

    for key, lane in lanes.items():
        join = streams[key].join if key in streams else _join_of(key)
        for src, w0, w1 in lane.runs:
            pid = directory.sources.get((join, src))
            if pid is None:
                pid, attribution = f"src:{src}", "unresolved"
            else:
                attribution = "signal"
            intervals[pid].append((key, w0 - PAD_MS, w1 + PAD_MS))
            note(pid, attribution)

    for key, info in streams.items():
        if info.kind == "lane":
            continue
        pid = self_id if info.kind == "mic" else info.participant or f"stream:{key}"
        if pid is None:
            continue
        w1 = max(removed.get(key, ends[info.join]), stream_end_ms.get(key, 0.0))
        if w1 > info.recorder_start:
            intervals[pid].append((key, info.recorder_start, w1))
            note(pid, "stream")

    participants = {}
    for pid in {*intervals, *best, *([self_id] if self_id else [])}:
        attribution = best.get(pid, "unresolved")
        participants[pid] = Participant(
            pid, directory.names.get(pid), pid == self_id, attribution, members.get(pid, ())
        )
    for ivs in intervals.values():
        ivs.sort(key=lambda iv: (iv[1], iv[2]))

    named: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for ivs in intervals.values():
        for key, w0, w1 in ivs:
            named[key].append((w0, w1))
    unnamed = {
        key: _uncovered(named[key], info.recorder_start, removed.get(key, ends[info.join]))
        for key, info in streams.items()
        if info.kind == "lane" and info.mixed is None  # a mixed lane is covered whole by its pieces
    }

    starts: dict[int, float] = {}
    for info in streams.values():
        if info.recorder_start > 0:
            starts[info.join] = min(starts.get(info.join, info.recorder_start), info.recorder_start)
    gaps = []
    for j in sorted(starts):
        # A join that was closed (``session_end``) is somebody leaving the call, not a loss.
        if j - 1 in ends and j - 1 not in end_by_join and starts[j] - ends[j - 1] >= MIN_GAP_MS:
            gaps.append((ends[j - 1], starts[j]))

    return Timeline(
        intervals=dict(intervals),
        participants=participants,
        self_id=self_id,
        streams=streams,
        unnamed=unnamed,
        gaps=gaps,
        end_ms=max(ends.values(), default=0.0),
    )


def _uncovered(covered: list[tuple[float, float]], start: float, end: float) -> list[tuple[float, float]]:
    """The parts of ``[start, end]`` outside every interval of ``covered``."""
    out = []
    cursor = start
    for w0, w1 in sorted(covered):
        if w0 > cursor:
            out.append((cursor, min(w0, end)))
        cursor = max(cursor, w1)
        if cursor >= end:
            break
    if cursor < end:
        out.append((cursor, end))
    return out


def _mix_speaker(
    sources: frozenset[str], join: int, directory: _Directory
) -> tuple[str, Attribution, tuple[str, ...]]:
    """Speaker of one mixed-lane piece: ``(pid, attribution, members)``."""
    pids: set[str] = set()
    mapped: set[str] = set()
    for src in sources:
        pid = directory.sources.get((join, src))
        pids.add(pid if pid is not None else f"src:{src}")
        if pid is not None:
            mapped.add(pid)
    if not pids:
        return UNATTRIBUTED_ID, "unresolved", ()
    if len(pids) == 1:
        (pid,) = pids
        return pid, "mixed" if pid in mapped else "unresolved", ()
    group = tuple(sorted(pids))
    return OVERLAP_PREFIX + "+".join(group), "overlap", group


def _join_of(key: str) -> int:
    """Join number of a stored stream name that has no ``stream_added`` event."""
    _, _, suffix = key.partition("~")
    return int(suffix) if suffix.isdigit() else 0
