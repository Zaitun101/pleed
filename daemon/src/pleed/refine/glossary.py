"""What the refine prompt knows about a call besides its words: the glossary, and the names around it."""

from __future__ import annotations

import re
from collections.abc import Iterable

from pleed.config import GlossaryEntry, Settings
from pleed.model import Transcript
from pleed.outputs.base import display_names, is_pseudo
from pleed.refine.guard import words

__all__ = ["call_context", "vocabulary"]

# What build_speakers calls someone nobody named («Speaker 3», «Участник 3», «Me», «Я»): not a name.
_PLACEHOLDER = re.compile(r"^(speaker|участник)\s+\d+$|^(me|я)$", re.IGNORECASE)


def _clean(value: str) -> str:
    return " ".join(value.split())


def _dedupe(names: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for name in map(_clean, names):
        if name and name.casefold() not in seen:
            seen.add(name.casefold())
            out.append(name)
    return out


def call_context(transcript: Transcript, settings: Settings) -> list[str]:
    """Names and words the call is about, for the prompt: the owner's own name, what the aliases
    map to, the speakers the platform named, the calendar event's title and invitees. Deduped
    (ignoring case), in that order."""
    shown = display_names(transcript, settings.aliases)
    speakers = [
        shown[s.id]
        for s in transcript.speakers
        if s.id in shown
        and not is_pseudo(s)
        and s.attribution != "unresolved"
        and not _PLACEHOLDER.match(shown[s.id].strip())
    ]
    names = [settings.general.own_name, *settings.aliases.values(), *speakers]
    if transcript.calendar:
        names += [transcript.calendar.event_title, *transcript.calendar.invitees]
    return _dedupe(names)


def vocabulary(glossary: list[GlossaryEntry], context: list[str]) -> set[str]:
    """Normalised words of the glossary terms, their variants and the context: what the guard lets
    the model write although no recogniser heard it."""
    texts = [t for entry in glossary for t in (entry.term, *entry.variants)] + context
    return {w for text in texts for w in words(text)}
