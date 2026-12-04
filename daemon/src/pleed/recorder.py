"""Reservations and scoped ingest for the Telemost recording chooser."""

from __future__ import annotations

import hmac
import json
import re
import secrets
import shutil
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from . import browsers, config, extension_install
from .exclude import is_excluded
from .protocol import SESSION_ID_RE, SessionStart, parse_event
from .store import SessionStore, UnknownSession

Room = tuple[str, str]  # host, code
Phase = Literal["joining", "waiting", "recording", "saving", "stopped", "failed"]
ROOM_URL = re.compile(r"https://(telemost(?:\.360)?\.yandex\.ru)/(?:j|private-join)/([0-9]{1,32})/?")
ACTIVE = ("joining", "waiting", "recording", "saving")


class RecorderError(Exception):
    def __init__(self, code: str, status: int = 409) -> None:
        self.code = code
        self.status = status


def room_of(url: object) -> Room | None:
    match = ROOM_URL.fullmatch(url) if isinstance(url, str) else None
    return (match[1], match[2]) if match else None


def guest_label(name: str, language: str) -> str:
    prefix = "Transcribing" if language == "en" else "Стенограмма"
    return f"{prefix} · {name.strip() or 'pleed'}"


@dataclass
class Attempt:
    room: Room
    role: Literal["personal", "guest"]
    token: str = field(repr=False)
    name: str = ""
    id: str = field(default_factory=lambda: secrets.token_hex(16))
    phase: Phase = "joining"
    error: str | None = None
    session: str | None = None
    created: float = field(default_factory=time.monotonic)
    stop: threading.Event = field(default_factory=threading.Event)
    admitted: bool = False
    ended: bool = False
    streams: set[str] = field(default_factory=set)

    def status(self) -> dict[str, Any]:
        return {"role": self.role, "state": self.phase, "name": self.name, "error": self.error}


class Recorders:
    def __init__(
        self,
        store: SessionStore,
        settings: Callable[[], config.Settings],
        root: Path,
        bundle: Path | None,
    ) -> None:
        self.store = store
        self.settings = settings
        self.root = root / "recorder"
        self.bundle = (bundle or extension_install.bundle_dir()) / "chrome"
        self.guest: Attempt | None = None
        self.personal: dict[str, Attempt] = {}
        self.lock = threading.RLock()
        self.worker: threading.Thread | None = None
        self._recovered = False
        self._shutting_down = False

    def _recover(self) -> None:
        if self._recovered:
            return
        self._recovered = True
        marker = self.root / "active.json"
        try:
            data = json.loads(marker.read_text(encoding="utf-8"))
            room = room_of(data["url"])
            if room:
                self.guest = Attempt(room, "guest", "", data["name"], phase="failed", error="interrupted")
        except (OSError, ValueError, TypeError, KeyError):
            pass
        # A previous daemon's private pipe has closed. Retry cleanup at the next launch if Chrome
        # is still releasing the profile on Windows.
        shutil.rmtree(self.root / "guest", ignore_errors=True)
        marker.unlink(missing_ok=True)

    def _expire_personal(self) -> None:
        for code, attempt in list(self.personal.items()):
            if attempt.phase == "joining" and time.monotonic() - attempt.created > 25:
                del self.personal[code]

    def check(self, room: Room, title: str = "") -> config.TelemostSettings:
        settings = self.settings()
        platform = settings.telemost
        if not platform.enabled or not platform.choose_recorder:
            raise RecorderError("unavailable")
        if is_excluded(settings.recording.exclude, room[1], title):
            raise RecorderError("excluded")
        return platform

    def _available(self, room: Room) -> None:
        self._expire_personal()
        if room[1] in self.personal or self.guest_owns(room[1]):
            raise RecorderError("busy")
        if self.store.has_recording("telemost", room[1]):
            raise RecorderError("busy")

    def guest_owns(self, code: str) -> bool:
        return bool(self.guest and self.guest.phase in ACTIVE and self.guest.room[1] == code)

    def personal_start(self, room: Room, sid: object, title: str, token: str) -> str:
        if not isinstance(sid, str) or not SESSION_ID_RE.fullmatch(sid) or not sid.startswith("telemost-"):
            raise RecorderError("invalid_room", 400)
        with self.lock:
            self.check(room, title)
            self._expire_personal()
            existing = self.personal.get(room[1])
            if existing and existing.session == sid and hmac.compare_digest(token, existing.token):
                return existing.id
            self._available(room)
            attempt = Attempt(room, "personal", token, session=sid)
            self.personal[room[1]] = attempt
            return attempt.id

    def guest_start(self, room: Room, port: int) -> dict[str, Any]:
        from .recorder_telemost import run_guest

        with self.lock:
            self._recover()
            if self._shutting_down:
                raise RecorderError("unavailable")
            if self.guest and self.guest.phase in ACTIVE:
                if self.guest.room[1] == room[1]:
                    return self.guest.status()
                raise RecorderError("busy")
            platform = self.check(room)
            self._available(room)
            executable = chrome_path()
            if executable is None or not (self.bundle / "recorder.html").is_file():
                raise RecorderError("chrome_unavailable")
            name = guest_label(platform.recorder_name, self.settings().general.ui_language)
            attempt = Attempt(room, "guest", "recorder_" + secrets.token_urlsafe(32), name)
            self.root.mkdir(parents=True, exist_ok=True)
            url = f"https://{room[0]}/j/{room[1]}"
            (self.root / "active.json").write_text(json.dumps({"url": url, "name": name}), encoding="utf-8")
            self.guest = attempt
            self.worker = threading.Thread(
                target=run_guest,
                args=(self, attempt, executable, port),
                daemon=True,
            )
            self.worker.start()
            return attempt.status()

    def guest_status(self, room: Room, *, stop: bool = False) -> dict[str, Any] | None:
        with self.lock:
            self._recover()
            attempt = self.guest
            if not attempt or attempt.room[1] != room[1]:
                return None
            if stop and attempt.phase in ACTIVE:
                attempt.phase = "saving"
                attempt.stop.set()
            return attempt.status()

    def scoped(self, token: str) -> Attempt | None:
        with self.lock:
            attempt = self.guest
            if attempt and attempt.phase in ACTIVE and hmac.compare_digest(attempt.token, token):
                return attempt
            return None

    def active_personal(self, sid: str) -> Attempt | None:
        return next((attempt for attempt in self.personal.values() if attempt.session == sid), None)

    def events(
        self,
        sid: str,
        events: list,
        token: str,
        now_ms: int,
        batch_id: str | None,
    ) -> None:
        parsed = [parse_event(event) for event in events]
        start = next((event for event in parsed if isinstance(event, SessionStart)), None)
        with self.lock:
            self._expire_personal()
            managed = self.scoped(token)
            attempt = managed or self.active_personal(sid)
            if attempt is None and (start is None or start.platform == "telemost"):
                try:
                    previous = self.store.get(sid)
                except UnknownSession:
                    previous = None
                if previous and previous.recording_role == "guest":
                    raise RecorderError("wrong_attempt", 403)
            if start and start.platform == "telemost" and attempt is None:
                platform = self.settings().telemost
                if (
                    start.recording_role or platform.choose_recorder or self.guest_owns(start.meeting_code)
                ) and (
                    not previous
                    or previous.platform != "telemost"
                    or previous.recording_attempt != start.recording_attempt
                ):
                    raise RecorderError("chooser_required", 422)
            if attempt is not None:
                if not hmac.compare_digest(attempt.token, token) or attempt.session not in (None, sid):
                    raise RecorderError("wrong_attempt", 403)
                if managed and (not managed.admitted or managed.session is None and start is None):
                    raise RecorderError("not_admitted", 403)
                start_room = room_of(start.url) if start else None
                if start and (
                    start.recording_attempt != attempt.id
                    or start.recording_role != attempt.role
                    or start.platform != "telemost"
                    or start.meeting_code != attempt.room[1]
                    or start_room is None
                    or start_room[1] != attempt.room[1]
                ):
                    raise RecorderError("wrong_attempt", 403)
                if start and attempt.phase in ("joining", "waiting"):
                    self.check(attempt.room, start.title)
                if managed and any(e.type == "stream_added" and e.kind != "lane" for e in parsed):
                    raise RecorderError("remote_audio_required", 403)
            elif any(isinstance(e, SessionStart) and e.recording_role == "guest" for e in parsed):
                raise RecorderError("wrong_attempt", 403)
            self.store.append_events(sid, events, now_ms=now_ms, batch_id=batch_id)
            if attempt is not None:
                if start:
                    attempt.session = sid
                    if attempt.phase == "joining":
                        attempt.phase = "recording"
                attempt.streams.update(e.stream for e in parsed if e.type == "stream_added")
                if any(e.type == "session_end" for e in parsed):
                    attempt.ended = True
                    if managed:
                        attempt.phase = "saving"
                        attempt.stop.set()
                    else:
                        del self.personal[attempt.room[1]]

    def chunk(self, sid: str, stream: str, seq: int, t: int, data: bytes, token: str, now_ms: int) -> bool:
        with self.lock:
            attempt = self.scoped(token) or self.active_personal(sid)
            if attempt and (
                attempt.session != sid
                or not hmac.compare_digest(attempt.token, token)
                or attempt.role == "guest"
                and stream not in attempt.streams
            ):
                raise RecorderError("wrong_attempt", 403)
            if not attempt and self.store.get(sid).recording_role == "guest":
                raise RecorderError("wrong_attempt", 403)
            stored = self.store.put_chunk(sid, stream, seq, t, data, now_ms=now_ms)
            if stored and attempt and attempt.role == "guest" and not attempt.stop.is_set():
                attempt.phase = "recording"
            return stored

    def shutdown(self) -> None:
        with self.lock:
            self._shutting_down = True
            if self.guest and self.guest.phase in ACTIVE:
                self.guest.phase = "saving"
                self.guest.stop.set()
            worker = self.worker
        if worker:
            worker.join(timeout=18)


def chrome_path() -> Path | None:
    if browsers.current_system() != "Windows":
        return None
    return next((browser.app_path for browser in browsers.detect("Windows") if browser.id == "chrome"), None)
