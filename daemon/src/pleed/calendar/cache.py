"""The local copy of each calendar: ``data_dir()/calendar/<id>.json`` (expanded events and the state of
the last sync) and ``<id>.ics`` (the last good feed body, re-expanded when the server answers 304).

The pipeline reads only these files; nothing here touches the network. Neither file ever holds the
feed's address.
"""

from __future__ import annotations

import contextlib
import logging
import secrets
from pathlib import Path

from pydantic import BaseModel, Field, ValidationError

from pleed import _fs, paths

__all__ = ["CachedEvent", "CalendarCache", "cache_dir", "load", "load_raw", "remove", "save", "save_raw"]

log = logging.getLogger("pleed.calendar")


class CachedEvent(BaseModel):
    """One instance of an event (a recurring series is expanded into its instances)."""

    calendar_id: str
    uid: str
    title: str
    start_ms: int  # epoch ms, UTC; an all-day event starts at 00:00 UTC of its first day
    end_ms: int
    all_day: bool = False
    location: str = ""
    description: str = ""
    url: str = ""
    conference: str = ""  # X-GOOGLE-CONFERENCE
    invitees: list[str] = Field(default_factory=list)

    @property
    def key(self) -> tuple[str, int]:
        """The same instance in two calendars (an invite seen by both) has the same key."""
        return (self.uid, self.start_ms)


class CalendarCache(BaseModel):
    calendar_id: str
    fetched_at: int | None = None  # epoch ms of the last attempt, good or bad
    ok: bool = False  # whether the last attempt succeeded
    error: str | None = None  # why the last attempt failed (never contains the address)
    error_code: str | None = None  # ``FeedError.code`` of that failure
    synced_at: int | None = None  # epoch ms of the last good fetch: ``events`` are from then
    window_start: int | None = None  # epoch ms; the events cover this window
    window_end: int | None = None
    etag: str | None = None
    last_modified: str | None = None
    events: list[CachedEvent] = Field(default_factory=list)

    def covers(self, t_ms: float) -> bool:
        return (
            self.synced_at is not None
            and self.window_start is not None
            and self.window_end is not None
            and self.window_start <= t_ms <= self.window_end
        )


def cache_dir() -> Path:
    return paths.data_dir() / "calendar"


def _json_path(calendar_id: str) -> Path:
    return cache_dir() / f"{calendar_id}.json"


def _raw_path(calendar_id: str) -> Path:
    return cache_dir() / f"{calendar_id}.ics"


def _write(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{secrets.token_hex(4)}.tmp")
    try:
        tmp.write_bytes(data)
        _fs.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def load(calendar_id: str) -> CalendarCache | None:
    """The cache of one calendar; None when it was never synced or the file is unreadable."""
    target = _json_path(calendar_id)
    try:
        return CalendarCache.model_validate_json(target.read_bytes())
    except FileNotFoundError:
        return None
    except (OSError, ValidationError, ValueError) as exc:
        log.warning("calendar cache %s is unreadable: %s", target.name, exc)
        return None


def save(cache: CalendarCache) -> None:
    _write(_json_path(cache.calendar_id), cache.model_dump_json().encode("utf-8"))


def load_raw(calendar_id: str) -> bytes | None:
    try:
        return _raw_path(calendar_id).read_bytes()
    except OSError:
        return None


def save_raw(calendar_id: str, body: bytes) -> None:
    _write(_raw_path(calendar_id), body)


def remove(calendar_id: str) -> None:
    for target in (_json_path(calendar_id), _raw_path(calendar_id)):
        with contextlib.suppress(OSError):
            target.unlink()
