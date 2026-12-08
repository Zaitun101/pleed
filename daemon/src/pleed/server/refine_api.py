"""What the settings page's AI-refine panel, its dialog and ``pleed refine status`` need, as plain data.

Kept out of ``server.app`` (routes, errors) so the CLI can word the same things: who receives the
text, which models can be picked, what «Check» did, what a call's refinement changed. Nothing here
runs a program or calls an address the settings page chose: the program and address come from the
saved settings, a page only picks among the known providers, presets and models.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from pleed import config, engines, secrets
from pleed.model import Transcript
from pleed.outputs.base import display_names
from pleed.refine import providers, sample
from pleed.refine.guard import words
from pleed.refine.providers import ProviderError
from pleed.refine.reasons import plain_fix, plain_reason

__all__ = [
    "MASK",
    "PAGE_TEST_FIELDS",
    "RefineTester",
    "destination",
    "edits",
    "echoes_masked",
    "info",
    "mask_userinfo",
    "masked_command",
    "merge_page_fields",
    "problem_of",
    "read_transcript",
    "reset_foreign_model",
]

MASK = "••••"
# What «Check» takes from the page; everything else comes from the saved settings.
PAGE_TEST_FIELDS = ("provider", "preset", "model", "effort")
_PROVIDER_NAMES = {"claude-code": "Claude Code", "codex": "Codex"}


# --- masking what must not be shown --------------------------------------------------------------


def mask_userinfo(url: str | None) -> str | None:
    """``user:pass@host`` -> ``***@host`` and a query ``?key=…`` -> ``?***``: the address of a server may
    carry its credentials. An address that does not parse is masked whole."""
    if not url:
        return url
    try:
        parts = urlsplit(url)
    except ValueError:
        return MASK
    netloc = f"***@{parts.netloc.rpartition('@')[2]}" if "@" in parts.netloc else parts.netloc
    return urlunsplit(parts._replace(netloc=netloc, query="***" if parts.query else ""))


def masked_command(command: list[str] | None) -> list[str] | None:
    """The program, its arguments masked (an argument such as ``--key sk-…`` may be a token)."""
    return [command[0], *(MASK for _ in command[1:])] if command else command


def echoes_masked(name: str, value: Any, refine: config.Refine) -> bool:
    """Whether ``value`` is exactly what the API showed for refine field ``name`` (a client may send back
    what it read, which then counts as unchanged)."""
    if name == "base_url":
        return value == mask_userinfo(refine.base_url)
    if name == "command":
        return value == masked_command(refine.command)
    return False


# --- provider names, models and destinations -----------------------------------------------------


def reset_foreign_model(old_provider: str, refine: dict[str, Any]) -> dict[str, Any]:
    """``refine`` (a settings dict) after a provider switch: a model that is not one of the new
    provider's (Claude's ``haiku`` left on Codex) goes back to the provider's default, with its
    reasoning level, instead of failing the first call."""
    provider, model = refine.get("provider"), refine.get("model")
    switched = isinstance(provider, str) and provider != old_provider
    if switched and isinstance(model, str) and model and not providers.model_fits(str(provider), model):
        return {**refine, "model": None, "effort": None}
    return refine


def merge_page_fields(saved: config.Refine, page: dict[str, Any]) -> config.Refine:
    """The saved refine settings with the page's own fields on top (``PAGE_TEST_FIELDS``). Raises
    ``pydantic.ValidationError`` for a value the settings refuse."""
    merged = {**saved.model_dump(mode="json"), **{k: page[k] for k in PAGE_TEST_FIELDS if k in page}}
    return config.Refine.model_validate(reset_foreign_model(saved.provider, merged))


def destination(provider: providers.Provider) -> dict[str, Any]:
    """Who receives a call's text, as people know the service: ``{"label", "local", "kind"}``."""
    if isinstance(provider, providers.ClaudeCodeProvider):
        return {"label": "Anthropic", "local": False, "kind": "service"}
    if isinstance(provider, providers.CodexProvider):
        return {"label": "OpenAI", "local": False, "kind": "service"}
    if isinstance(provider, providers.CommandProvider):
        return {"label": provider.label, "local": False, "kind": "command"}
    return {"label": provider.label, "local": provider.local, "kind": "api"}


def problem_of(refine: config.Refine) -> tuple[providers.Provider | None, ProviderError | None]:
    """The provider the settings name, or why there is none (program or address missing, no model)."""
    try:
        return providers.make_provider(refine), None
    except ProviderError as exc:
        return None, exc


def _models_entry(items: list[dict[str, str]], error: str | None) -> dict[str, Any]:
    return {"items": items, "error": error}


def _server_models(url: str | None, lang: str) -> dict[str, Any]:
    if not url:
        return _models_entry([], plain_reason("not_found", lang, "AI"))
    try:
        return _models_entry(providers.server_models(url.rstrip("/")), None)
    except ProviderError as exc:
        return _models_entry([], plain_reason(exc.code, lang, urlsplit(url).hostname or "AI"))


def info(settings: config.Settings, lang: str, preset: str | None = None) -> dict[str, Any]:
    """The AI-refine panel's data for the saved settings (see ``GET /v1/refine``). ``preset`` asks for the
    models of that server too (the page has picked it, not saved it yet)."""
    refine = settings.refine
    claude = providers.find_cli("claude", refine.claude_path)
    codex = providers.find_cli("codex", refine.codex_path)
    models: dict[str, Any] = {}
    for name, found in (("claude-code", claude), ("codex", codex)):
        listed = providers.list_models(refine.model_copy(update={"provider": name}))
        error = None if found else plain_reason("not_found", lang, _PROVIDER_NAMES[name])
        models[name] = _models_entry(listed, error)
    # The server being shown: the saved address, else the preset the page has picked, else the saved one.
    url = refine.base_url or (config.REFINE_PRESETS[preset][1] if preset else refine.endpoint())
    if refine.provider == "openai-compatible" or preset:
        models["openai-compatible"] = _server_models(url, lang)

    key_entry = providers.key_name(url) if url else None
    provider, _ = problem_of(refine)
    second = engines.registry.get(refine.second_engine or "")
    cloud = second is not None and second.info.kind == "cloud"
    return {
        "claude_path": str(claude) if claude else None,
        "codex_path": str(codex) if codex else None,
        "default_provider": providers.default_provider(),
        "models": models,
        # A key belongs to one host: whether there is one for the server shown, and which (never the key).
        "key_set": bool(key_entry and secrets.stored(key_entry)),
        "key_host": providers.host_of(url) if url else None,
        "presets": [
            {
                "id": key,
                "label": label,
                "url": url,
                "local": (urlsplit(url).hostname or "") in providers.LOCAL_HOSTS,
            }
            for key, (label, url) in config.REFINE_PRESETS.items()
        ],
        "command": masked_command(refine.command),
        "base_url": mask_userinfo(refine.base_url),
        "destination": destination(provider) if provider else None,
        # A cloud second engine gets the call's audio: the privacy line names it too.
        "audio_destination": {"label": second.info.provider or second.info.name}
        if cloud and second
        else None,
    }


# --- «Check» ---------------------------------------------------------------------------------------


class RefineTester:
    """One test at a time: the sample through a provider, the answer in plain words."""

    def __init__(self, factory: Callable[[config.Refine], providers.Provider] | None = None) -> None:
        self._factory = factory or (lambda refine: providers.make_provider(refine))  # noqa: PLW0108 - looked up per call
        self._lock = threading.Lock()

    def run(self, refine: config.Refine, lang: str) -> dict[str, Any] | None:
        """``{ok, seconds, lines}`` or ``{ok: false, error_code, error, fix, detail}``; None when another
        test is running. The lock is held by the thread that runs it, until the provider has returned."""
        if not self._lock.acquire(blocking=False):
            return None
        try:
            name = _PROVIDER_NAMES.get(refine.provider, "AI")
            started = time.monotonic()
            try:
                provider = self._factory(refine)
                name = provider.label
                lines = sample.run(provider)
            except ProviderError as exc:
                return {
                    "ok": False,
                    "error_code": exc.code,
                    "error": plain_reason(exc.code, lang, name),
                    "fix": plain_fix(exc.code, lang),
                    "detail": exc.message,
                }
            return {"ok": True, "seconds": round(time.monotonic() - started, 1), "lines": lines}
        finally:
            self._lock.release()


# --- what a call's refinement changed ------------------------------------------------------------


def _contains(hay: list[str], needle: list[str]) -> bool:
    n = len(needle)
    return n > 0 and any(hay[i : i + n] == needle for i in range(len(hay) - n + 1))


def edits(transcript: Transcript, settings: config.Settings) -> dict[str, Any]:
    """``{status, provider, model, reason, items}`` for the «What was corrected» dialog. An item is a
    segment the refinement rewrote: ``before`` is what the main engine heard, ``after`` the final text,
    ``terms`` the glossary terms the final text has and the recognised one lacks."""
    info = transcript.refine
    names = display_names(transcript, settings.aliases)
    main_key = transcript.engine or "main"
    terms = [(entry.term, words(entry.term)) for entry in settings.glossary]
    items = []
    for seg in transcript.segments:
        if not seg.refined:
            continue
        before = (seg.hypotheses or {}).get(main_key, seg.text)
        after = seg.text
        kind = "added" if not before.strip() else "removed" if not after.strip() else "changed"
        heard, final = words(before), words(after)
        items.append(
            {
                "speaker": names.get(seg.speaker_id, seg.speaker_id),
                "start_ms": seg.start_ms,
                "before": before,
                "after": after,
                "kind": kind,
                "terms": [t for t, w in terms if _contains(final, w) and not _contains(heard, w)],
            }
        )
    return {
        "status": info.status if info else None,
        "provider": info.provider if info else None,
        "model": info.model if info else None,
        "reason": info.reason if info else None,
        "items": items,
    }


def read_transcript(session_dir: Path) -> Transcript | None:
    """The session's ``transcript.json``, None when there is none or it cannot be read."""
    try:
        return Transcript.model_validate_json((session_dir / "transcript.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
