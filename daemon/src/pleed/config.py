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
from pydantic import BaseModel, ConfigDict, Field, SerializeAsAny, field_validator, model_validator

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


class TelemostSettings(PlatformSettings):
    choose_recorder: bool = False
    recorder_name: str = Field("pleed", min_length=1, max_length=24, pattern=r"^[^\x00-\x1f\x7f]+$")


class Transcription(_Section):
    engines: list[str] = Field(default_factory=lambda: ["auto"])
    options: dict[str, dict[str, Any]] = Field(default_factory=dict)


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
        # Step 1 stored a string: split it once like a shell would (no shell is ever run).
        if isinstance(value, str):
            try:
                return shlex.split(value) or None
            except ValueError as exc:  # an unbalanced quote: never a reason to fail the whole config
                log.warning("hooks.run_command does not split (%s): kept as one program name; fix it", exc)
                return [value]
        return value or None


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
    return {name: TelemostSettings() if name == "telemost" else PlatformSettings() for name in PLATFORM_NAMES}


def _default_outputs() -> list[OutputSettings]:
    out_dir = str(paths.default_output_dir())
    return [OutputSettings(type="markdown", dir=out_dir), OutputSettings(type="json", dir=out_dir)]


class Settings(_Section):
    # A validation error never repeats the offending value: it could be a secret.
    model_config = ConfigDict(extra="allow", hide_input_in_errors=True)

    general: General = Field(default_factory=General)
    recording: Recording = Field(default_factory=Recording)
    platforms: dict[str, SerializeAsAny[PlatformSettings]] = Field(default_factory=_default_platforms)
    transcription: Transcription = Field(default_factory=Transcription)
    outputs: list[OutputSettings] = Field(default_factory=_default_outputs)
    aliases: dict[str, str] = Field(default_factory=dict)
    hooks: Hooks = Field(default_factory=Hooks)
    server: Server = Field(default_factory=Server)
    calendars: list[CalendarSettings] = Field(default_factory=list)

    @field_validator("platforms")
    @classmethod
    def _telemost_settings(cls, value: dict[str, PlatformSettings]) -> dict[str, PlatformSettings]:
        value["telemost"] = TelemostSettings.model_validate(value["telemost"].model_dump())
        return value

    @property
    def telemost(self) -> TelemostSettings:
        entry = self.platforms["telemost"]
        assert isinstance(entry, TelemostSettings)
        return entry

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
