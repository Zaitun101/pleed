"""What the local Whisper engines share: decoding settings and the segment quality gate."""

from __future__ import annotations

import sys
from collections.abc import Iterable
from importlib.util import find_spec
from pathlib import Path

__all__ = ["NO_SPEECH_THRESHOLD", "TEMPERATURES", "expand_model", "join", "keep_segment", "module_available"]

# Passed to the decoder: retry a poor window hotter, never feed the last text into the next window
# (a hallucinated sentence would otherwise repeat for the rest of the utterance).
TEMPERATURES = (0.0, 0.2, 0.4)
NO_SPEECH_THRESHOLD = 0.6
# A segment is dropped only when the model both thinks it is not speech and is unsure of the words.
_DROP_NO_SPEECH_ABOVE = 0.6
_DROP_LOGPROB_BELOW = -0.8


def keep_segment(text: str, *, no_speech_prob: float, avg_logprob: float) -> bool:
    if not text.strip():
        return False
    return not (no_speech_prob > _DROP_NO_SPEECH_ABOVE and avg_logprob < _DROP_LOGPROB_BELOW)


def expand_model(model: str) -> str:
    """A model option starting with ``~`` is a path in the home directory."""
    return str(Path(model).expanduser()) if model.startswith("~") else model


def join(texts: Iterable[str]) -> str:
    return " ".join(t.strip() for t in texts if t.strip())


def module_available(name: str) -> bool:
    """Whether ``import name`` would find it, without importing it."""
    if name in sys.modules:  # imported already (None marks a module that is blocked)
        return sys.modules[name] is not None
    try:
        return find_spec(name) is not None
    except (ImportError, ValueError):
        return False
