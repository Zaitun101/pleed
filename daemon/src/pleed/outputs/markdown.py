"""Markdown output: frontmatter, a heading and one ``**Name**`` block per run of speech.

The text comes from a Jinja2 template, the packaged default or the user's own (``template`` in
the output settings). Context: ``transcript`` (the model), ``speakers`` (id -> display name after
aliases), ``blocks`` (consecutive segments of one speaker merged: ``speaker_id``, ``name``,
``start``, ``end`` as ``HH:MM:SS`` since the call started, ``text``) and ``meta`` (the frontmatter
fields plus ``title``; ``meta.calendar`` is ``{label, event_title, invitees, agenda}`` or None;
``meta.refine`` is ``{status, provider, model, edits}`` or None, ``meta.refine_line`` the sentence
that says what the refine pass did, or None).
The template runs in an immutable sandbox (it cannot change the transcript) and an undefined name
is an error. Filters: ``yaml`` (frontmatter values), ``md_escape`` (names and
titles in the text).
"""

from __future__ import annotations

import json
import re
import traceback
from collections.abc import Mapping
from datetime import date, datetime
from importlib import resources
from pathlib import Path
from typing import Any

from jinja2 import DictLoader, StrictUndefined, TemplateSyntaxError
from jinja2.sandbox import ImmutableSandboxedEnvironment

from pleed.config import OutputSettings
from pleed.model import Transcript
from pleed.outputs.base import OutputError, display_names, is_pseudo
from pleed.outputs.cues import hms

__all__ = ["MarkdownWriter", "build_blocks", "build_meta", "refine_line"]

_DEFAULT_TEMPLATE = "default.md.j2"
_PLAIN = re.compile(r"^[^\W_][\w ./'()-]*$")  # only characters that are never special in YAML
_NUMBER_OR_DATE = re.compile(r"^(?:[+\-.]?\d[\d_.:+\-eExXoObBa-fA-F]*|\d{4}-\d\d(?:-\d\d.*)?)$")
_INVISIBLE = re.compile("[\x7f-\x9f\u2028\u2029]")  # DEL, C1 controls, line/paragraph separators
_MD_SPECIAL = re.compile(r"[\\`*_\[\]<>#|]")
_LIST_MARKER = re.compile(r"^(\d+)\.")  # "1. x" would start a list
_KEYWORDS = {"true", "false", "null", "yes", "no", "on", "off", "y", "n"}


def _yaml(value: Any) -> str:
    """A YAML scalar or flow list: plain when that is unambiguous, else a double-quoted string."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, date | int | float):
        return value.isoformat() if isinstance(value, date) else str(value)
    if isinstance(value, list | tuple):
        return "[" + ", ".join(_yaml(v) for v in value) + "]"
    text = " ".join(str(value).split())
    if _PLAIN.match(text) and text.lower() not in _KEYWORDS and not _NUMBER_OR_DATE.match(text):
        return text
    quoted = json.dumps(text, ensure_ascii=False)  # a JSON string is a valid YAML double-quoted scalar
    return _INVISIBLE.sub(lambda m: f"\\u{ord(m.group()):04x}", quoted)  # YAML wants these escaped


def _md_escape(value: Any) -> str:
    """Escape Markdown (and inline HTML) specials in a name or title."""
    text = _MD_SPECIAL.sub(r"\\\g<0>", " ".join(str(value).split()))
    return _LIST_MARKER.sub(r"\g<1>\\.", text)


def build_blocks(transcript: Transcript, names: Mapping[str, str]) -> list[dict[str, Any]]:
    """Segments in time order; consecutive ones of the same speaker become one block."""
    blocks: list[dict[str, Any]] = []
    for seg in sorted(transcript.segments, key=lambda s: (s.start_ms, s.end_ms)):
        text = " ".join(seg.text.split())
        if not text:
            continue
        last = blocks[-1] if blocks else None
        if last is not None and last["speaker_id"] == seg.speaker_id:
            last["text"] += " " + text
            last["end"] = hms(seg.end_ms)
        else:
            blocks.append(
                {
                    "speaker_id": seg.speaker_id,
                    "name": names.get(seg.speaker_id, seg.speaker_id),
                    "start": hms(seg.start_ms),
                    "end": hms(seg.end_ms),
                    "text": text,
                }
            )
    return blocks


def _duration_minutes(transcript: Transcript) -> int:
    if transcript.ended_at is not None:
        seconds = (transcript.ended_at - transcript.started_at) / 1000
    else:
        seconds = max((s.end_ms for s in transcript.segments), default=0) / 1000
    return round(max(seconds, 0) / 60)


def _ru_plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return one
    return few if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else many


def refine_line(transcript: Transcript) -> str | None:
    """One sentence under the title on what the refine pass did, in the call's language (Russian or
    English): «Улучшено ИИ (haiku через Claude Code), 14 правок», «Без ИИ: <причина>». None when
    the pass never ran."""
    info = transcript.refine
    if info is None:
        return None
    ru = (transcript.language or "").lower().startswith("ru")
    via = "через" if ru else "via"
    who = " ".join(part for part in (info.model, f"{via} {info.provider}" if info.provider else "") if part)
    who = f" ({who})" if who else ""
    if ru:
        edits = f"{info.edits} {_ru_plural(info.edits, 'правка', 'правки', 'правок')}"
    else:
        edits = f"{info.edits} edit{'' if info.edits == 1 else 's'}"
    reason = f": {info.reason}" if info.reason else ""
    if info.status == "refined":
        return f"Улучшено ИИ{who}, {edits}" if ru else f"Refined by AI{who}, {edits}"
    if info.status == "partial":
        left = max(info.chunks - info.chunks_done, 0)
        why = f" ({info.reason})" if info.reason else ""
        if ru:
            parts = "части" if info.chunks % 10 == 1 and info.chunks % 100 != 11 else "частей"
            return f"Улучшено ИИ частично{who}, {edits}; {left} из {info.chunks} {parts} без ИИ{why}"
        return f"Partly refined by AI{who}, {edits}; {left} of {info.chunks} parts without AI{why}"
    if info.status == "reverted":
        reason = reason or (": правки ИИ отменены" if ru else ": AI edits reverted")
    return f"Без ИИ{reason}" if ru else f"Without AI{reason}"


def build_meta(transcript: Transcript, names: Mapping[str, str]) -> dict[str, Any]:
    started = datetime.fromtimestamp(transcript.started_at / 1000)  # the machine's local zone
    participants = list(dict.fromkeys(names[s.id] for s in transcript.speakers if not is_pseudo(s)))
    fallback = "Без названия" if (transcript.language or "").lower().startswith("ru") else "Untitled call"
    title = " ".join(transcript.title.split()) or transcript.meeting_code or fallback
    return {
        "date": started.date(),
        "duration": f"{_duration_minutes(transcript)}min",
        "platform": transcript.platform,
        "meeting_code": transcript.meeting_code,
        "engine": transcript.engine,
        "model": transcript.model,
        "participants": participants,
        "attribution_coverage": round(transcript.coverage, 2),
        "incomplete": transcript.incomplete,
        # {label, event_title, invitees, agenda} of the matched calendar event, or None.
        "calendar": transcript.calendar.model_dump() if transcript.calendar else None,
        # {status, provider, model, edits} of the refine pass, or None when it never ran.
        "refine": transcript.refine.model_dump(include={"status", "provider", "model", "edits"})
        if transcript.refine
        else None,
        "refine_line": refine_line(transcript),
        "title": title,
    }


def _environment(name: str, source: str) -> ImmutableSandboxedEnvironment:
    env = ImmutableSandboxedEnvironment(
        loader=DictLoader({name: source}),  # the template cannot reach the file system
        autoescape=False,  # Markdown, not HTML
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )
    env.filters["yaml"] = _yaml
    env.filters["md_escape"] = _md_escape
    return env


def _template_line(exc: BaseException) -> int | None:
    if isinstance(exc, TemplateSyntaxError):
        return exc.lineno
    # the loader gives no file name, so Jinja labels the compiled template "<template>"
    lines = [f.lineno for f in traceback.extract_tb(exc.__traceback__) if f.filename == "<template>"]
    return lines[-1] if lines else None


class MarkdownWriter:
    ext = "md"

    def render(self, transcript: Transcript, settings: OutputSettings, aliases: Mapping[str, str]) -> str:
        if settings.template:
            path = Path(settings.template).expanduser()
            try:
                source, name = path.read_text(encoding="utf-8"), str(path)
            except (OSError, UnicodeDecodeError) as exc:
                raise OutputError(f"template {path}: cannot read it ({exc})") from exc
        else:
            default = resources.files("pleed.outputs").joinpath("templates", _DEFAULT_TEMPLATE)
            source, name = default.read_text("utf-8"), _DEFAULT_TEMPLATE
        names = display_names(transcript, aliases)
        context = {
            "transcript": transcript,
            "speakers": names,
            "blocks": build_blocks(transcript, names),
            "meta": build_meta(transcript, names),
        }
        try:
            text = _environment(name, source).get_template(name).render(context)
        except Exception as exc:
            line = _template_line(exc)
            where = f" line {line}" if line else ""
            raise OutputError(f"template {name}{where}: {type(exc).__name__}: {exc}") from exc
        return text.rstrip() + "\n"
