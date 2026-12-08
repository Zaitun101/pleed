"""User settings: pydantic models, TOML load/save. Unknown keys survive a load/save cycle."""

from __future__ import annotations

import logging
import os
import shlex
import tempfile
import threading
import tomllib
from pathlib import Path
from typing import Any, Literal

import tomli_w
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from . import _fs, paths

log = logging.getLogger("pleed.config")

StartMode = Literal["always", "ask", "manual"]
PLATFORM_NAMES = ("meet", "telemost", "discord", "zoom")
CONFIG_FILENAME = "config.toml"
# Output types the daemon can write (``outputs.WRITERS`` has the same keys). ``OutputSettings.type``
# stays a plain string so a config with another spelling still loads; the JSON schema carries the
# list for the settings page.
OUTPUT_TYPES = ("markdown", "json", "srt", "vtt", "txt")


class _Section(BaseModel):
    # Unknown keys are kept so a newer config survives an older daemon.
    model_config = ConfigDict(extra="allow")


class General(_Section):
    own_name: str = ""
    language: str = "auto"
    ui_language: str = "auto"


class Recording(_Section):
    keep_audio: bool = True
    retention_days: int = Field(30, ge=0)  # 0: the audio goes as soon as the session is done
    exclude: list[str] = Field(default_factory=list)


class PlatformSettings(_Section):
    enabled: bool = True
    start: StartMode = "ask"
    # Engine names for this platform's sessions, in order (same names as ``transcription.engines``);
    # unset (or empty) means the global ``transcription.engines``.
    engines: list[str] | None = None


class Transcription(_Section):
    engines: list[str] = Field(default_factory=lambda: ["auto"])
    options: dict[str, dict[str, Any]] = Field(default_factory=dict)
    # Listener reactions ("угу", "yeah") said under someone else's speech are dropped by default.
    keep_reactions: bool = False


class OutputSettings(_Section):
    type: str = Field(json_schema_extra={"enum": list(OUTPUT_TYPES)})
    dir: str
    # Placeholders listed for the settings page (= ``outputs.naming.PLACEHOLDERS``, a test checks).
    filename: str = Field(
        "{date} {time} {platform} {title}",
        json_schema_extra={"placeholders": ["date", "time", "platform", "title", "code", "session"]},
    )
    template: str | None = None

    @field_validator("dir")
    @classmethod
    def _absolute_dir(cls, value: str) -> str:
        # A relative path would depend on the daemon's working directory.
        if not (value.startswith("~") or Path(value).is_absolute()):
            raise ValueError(f"output dir must be an absolute path or start with '~', got {value!r}")
        return value


def _split_argv(value: Any, name: str) -> Any:
    """A command written as a string is split once like a shell would (no shell is ever run); an
    argument list is kept, empty means unset."""
    if isinstance(value, str):
        try:
            return shlex.split(value) or None
        except ValueError as exc:  # an unbalanced quote: never a reason to fail the whole config
            log.warning("%s does not split (%s): kept as one program name; fix it", name, exc)
            return [value]
    return value or None


class Hooks(_Section):
    """Run after a transcript is written (see ``hooks.py``). Edited only in TOML or the CLI."""

    run_command: list[str] | None = None  # an argument list, never a shell string
    run_timeout_s: int = Field(120, ge=1)
    webhook_url: str | None = None
    # A value written ``keychain:<name>`` is read from the OS keychain when the webhook is sent.
    webhook_headers: dict[str, str] = Field(default_factory=dict)

    @field_validator("run_command", mode="before")
    @classmethod
    def _argv(cls, value: Any) -> Any:
        # Step 1 stored a string: split it once.
        return _split_argv(value, "hooks.run_command")


RefineProvider = Literal["claude-code", "codex", "openai-compatible", "command"]
# Preset key -> (label, base URL) for the OpenAI-compatible provider; the key is kept in the OS
# keychain as ``refine-api:<host>`` (bound to the host it was stored for), never here.
REFINE_PRESETS: dict[str, tuple[str, str]] = {
    "openai": ("OpenAI", "https://api.openai.com/v1"),
    "openrouter": ("OpenRouter", "https://openrouter.ai/api/v1"),
    "ollama": ("Ollama", "http://localhost:11434/v1"),
    "lmstudio": ("LM Studio", "http://localhost:1234/v1"),
}
# A model name is passed to a program or a URL body: only characters real model names use, and
# never a leading "-" (it would read as an option of the program).
REFINE_MODEL_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:/\[\]-]{0,99}$"


class Refine(_Section):
    """Optional LLM pass that merges two recognition hypotheses and applies the glossary (see
    ``refine``). Off by default. ``command``, ``base_url``, ``claude_path`` and ``codex_path`` make
    the daemon run a program or call an address, so like ``hooks`` they are edited only in TOML or
    the CLI, never over the API."""

    enabled: bool = False
    provider: RefineProvider = "claude-code"
    # Claude Code: haiku / sonnet / opus; Codex: luna / terra / sol (families, resolved to the
    # newest installed model); None = the provider's default.
    model: str | None = Field(None, pattern=REFINE_MODEL_PATTERN)
    preset: str | None = None  # a key of ``REFINE_PRESETS``
    base_url: str | None = None
    command: list[str] | None = None  # an argument list, never a shell string
    claude_path: str | None = None
    codex_path: str | None = None
    effort: Literal["low", "medium"] | None = None  # Codex only
    second_engine: str | None = None  # engine name whose text is the second hypothesis
    # One cap for the whole pass: past it the refined chunks are kept and the rest stays as recognised.
    timeout_s: int = Field(1800, ge=60)

    @field_validator("command", mode="before")
    @classmethod
    def _argv(cls, value: Any) -> Any:
        return _split_argv(value, "refine.command")

    @field_validator("preset")
    @classmethod
    def _known_preset(cls, value: str | None) -> str | None:
        if value is not None and value not in REFINE_PRESETS:
            raise ValueError(f"unknown preset {value!r}: one of {', '.join(REFINE_PRESETS)}")
        return value

    def endpoint(self) -> str | None:
        """The OpenAI-compatible base URL: an explicit one wins over the preset's."""
        if self.base_url:
            return self.base_url
        preset = REFINE_PRESETS.get(self.preset or "")
        return preset[1] if preset else None


GLOSSARY_TERM_CHARS = 80  # a term and each of its variants
GLOSSARY_MAX_VARIANTS = 20  # they all go into every refine prompt


class GlossaryEntry(BaseModel):
    """A term the recogniser tends to get wrong, and the spellings it produces instead."""

    term: str = Field(min_length=1, max_length=GLOSSARY_TERM_CHARS)
    variants: list[str] = Field(default_factory=list, max_length=GLOSSARY_MAX_VARIANTS)

    @field_validator("term", mode="before")
    @classmethod
    def _strip_term(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value

    @field_validator("variants", mode="before")
    @classmethod
    def _clean_variants(cls, value: Any) -> Any:
        if not isinstance(value, list):
            return value
        cleaned = (v.strip() if isinstance(v, str) else v for v in value)
        return list(dict.fromkeys(v for v in cleaned if v != ""))

    @field_validator("variants")
    @classmethod
    def _variant_length(cls, value: list[str]) -> list[str]:
        if any(len(v) > GLOSSARY_TERM_CHARS for v in value):
            raise ValueError(f"a variant is at most {GLOSSARY_TERM_CHARS} characters")
        return value


class Server(_Section):
    port: int = Field(47811, ge=1, le=65535)


CALENDAR_ID_PATTERN = r"^[a-z0-9][a-z0-9-]{0,31}$"


class CalendarSettings(BaseModel):
    """A calendar whose events name the calls (see ``pleed.calendar``). Its secret iCal address
    is never stored here: it lives in the OS keychain as ``calendar:<id>``. Unlike the other sections,
    unknown keys are refused: a hand-written ``url`` would put the secret in this file."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=CALENDAR_ID_PATTERN)
    label: str = ""
    # The owner's own addresses in this calendar: an event every one of them declined is ignored.
    self_emails: list[str] = Field(default_factory=list)
    enabled: bool = True

    @model_validator(mode="before")
    @classmethod
    def _no_link_here(cls, data: Any) -> Any:
        if isinstance(data, dict) and "url" in data:
            raise ValueError(
                "a calendar's secret link is not kept in the settings file: remove its `url` line and "
                "store the link in the system keychain with `pleed calendar add --id <id>`"
            )
        return data

    @field_validator("self_emails")
    @classmethod
    def _emails(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(e.strip().lower() for e in value if e.strip()))


def _default_platforms() -> dict[str, PlatformSettings]:
    return {name: PlatformSettings() for name in PLATFORM_NAMES}


def _default_outputs() -> list[OutputSettings]:
    out_dir = str(paths.default_output_dir())
    return [OutputSettings(type="markdown", dir=out_dir), OutputSettings(type="json", dir=out_dir)]


class Settings(_Section):
    # A validation error never repeats the offending value: it could be a secret.
    model_config = ConfigDict(extra="allow", hide_input_in_errors=True)

    general: General = Field(default_factory=General)
    recording: Recording = Field(default_factory=Recording)
    platforms: dict[str, PlatformSettings] = Field(default_factory=_default_platforms)
    transcription: Transcription = Field(default_factory=Transcription)
    outputs: list[OutputSettings] = Field(default_factory=_default_outputs)
    aliases: dict[str, str] = Field(default_factory=dict)
    hooks: Hooks = Field(default_factory=Hooks)
    server: Server = Field(default_factory=Server)
    calendars: list[CalendarSettings] = Field(default_factory=list)
    refine: Refine = Field(default_factory=Refine)
    glossary: list[GlossaryEntry] = Field(default_factory=list)
    # Terms the owner turned down in the suggestions: never offered again.
    glossary_dismissed: list[str] = Field(default_factory=list)

    @field_validator("glossary")
    @classmethod
    def _unique_glossary_terms(cls, value: list[GlossaryEntry]) -> list[GlossaryEntry]:
        seen: set[str] = set()
        for entry in value:
            key = entry.term.casefold()
            if key in seen:
                raise ValueError("glossary terms must be unique (ignoring case)")
            seen.add(key)
        return value

    @field_validator("calendars")
    @classmethod
    def _unique_calendar_ids(cls, value: list[CalendarSettings]) -> list[CalendarSettings]:
        ids = [c.id for c in value]
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        if duplicates:
            raise ValueError(f"calendar ids must be unique, repeated: {', '.join(duplicates)}")
        return value

    @model_validator(mode="before")
    @classmethod
    def _fill_platform_defaults(cls, data: Any) -> Any:
        # A config that lists only some platforms still gets the others with defaults.
        if isinstance(data, dict) and isinstance(data.get("platforms"), dict):
            merged: dict[str, Any] = {name: {} for name in PLATFORM_NAMES}
            merged.update(data["platforms"])
            data = {**data, "platforms": merged}
        return data


# Held around every load-modify-save of the settings inside one process (the API's settings save,
# calendar add and remove), so two of them cannot drop each other's change. Reentrant: calendar code
# called with the lock held may take it again. Take it before any per-calendar lock.
WRITE_LOCK = threading.RLock()


def path() -> Path:
    return paths.config_dir() / CONFIG_FILENAME


def _dump(settings: Settings) -> str:
    # TOML has no null: unset optional values are simply omitted.
    return tomli_w.dumps(settings.model_dump(mode="json", exclude_none=True))


def save(settings: Settings) -> None:
    """Write the settings atomically and durably: temp file in the same directory, flushed to
    disk, renamed over the old file, then the directory flushed so the rename survives a crash."""
    target = path()
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".config-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(_dump(settings))
            f.flush()
            os.fsync(f.fileno())
        _fs.replace(tmp_name, target)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
    _sync_dir(target.parent)


def _sync_dir(directory: Path) -> None:
    """Flush a directory entry to disk where the platform allows it (not on Windows, and some
    filesystems refuse it; the file itself is already safe then)."""
    if os.name == "nt":
        return
    try:
        dfd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(dfd)
    except OSError:
        pass
    finally:
        os.close(dfd)


def load() -> Settings:
    """Read the settings; create the file with defaults when missing."""
    target = path()
    if not target.exists():
        settings = Settings()
        save(settings)
        return settings
    with target.open("rb") as f:
        raw = tomllib.load(f)
    settings = Settings.model_validate(raw)
    hooks = raw.get("hooks")
    if isinstance(hooks, dict) and isinstance(hooks.get("run_command"), str):
        # Pre-list config: keep working, and rewrite the file so the notice appears only once.
        log.warning(
            "hooks.run_command in %s was a string; it is now an argument list and the file is updated",
            target,
        )
        try:
            save(settings)
        except OSError:
            log.warning("could not rewrite %s", target)
    return settings
