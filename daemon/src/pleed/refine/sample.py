"""The built-in sample behind «Check»: three lines of a call, each heard twice, one term garbled.

The settings page and ``pleed refine test`` run it through the chosen provider with the same prompt
and guard a real call gets, so the user sees what the model does before trusting it with a call. It is
Russian, the language the refine was measured on; the glossary is the sample's own, never the user's.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pleed.config import GlossaryEntry
from pleed.refine.glossary import vocabulary
from pleed.refine.guard import judge
from pleed.refine.prompt import Line, build_prompt, parse_answer
from pleed.refine.providers import Provider, ProviderError

__all__ = ["GLOSSARY", "LINES", "TEST_TIMEOUT_S", "run"]

TEST_TIMEOUT_S = 120.0  # a cold CLI start can take a while; a real chunk is given 180 s
LANGUAGE = "ru"
# The engines as a real Russian call has them: GigaAM main, Whisper second. As in a real prompt the
# Whisper text comes first (its rules expect a Whisper A and a literal B).
ENGINES = ["mlx-whisper", "gigaam"]
GLOSSARY = [GlossaryEntry(term="Fast Sell", variants=["фастсел", "фаст сел"])]


@dataclass(frozen=True)
class SampleLine:
    speaker: str
    main: str  # what the main engine heard: the «before»
    second: str  # what the second engine heard


LINES = (
    SampleLine("Anna", "давайте посмотрим на фастсел в пятницу", "Давайте посмотрим на фаст сел в пятницу."),
    SampleLine("Max", "да я уже запустил проверку", "Да, я уже запустил проверку."),
    SampleLine("Anna", "угу", "Спасибо."),  # a reaction that Whisper turned into a sign-off
)


def run(provider: Provider, timeout_s: float = TEST_TIMEOUT_S) -> list[dict[str, Any]]:
    """Ask ``provider`` to merge the sample: ``[{"before", "after"}]`` per line, the answer passed
    through the guard like a call's. Raises :class:`ProviderError` when the provider fails or its answer
    has nothing usable."""
    ids = list(range(len(LINES)))
    lines = [Line(i, line.speaker, [line.second, line.main]) for i, line in zip(ids, LINES, strict=True)]
    prompt = build_prompt(lines, ENGINES, LANGUAGE, GLOSSARY, [])
    answer = parse_answer(provider.complete(prompt, timeout_s), ids)
    if not answer:
        raise ProviderError("bad_output", "the answer had no line for the sample")
    vocab = vocabulary(GLOSSARY, [])
    out = []
    for i, line in zip(ids, LINES, strict=True):
        verdict = judge([line.main, line.second], answer.get(i), vocab)
        out.append({"before": line.main, "after": verdict.text})
    return out
