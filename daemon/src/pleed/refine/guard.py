"""The per-segment guard: the LLM's answer for one segment is kept only when it still looks like
what the recognisers heard.

The model is told not to add anything, but a model is not a recogniser: given «да» it may write a
whole sentence. Each segment is judged alone, so one bad answer costs one segment of refinement, never
the chunk. The limits are start values, tuned on the bench.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass, field

__all__ = ["Verdict", "judge", "words"]

# Words of an answer that no hypothesis and no glossary/context entry has: a few are corrections the
# model may fairly make (a name spelled out, a number), a share this big is invention.
NOVEL_MIN = 3
NOVEL_SHARE = 0.25
# The answer may be a little longer than the longest hypothesis (punctuation splits nothing, but a
# restored term can add words), not much longer.
LENGTH_FACTOR = 1.5
LENGTH_SLACK = 3
# Only a hypothesis this short may be emptied: a sign-off or a reaction, never real speech.
EMPTYABLE_WORDS = 3

_DASHES = re.compile("[-‐-―−]")
_WORD = re.compile(r"[^\W_]+(?:'[^\W_]+)*")


def words(text: str) -> list[str]:
    """Lowercase words, ``ё`` read as ``е``, punctuation dropped, split on spaces and hyphens."""
    text = _DASHES.sub(" ", text.lower().replace("ё", "е").replace("’", "'"))
    return _WORD.findall(text)


@dataclass
class Verdict:
    text: str  # what to write into the segment
    accepted: bool  # the model's answer (True) or the recognised text kept (False)
    novel: list[str] = field(default_factory=list)  # answer words nothing supports


def judge(hyps: list[str], answer: str | None, vocab: Collection[str]) -> Verdict:
    """Decide one segment. ``hyps`` are the recognised texts, main engine first; ``answer`` is the
    model's text, or None when it left the line out."""
    kept = next((h for h in hyps if h.strip()), "")
    if answer is None:
        return Verdict(kept, False)
    answer_words = words(answer)
    if not answer_words:
        # Emptying a segment drops speech from the record: allowed only for what could be an invented
        # sign-off or a reaction.
        return (
            Verdict("", True) if all(len(words(h)) <= EMPTYABLE_WORDS for h in hyps) else Verdict(kept, False)
        )
    heard = {w for h in hyps for w in words(h)}
    if not heard:  # nothing was heard: any word of the answer is the model's own
        return Verdict(kept, False, answer_words)
    novel = [w for w in answer_words if w not in heard and w not in vocab]
    longest = max((len(words(h)) for h in hyps), default=0)
    if len(novel) >= NOVEL_MIN and len(novel) > NOVEL_SHARE * len(answer_words):
        return Verdict(kept, False, novel)
    if len(answer_words) > LENGTH_FACTOR * longest + LENGTH_SLACK:
        return Verdict(kept, False, novel)
    # One line per segment: a newline the model put inside an answer would break the outputs' blocks.
    return Verdict(" ".join(answer.split()), True, novel)
