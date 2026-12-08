"""Assembly: pieces of one speaker -> utterances for the engine -> the transcript model.

Voice activity regions of one speaker are merged into utterances (v1 values): pieces closer
than 1.2 s join, an utterance stays under 28 s (an engine's window is 30 s) and anything
shorter than 0.35 s is dropped. Speakers are labelled here: a speaker without a resolved name
is shown as ``Speaker N`` (``Участник N`` for Russian output), numbered in order of first
speech. An overlap speaker (several people named at once on a mixed lane) is named after its
members, who are listed as speakers too; speech nobody is named for is ``Unattributed``
(``Не определён``).
"""

from __future__ import annotations

import bisect
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Protocol

import numpy as np

from pleed.model import Segment, Speaker
from pleed.pipeline.cleanup import clean_counted, is_reaction
from pleed.pipeline.timeline import UNATTRIBUTED_ID, Participant

__all__ = [
    "MAX_REACTION_S",
    "MAX_UTT_S",
    "MERGE_GAP_S",
    "MIN_REACTION_COVER",
    "MIN_UTT_S",
    "SR",
    "UNATTRIBUTED_LABELS",
    "ArraySource",
    "Piece",
    "Source",
    "Span",
    "Utterance",
    "build_speakers",
    "group",
    "is_resolved",
    "segments_of",
]

SR = 16_000
MERGE_GAP_S = 1.2  # same speaker, closer than this -> one utterance
MAX_UTT_S = 28.0
MIN_UTT_S = 0.35
MAX_REACTION_S = 2.5  # a reaction («угу») under someone else's speech: shorter than this ...
MIN_REACTION_COVER = 0.5  # ... and covered by their speech for at least this share of its length
SPLIT_SEARCH_S = 5.0  # a long piece is cut at its quietest moment within this much before the cap
SPLIT_FRAME = SR // 20  # 50 ms frames for finding that moment
UNATTRIBUTED_LABELS = {"en": "Unattributed", "ru": "Не определён"}  # by output language


class Source(Protocol):
    """Audio that can be read by sample index (a decoded stream: ``decode.StreamAudio``)."""

    def samples(self, a: int, b: int) -> np.ndarray: ...


class ArraySource:
    """Audio already in memory (tests, short clips); zero-padded outside the array."""

    def __init__(self, audio: np.ndarray) -> None:
        self.audio = audio

    def samples(self, a: int, b: int) -> np.ndarray:
        out = np.zeros(max(0, b - a), np.float32)
        lo, hi = max(a, 0), min(b, len(self.audio))
        if hi > lo:
            out[lo - a : hi - a] = self.audio[lo:hi]
        return out


@dataclass(frozen=True)
class Span:
    """Samples ``[a, b)`` of one source: a reference, read only when needed."""

    source: Source
    a: int
    b: int

    @classmethod
    def of(cls, audio: np.ndarray) -> Span:
        return cls(ArraySource(audio), 0, len(audio))

    def __len__(self) -> int:
        return max(0, self.b - self.a)

    def read(self) -> np.ndarray:
        return self.source.samples(self.a, self.b)


Piece = tuple[float, float, Span]  # (w0 ms, w1 ms, its 16 kHz audio)


@dataclass
class Utterance:
    """Merged speech of one speaker. The audio stays where it is (``parts``) until ``read``: a long
    call never has more than one utterance of audio in memory."""

    speaker_id: str
    w0: float  # wall-clock ms
    w1: float
    parts: list[tuple[int, Span]]  # (samples of silence before it, the span)
    speech_s: float = 0.0  # seconds of actual speech (the audio also holds the gaps between pieces)
    text: str = ""
    second: str | None = None  # the second engine's text; None = no second engine ran

    @property
    def n_samples(self) -> int:
        return sum(gap + len(span) for gap, span in self.parts)

    def read(self) -> np.ndarray:
        """The utterance's audio: its pieces with the gaps between them as silence."""
        out = np.zeros(self.n_samples, np.float32)
        pos = 0
        for gap, span in self.parts:
            pos += gap
            out[pos : pos + len(span)] = span.read()
            pos += len(span)
        return out


def _split_point(span: Span) -> int:
    """Sample index to cut a piece longer than the cap: the quietest 50 ms frame in the last
    few seconds before the cap (a pause, if there is one), so words are rarely cut. Reads only
    that window."""
    hi = int((MAX_UTT_S - 0.1) * SR)
    lo = max(int(MIN_UTT_S * SR), hi - int(SPLIT_SEARCH_S * SR))
    n = (hi - lo) // SPLIT_FRAME
    window = span.source.samples(span.a + lo, span.a + lo + n * SPLIT_FRAME)
    frames = window.reshape(n, SPLIT_FRAME).astype(np.float64)
    quietest = int(np.argmin((frames**2).mean(axis=1)))
    return lo + quietest * SPLIT_FRAME + SPLIT_FRAME // 2


def _split_long(piece: Piece) -> list[Piece]:
    """Cut a piece longer than ``MAX_UTT_S`` into pieces shorter than it (a music bed or a
    fluent monologue is one VAD region; engines and cloud APIs cannot take it whole)."""
    w0, w1, span = piece
    out: list[Piece] = []
    while len(span) >= MAX_UTT_S * SR:
        cut = _split_point(span)
        mid = w0 + (w1 - w0) * cut / len(span)  # also right under clock drift
        out.append((w0, mid, Span(span.source, span.a, span.a + cut)))
        w0, span = mid, Span(span.source, span.a + cut, span.b)
    out.append((w0, w1, span))
    return out


def group(pieces: Iterable[Piece], speaker_id: str) -> list[Utterance]:
    """Merge the (w0, w1, span) pieces of one speaker into utterances shorter than 28 s.

    A piece longer than that is split first; a piece that overlaps the previous one (two
    timeline intervals that both caught the same speech) is trimmed so no audio is sent or
    counted twice. No audio is read except the few seconds a split looks at.
    """
    split = [part for piece in pieces for part in _split_long(piece)]
    utts: list[Utterance] = []
    for start, w1, whole in sorted(split, key=lambda p: p[0]):
        w0, span = start, whole
        last = utts[-1] if utts else None
        if last and w0 < last.w1:
            if w1 <= last.w1:
                continue  # entirely inside what is already there
            skip = min(len(span), round((last.w1 - w0) / 1000 * SR))
            span, w0 = Span(span.source, span.a + skip, span.b), last.w1
        speech = (w1 - w0) / 1000
        if last and w0 - last.w1 < MERGE_GAP_S * 1000 and (w1 - last.w0) < MAX_UTT_S * 1000:
            gap = int(max(0.0, w0 - last.w1) / 1000 * SR)
            last.parts.append((gap, span))
            last.w1 = max(last.w1, w1)
            last.speech_s += speech
        else:
            utts.append(Utterance(speaker_id, w0, w1, [(0, span)], speech))
    return [u for u in utts if u.n_samples >= MIN_UTT_S * SR]


def _covered_by_others(u: Utterance, spoken: list[Utterance], starts: list[float]) -> float:
    """Longest stretch of ``u`` (ms) that one utterance of another speaker covers. ``spoken`` is
    ordered by start (``starts``); an utterance is shorter than ``MAX_UTT_S``, so only those that
    start within that much before ``u`` can reach it."""
    longest = 0.0
    lo = bisect.bisect_left(starts, u.w0 - MAX_UTT_S * 1000)
    hi = bisect.bisect_left(starts, u.w1)
    for other in spoken[lo:hi]:
        if other.speaker_id != u.speaker_id:
            longest = max(longest, min(other.w1, u.w1) - max(other.w0, u.w0))
    return longest


def segments_of(
    utts: Iterable[Utterance],
    origin_ms: float,
    language: str | None,
    *,
    keep_reactions: bool = False,
    engines: tuple[str, str] | None = None,
) -> tuple[list[tuple[Segment, float]], dict[str, int]]:
    """Cleaned segments (ordered by time) with the speech seconds behind each, and what was dropped
    (``hallucinations``: sentences of the main text, ``reactions``: utterances); an utterance whose
    text is empty after clean-up is dropped.

    A reaction (``cleanup.is_reaction``: «Угу.», «Да-да.») shorter than ``MAX_REACTION_S`` that
    another speaker's speech covers for at least half its length is dropped: it would cut that
    speaker's sentence in two, and Whisper writes such an «угу» as «Спасибо.». A reaction on its own
    («Да.» as an answer) stays. ``keep_reactions`` keeps them all.

    ``engines`` = (main engine, second engine) turns on hypotheses: both texts are cleaned, a
    segment keeps ``{main: text, second: text}`` and survives while either is non-empty. Its ``text``
    is the main one, empty when only the second engine heard words (the refine pass fills it in;
    the outputs skip it). The reaction test reads the main text, else the second.

    Times are milliseconds since ``origin_ms``.
    """
    hallucinations = 0
    cleaned: list[tuple[Utterance, str, str]] = []
    for u in sorted(utts, key=lambda u: (u.w0, u.w1)):
        main, dropped = clean_counted(u.text, language)
        hallucinations += dropped
        second = clean_counted(u.second or "", language)[0] if engines else ""
        if main or second:
            cleaned.append((u, main, second))
    spoken = [u for u, _, _ in cleaned]  # a reaction must lie under real speech, not under a dropped line
    starts = [u.w0 for u in spoken]
    out = []
    reactions = 0
    for u, main, second in cleaned:
        length = u.w1 - u.w0
        if (
            not keep_reactions
            and length < MAX_REACTION_S * 1000
            and is_reaction(main or second)
            and _covered_by_others(u, spoken, starts) >= MIN_REACTION_COVER * length
        ):
            reactions += 1
            continue
        segment = Segment(
            speaker_id=u.speaker_id,
            start_ms=round(u.w0 - origin_ms),
            end_ms=round(u.w1 - origin_ms),
            text=main,
            hypotheses={engines[0]: main, engines[1]: second} if engines else None,
        )
        out.append((segment, u.speech_s))
    return out, {"hallucinations": hallucinations, "reactions": reactions}


def is_resolved(p: Participant | None) -> bool:
    """Whether the speaker has a name: the owner always does, anyone else needs a directory name."""
    return p is not None and not p.members and (p.is_self or bool(p.name))


def build_speakers(
    segments: list[Segment],
    participants: Mapping[str, Participant],
    *,
    own_name: str,
    language: str,
) -> list[Speaker]:
    """Speakers that have a segment, in order of first speech, with their display names.

    The self name is ``own_name``, else the directory's, else ``Me`` / ``Я``. Anyone else
    without a name gets ``Speaker N`` / ``Участник N`` (Russian output only when the language
    is ``ru``), numbered in order of first speech.

    An overlap speaker's members are listed as speakers too (at their first speech, inside an
    overlap included), even when they never speak alone; its name joins theirs with `` + ``. The
    ``unattributed`` pseudo-speaker takes the localized ``UNATTRIBUTED_LABELS`` name.
    """
    russian = language.lower().split("-")[0] == "ru"
    unresolved_label = "Участник" if russian else "Speaker"
    speakers: list[Speaker] = []
    names: dict[str, str] = {}  # pid -> display name, for everyone listed so far
    numbered = 0  # people without a name so far

    def participant(pid: str) -> Participant:
        return participants.get(pid) or Participant(pid, None, False, "unresolved")

    def list_person(pid: str) -> None:
        nonlocal numbered
        if pid in names:
            return
        p = participant(pid)
        if p.is_self:
            name = own_name or p.name or ("Я" if russian else "Me")
        elif p.name:
            name = p.name
        else:
            numbered += 1
            name = f"{unresolved_label} {numbered}"
        names[pid] = name
        speakers.append(Speaker(id=pid, name=name, is_self=p.is_self, attribution=p.attribution))

    for seg in segments:  # already ordered by time
        pid = seg.speaker_id
        if pid in names:
            continue
        p = participant(pid)
        if p.members:
            for member in p.members:
                list_person(member)
            name = " + ".join(names[m] for m in p.members)
            names[pid] = name
            speakers.append(Speaker(id=pid, name=name, attribution=p.attribution, members=list(p.members)))
        elif pid == UNATTRIBUTED_ID:
            name = UNATTRIBUTED_LABELS["ru" if russian else "en"]
            names[pid] = name
            speakers.append(Speaker(id=pid, name=name, attribution="unresolved"))
        else:
            list_person(pid)
    return speakers
