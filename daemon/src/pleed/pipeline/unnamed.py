"""Speech on a plain lane that the platform named nobody for.

The activity signal can fall silent while somebody keeps talking (Meet stops stamping a speaker for
seconds or minutes). That speech goes into the transcript as ``unattributed`` («Не определён»): it is
never handed to a neighbour. What must not get in is phantom text, which engines invent on silence and
noise, so a stretch is kept only when it is loud enough, voice activity detection hears speech in it,
and it holds at least ``MIN_SPEECH_S`` of it. Shorter scraps (mostly the edges of words around a named
interval) are not transcribed; their length is reported, so the coverage stays honest.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field

import numpy as np

from pleed.pipeline import vad
from pleed.pipeline.assemble import SR, Span, Utterance, group
from pleed.pipeline.decode import StreamAudio
from pleed.pipeline.echo import rms
from pleed.pipeline.timeline import UNATTRIBUTED_ID

__all__ = ["MIN_LEVEL", "MIN_SPEECH_S", "Unnamed", "find"]

MIN_SPEECH_S = 1.0  # less speech than this in one utterance is a scrap: counted, not transcribed
MIN_LEVEL = 0.005  # RMS below this is background, not somebody talking into the call
LOUD_LEVEL = 0.002  # voice activity detection only looks around windows at least this loud
WINDOW = SR // 2
MARGIN = 2  # windows kept on each side of a loud one


@dataclass
class Unnamed:
    utterances: list[Utterance] = field(default_factory=list)
    scraps_s: float = 0.0  # speech too short to transcribe


def _loud_ranges(audio: StreamAudio, a: int, b: int) -> Iterator[tuple[int, int]]:
    """Sample ranges of ``[a, b)`` around everything that is not silence. A lane is silent most of a
    call, so this spares the detector (and the reader) most of it."""
    levels: list[np.ndarray] = []
    step = WINDOW * 120
    for i in range(a, b, step):
        block = audio.samples(i, min(i + step, b))
        short = -len(block) % WINDOW
        frames = np.pad(block, (0, short)).reshape(-1, WINDOW)
        levels.append(np.sqrt((frames**2).mean(axis=1)))
    if not levels:
        return
    loud = np.convolve(np.concatenate(levels) >= LOUD_LEVEL, np.ones(2 * MARGIN + 1), "full") > 0
    loud = loud[MARGIN : len(loud) - MARGIN]
    edges = np.flatnonzero(np.diff(np.concatenate([[0], loud.astype(np.int8), [0]])))
    for p, q in zip(edges[::2], edges[1::2], strict=True):
        yield a + int(p) * WINDOW, min(b, a + int(q) * WINDOW)


def _blocks(audio: StreamAudio, a: int, b: int) -> Iterator[np.ndarray]:
    for i in range(a, b, vad.BLOCK_SAMPLES):
        yield audio.samples(i, min(i + vad.BLOCK_SAMPLES, b))


def find(audio: StreamAudio, stretches: Sequence[tuple[float, float]]) -> Unnamed:
    """Unattributed utterances in the uncovered ``stretches`` (wall-clock ms) of one lane.

    Pieces are grouped inside one stretch only: scraps on both sides of a named speaker must not add
    up to an utterance.
    """
    out = Unnamed()
    for w0, w1 in stretches:
        a, b = audio.index(w0), min(audio.index(w1), len(audio))
        if b - a < int(vad.MIN_SPEECH_S * SR):
            continue
        pieces = []
        for p, q in _loud_ranges(audio, a, b):
            for i0, i1 in vad.speech_regions_blocks(_blocks(audio, p, q)):
                span = Span(audio, p + i0, p + i1)
                if rms(span.read()) >= MIN_LEVEL:
                    pieces.append((audio.wall((p + i0) / SR), audio.wall((p + i1) / SR), span))
        total = sum(piece[1] - piece[0] for piece in pieces) / 1000
        kept = [u for u in group(pieces, UNATTRIBUTED_ID) if u.speech_s >= MIN_SPEECH_S]
        out.utterances += kept
        out.scraps_s += max(0.0, total - sum(u.speech_s for u in kept))
    return out
