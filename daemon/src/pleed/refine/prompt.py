"""The refine prompt and the parsing of the model's answer.

The wording and rules come from the fusion prompt measured on the bench (two recognisers' texts of
the same call merged into one); here it is generalised to one or two hypotheses, any call language
and the user's glossary. A model answers with a JSON array, often with prose or a code fence around
it, so the parser takes what it can read and the guard (``guard.judge``) decides segment by segment
what to trust.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from pleed.config import GlossaryEntry
from pleed.engines.base import EngineInfo
from pleed.refine.providers import ProviderError

__all__ = ["CHUNK", "WHISPER_FAMILY", "Line", "build_prompt", "parse_answer"]

CHUNK = 45  # segments per request: the bench's size, short enough to keep the model on every line

LABELS = "AB"

# Engines that run a Whisper model (locally or behind an API): they smooth speech and invent sign-offs
# on quiet reactions, so when one of two hypotheses comes from such an engine it is A and the merge
# rules lean on the other, literal one (B).
WHISPER_FAMILY = frozenset({"mlx-whisper", "faster-whisper", "openai", "groq"})

# What each recogniser is known for, so the model can weigh the texts. Keyed by engine name; an
# engine that is not listed gets no description.
_WHISPER = (
    "good with English terms and punctuation; but invents short phrases like «Спасибо.»/«Пожалуйста.» "
    "on quiet reactions and sometimes smooths or drops words"
)
_GIGAAM = (
    "Sber's Russian recogniser; more literal, keeps «чё», «ну», fillers; never invents sign-offs; "
    "but garbles English/jargon into Russian-sounding nonsense and writes Russian «угу» as «Mm-hmm»/«Okay»"
)
ENGINE_NOTES = {"mlx-whisper": _WHISPER, "faster-whisper": _WHISPER, "gigaam": _GIGAAM}

LANGUAGE_NAMES = {
    "ru": "Russian", "en": "English", "uk": "Ukrainian", "be": "Belarusian", "kk": "Kazakh", "de": "German",
    "fr": "French", "es": "Spanish", "it": "Italian", "pt": "Portuguese", "nl": "Dutch", "pl": "Polish",
    "tr": "Turkish", "ka": "Georgian", "hy": "Armenian", "az": "Azerbaijani", "cs": "Czech", "sv": "Swedish",
    "ja": "Japanese", "ko": "Korean", "zh": "Chinese", "ar": "Arabic", "he": "Hebrew", "hi": "Hindi",
    "th": "Thai", "vi": "Vietnamese", "id": "Indonesian", "fi": "Finnish", "el": "Greek", "ro": "Romanian",
}  # fmt: skip

_TWO = """You merge two automatic transcripts of the same {call} into the most accurate verbatim transcript.
Each line is one utterance of one speaker, cut by voice activity detection from that speaker's own
audio track.
{engines}

Rules:
- Output the words the speaker most likely actually said. Pick per word/phrase from A or B; where both
  are wrong in an obvious way (a garbled term from the glossary), restore the term. Do not paraphrase,
  summarize, reorder or add anything that neither A nor B supports. Keep colloquial forms and fillers
  as heard{literal}.
- A recogniser often silently skips part of a line: a name or address, the start or the end, a
  repetition, a false start or a self-correction. Words that one hypothesis has and the other lacks
  were most likely said: keep them. Leave a word out only when it is plainly recognition garbage
  ({garbage}).
- {numbers}
- {norms}. {terms}
- {reaction} stays as such{sign_off_rule}.
- If neither hypothesis contains real speech, return "".
{extra}
Return ONLY a JSON array of objects {{"i": <id>, "t": "<text>"}}, one per input line, same order.

Utterances (id | speaker | A | B):
{lines}"""

_ONE = """You correct the automatic transcript of a {call} into the most accurate verbatim transcript.
Each line is one utterance of one speaker, cut by voice activity detection from that speaker's own
audio track.
{engines}

Rules:
- Output the words the speaker most likely actually said. Correct obvious recognition errors (a garbled
  term from the glossary: restore the term). Do not paraphrase, summarize, reorder or add anything that
  A does not support. Keep colloquial forms and fillers as heard, and every word that makes sense:
  names and address, repetitions, false starts and self-corrections.
- {numbers}
- {norms}. {terms}
- {reaction} stays as such, never turned into a sign-off like {sign_off}.
- If A contains no real speech, return "".
{extra}
Return ONLY a JSON array of objects {{"i": <id>, "t": "<text>"}}, one per input line, same order.

Utterances (id | speaker | A):
{lines}"""


# Verbatim rules measured on real calls (pleed-bench regression set): the model must not follow one
# recogniser's omissions, must not do arithmetic on numbers it was given, and must keep each word in
# the language and form the speaker used (a glossary is a spelling hint, not a style to impose).
_GARBAGE = "a word in another language that makes no sense in the line, like «Ohh.» or «The.»"
_GARBAGE_RU = "an English word like «The.», «Ohh.» or «She.» inside a Russian line"
_NUMBERS = (
    "Write numbers exactly as said: never compute, join, round or reconcile them. When the speaker"
    " corrects a number, keep both («63, sorry, 67»); when one hypothesis splits a number another"
    " heard whole («60. 7» vs «67»), take the whole one."
)
_NUMBERS_RU = (
    "Write numbers exactly as said: never compute, join, round or reconcile them. When the speaker"
    " corrects a number, keep both («63%, ой, 67%»); when one hypothesis splits a number another"
    " heard whole («60. 7%» vs «67%»), take the whole one."
)
_TERMS = (
    "Keep every word in the language and form the speaker used. A name said in English stays in"
    " Latin exactly as said, never translated or adapted; a name said as a word of the call's"
    " language keeps that language's spelling and grammar. Never expand a short name into a longer"
    " glossary term."
)
_TERMS_RU = (
    "Keep every word in the language and form the speaker used. A product or name said as a Russian"
    " word stays in Cyrillic with its case ending as heard («на свопе», «в маркете», «для Адопта»,"
    " «со Супримом»), not turned into a Latin glossary term. English jargon said in English stays in"
    " Latin exactly as said, never translated or russified («cv bots preparation», not «CV боты"
    " препарейшн»). Never expand a short name into a longer glossary term."
)


@dataclass
class Line:
    id: int
    speaker: str
    hyps: list[str]  # one or two texts, in engine order (main first)


def _flat(text: str) -> str:
    """One line without column separators: a segment must not break the ``id | speaker | A | B``
    format, and glossary or calendar text must not add lines of its own."""
    return " ".join(text.replace("|", "/").split())


def _engine_lines(engines: list[EngineInfo | str], count: int) -> str:
    notes = []
    for label, engine in zip(LABELS[:count], engines, strict=False):
        name = engine if isinstance(engine, str) else engine.name
        if name in ENGINE_NOTES:
            notes.append(f"{label} = {name} ({ENGINE_NOTES[name]}).")
    return "\n".join(notes)


def _glossary_block(glossary: list[GlossaryEntry], context: list[str]) -> str:
    entries = []
    for entry in glossary:
        variants = [v for v in map(_flat, entry.variants) if v]
        term = _flat(entry.term)
        entries.append(f"{term} (слышится как: {', '.join(variants)})" if variants else term)
    names = [n for n in map(_flat, context) if n]
    if not entries and not names:
        return ""
    block = (
        "Glossary (how these terms are written and what they sound like: use it to restore a garbled"
        " term; never inject a term that was not said, never replace a word the speaker said in another"
        " form or language):\n"
    )
    block += "".join(f"{e}\n" for e in entries)
    if names:
        block += f"Также в этом звонке: {', '.join(names)}\n"
    return block


def build_prompt(
    lines: list[Line],
    engines: list[EngineInfo | str],
    language: str | None,
    glossary: list[GlossaryEntry],
    context: list[str],
) -> str:
    """The prompt for one chunk of segments: two hypotheses per line (A, B) when the call has a
    second engine's text, one (A) otherwise."""
    count = 2 if any(len(line.hyps) > 1 for line in lines) else 1
    code = (language or "").lower().split("-")[0]
    name = LANGUAGE_NAMES.get(code, "")
    russian = code == "ru"
    a_name = (engines[0] if isinstance(engines[0], str) else engines[0].name) if engines else ""
    whisper_a = a_name in WHISPER_FAMILY
    sign_off = "«Спасибо.»" if russian else "«Thank you.»"
    spoken = name or "the call's language"
    rows = []
    for line in lines:
        texts = [_flat(t) for t in line.hyps[:count]]
        texts += [""] * (count - len(texts))
        rows.append(" | ".join([str(line.id), _flat(line.speaker) or "?", *texts]))
    return (_TWO if count == 2 else _ONE).format(
        call=f"{name} work call" if name else "work call",
        norms=f"{name} punctuation and capitalization"
        if name
        else "Punctuation and capitalization of the call's language",
        reaction="A reaction («угу», «ага», «да», «мм»)"
        if russian
        else "A reaction («yeah», «uh-huh», «mm»)",
        sign_off=sign_off,
        garbage=_GARBAGE_RU if russian else _GARBAGE,
        numbers=_NUMBERS_RU if russian else _NUMBERS,
        terms=_TERMS_RU if russian else _TERMS,
        # The bench's rules for a Whisper A and a literal B; any other pair gets the plain merge rules.
        literal=f" (prefer B's literal wording when it is plausible {spoken})" if whisper_a else "",
        sign_off_rule=f"; {sign_off} in A with a reaction in B is the reaction"
        if whisper_a
        else f", never turned into a sign-off like {sign_off}",
        engines=_engine_lines(engines, count),
        extra=_glossary_block(glossary, context),
        lines="\n".join(rows),
    )


def _drop_trailing_commas(text: str) -> str:
    """``[{...},]`` -> ``[{...}]``: models write the comma, JSON refuses it. Commas inside strings
    are left alone."""
    out: list[str] = []
    in_string = escaped = False
    for ch in text:
        if in_string:
            in_string = not (ch == '"' and not escaped)
            escaped = ch == "\\" and not escaped
        elif ch == '"':
            in_string = True
        elif ch in "]}":
            k = len(out) - 1
            while k >= 0 and out[k].isspace():
                k -= 1
            if k >= 0 and out[k] == ",":
                del out[k]
        out.append(ch)
    return "".join(out)


def _array_at(raw: str, start: int) -> list | None:
    """The JSON array that starts at ``raw[start]`` (what follows it is ignored), if it is one."""
    decoder = json.JSONDecoder()
    try:
        value, _ = decoder.raw_decode(raw, start)
    except ValueError:
        try:
            value, _ = decoder.raw_decode(_drop_trailing_commas(raw[start:]))
        except ValueError:
            return None
    return value if isinstance(value, list) else None


def _find_array(raw: str) -> list | None:
    """The array of answers in ``raw``. Prose, a code fence or brackets of its own may surround it
    («Строки [1] и [2]: [...]»), so each ``[`` is tried in turn and the first array that holds objects
    wins; an empty array is the answer only when there is nothing better."""
    empty = None
    start = raw.find("[")
    while start != -1:
        array = _array_at(raw, start)
        if array and any(isinstance(o, dict) for o in array):
            return array
        if array == []:
            empty = array
        start = raw.find("[", start + 1)
    return empty


def parse_answer(raw: str, ids: list[int]) -> dict[int, str]:
    """Segment id -> text from the model's answer. Only ids that were asked for and string texts are
    kept; whatever else is in the answer is ignored. No readable array -> ``ProviderError``."""
    array = _find_array(raw)
    if array is None:
        raise ProviderError("bad_output", "the answer has no JSON array of segments")
    wanted = set(ids)
    answers: dict[int, str] = {}
    for item in array:
        if not isinstance(item, dict):
            continue
        i = item.get("i")
        if isinstance(i, str) and i.strip().isdigit():
            i = int(i)
        if isinstance(i, bool) or not isinstance(i, int) or i not in wanted:
            continue
        text = item.get("t")
        if isinstance(text, str):
            answers[i] = text
    return answers
