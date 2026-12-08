"""Glossary suggestions: words the refine pass wrote that no recogniser heard, offered to the user once
they come back in a second call.

A word the model restored from nothing in one call may be a guess; the same word restored in two
different calls is a term the recognisers keep missing («Дозорный», «Grafana»). Only the user
decides: the settings page lists :func:`pending`, «Принять» moves a term into ``glossary``,
«Удалить» puts it in ``glossary_dismissed``; :func:`dismissed` gives those back with their counts, so
«Вернуть» lists one again at once.

Stored in ``<data_dir>/glossary-suggestions.json`` as ``{"terms": {<casefolded>: {"term", "sessions",
"seen"}}}``; every read-modify-write holds a lock file next to it, since the refine worker of the
daemon and a refine run from the command line may both record.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import tempfile
import time
from collections.abc import Collection, Iterable
from pathlib import Path
from typing import Any

from pleed import _fs, paths
from pleed.config import Settings
from pleed.refine.guard import words

__all__ = ["FILENAME", "dismissed", "is_term", "pending", "record", "terms_of"]

log = logging.getLogger("pleed.refine")

FILENAME = "glossary-suggestions.json"
LOCK_FILENAME = ".glossary-suggestions.lock"
MIN_CALLS = 2  # different calls a word must come back in before it is offered
MIN_LETTERS = 3
MAX_TERMS = 2000  # one-off words pile up: past this the least seen, then the oldest, go
MAX_SESSIONS = 100  # per term: enough to say «в 100 звонках»

_LATIN = re.compile(r"[A-Za-z]")
_DASHES = re.compile("[-‐-―−]")
_TOKEN = re.compile(r"[^\W_]+(?:'[^\W_]+)*")


def is_term(word: str) -> bool:
    """A word worth suggesting: Latin script or capitalized, at least three letters. A lowercase
    Russian word the model wrote («короче») is a correction of speech, not a term."""
    letters = [c for c in word if c.isalpha()]
    if len(letters) < MIN_LETTERS:
        return False
    return bool(_LATIN.search(word)) or word[0].isupper()


def terms_of(answer: str, novel: Iterable[str]) -> set[str]:
    """The words of ``answer`` that the guard called novel (``novel``: normalised by ``guard.words``),
    spelled as the answer spells them, and only those that pass :func:`is_term`."""
    wanted = set(novel)
    text = _DASHES.sub(" ", answer.replace("’", "'"))
    found = set()
    for token in _TOKEN.findall(text):
        normal = words(token)
        if len(normal) == 1 and normal[0] in wanted and is_term(token):
            found.add(token)
    return found


def _path() -> Path:
    return paths.data_dir() / FILENAME


def _load(path: Path) -> dict[str, dict[str, Any]]:
    """The stored terms; a missing or damaged file is an empty store (suggestions are a hint, the
    next calls fill it again)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        terms = data["terms"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    if not isinstance(terms, dict):
        return {}
    clean: dict[str, dict[str, Any]] = {}
    for key, entry in terms.items():
        if not isinstance(entry, dict) or not isinstance(entry.get("term"), str):
            continue
        sessions = [s for s in entry.get("sessions", []) if isinstance(s, str)]
        seen = entry.get("seen")
        clean[key] = {
            "term": entry["term"],
            "sessions": sessions,
            "seen": float(seen) if isinstance(seen, (int, float)) and not isinstance(seen, bool) else 0.0,
        }
    return clean


def _save(path: Path, terms: dict[str, dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".glossary-suggestions-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"terms": terms}, f, ensure_ascii=False, indent=1)
        _fs.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def record(session_id: str, novel_terms: Collection[str]) -> None:
    """Count ``novel_terms`` as restored in ``session_id``. A call counts once per term however often
    it is refined again; the spelling of the latest call wins."""
    terms = {t for t in novel_terms if is_term(t)}
    if not terms or not session_id:
        return
    path = _path()
    with _fs.file_lock(path.parent / LOCK_FILENAME):
        stored = _load(path)
        now = time.time()
        for term in terms:
            entry = stored.setdefault(term.casefold(), {"term": term, "sessions": [], "seen": now})
            entry["term"] = term
            entry["seen"] = now
            if session_id not in entry["sessions"]:
                entry["sessions"] = [*entry["sessions"], session_id][-MAX_SESSIONS:]
        if len(stored) > MAX_TERMS:
            ranked = sorted(
                stored, key=lambda k: (len(stored[k]["sessions"]), stored[k]["seen"]), reverse=True
            )
            stored = {k: stored[k] for k in ranked[:MAX_TERMS]}
        _save(path, stored)


def pending(settings: Settings) -> list[dict[str, Any]]:
    """``[{"term", "calls"}]``: terms restored in at least two calls that are neither in the
    glossary nor dismissed (case ignored), most calls first."""
    taken = {e.term.casefold() for e in settings.glossary}
    taken |= {t.casefold() for t in settings.glossary_dismissed}
    out = [
        {"term": entry["term"], "calls": len(entry["sessions"])}
        for key, entry in _load(_path()).items()
        if len(entry["sessions"]) >= MIN_CALLS and key not in taken and entry["term"].casefold() not in taken
    ]
    out.sort(key=lambda s: (-s["calls"], s["term"].casefold()))
    return out


def dismissed(settings: Settings) -> list[dict[str, Any]]:
    """``[{"term", "calls"}]``: the dismissed terms that would be offered again (two or more calls,
    not in the glossary), most calls first. A dismissed word the store no longer has is left out."""
    gone = {t.casefold() for t in settings.glossary_dismissed}
    gone -= {e.term.casefold() for e in settings.glossary}
    out = [
        {"term": entry["term"], "calls": len(entry["sessions"])}
        for key, entry in _load(_path()).items()
        if len(entry["sessions"]) >= MIN_CALLS and (key in gone or entry["term"].casefold() in gone)
    ]
    out.sort(key=lambda s: (-s["calls"], s["term"].casefold()))
    return out
