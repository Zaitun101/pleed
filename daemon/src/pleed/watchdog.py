"""Watches the calls being recorded and tells the user when their audio stops arriving.

A recording can die without a word: the extension is reloaded or crashes, the page freezes. The page
then sends no ``session_end``, and before this the loss was only found in the finished transcript. An
open stream delivers a chunk every 2 s whether anybody talks or not, so silence in a call never looks
like this; a call that is over has ended its session or removed its streams.

An outage is reported when, for a session that is still ``recording``:

- the watchdog itself saw its audio arrive (a session left over from before a restart is not a call);
- its latest join has a stream that was added and not removed;
- no chunk of any stream came for ``ALERT_AFTER_S`` (above the extension's longest retry pause, 30 s);
- the browser is still running (quitting it is an end, even if the page could not say so).

One notification, one reminder ``REMIND_AFTER_S`` later, and one when the audio is back. Time the
computer slept is not counted.
"""

from __future__ import annotations

import logging
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pleed import notify
from pleed.pipeline.timeline import load_events
from pleed.store import SessionStore

__all__ = ["ALERT_AFTER_S", "REMIND_AFTER_S", "Watchdog", "browser_running", "open_streams", "start"]

log = logging.getLogger("pleed.watchdog")

TICK_S = 5.0
ALERT_AFTER_S = 45.0
REMIND_AFTER_S = 180.0
SLEPT_S = 20.0  # a pause between two ticks longer than this: the computer slept, or was stuck
RECENT = 20  # sessions looked at: the newest ones

TEXTS = {
    "en": {
        "lost": (
            "Pleed: the recording stopped",
            "No audio for {seconds} s. If the call is still on, reload its page: "
            "the recording goes on in the same transcript.",
        ),
        "still": (
            "Pleed: still not recording",
            "No audio for {minutes} min. If the call is still on, reload its page.",
        ),
        "back": ("Pleed: recording again", "Audio is arriving. About {length} of the call was not recorded."),
    },
    "ru": {
        "lost": (
            "Pleed: запись прервалась",
            "Звук не приходит {seconds} с. Если созвон ещё идёт, обнови его страницу: "
            "запись продолжится в той же расшифровке.",
        ),
        "still": (
            "Pleed: запись всё ещё не идёт",
            "Звук не приходит {minutes} мин. Если созвон ещё идёт, обнови его страницу.",
        ),
        "back": ("Pleed: запись снова идёт", "Звук приходит. Не записано примерно {length} созвона."),
    },
}

# Browsers report themselves by engine family (Zen says «firefox», Brave says «chrome»).
_FIREFOX = r"firefox|zen|librewolf|floorp|waterfox"
_CHROMIUM = r"chrome|chromium|brave|edge|msedge|arc|vivaldi|opera|yandex|dia|comet|helium"


def browser_running(browser: str) -> bool | None:
    """Whether a browser of the session's family runs; None when that cannot be told."""
    if sys.platform == "win32":
        return None
    try:
        listing = subprocess.run(
            ["ps", "-axo", "comm="], capture_output=True, text=True, check=True, timeout=5, errors="replace"
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    family = _FIREFOX if browser.lower().startswith("firefox") else _CHROMIUM
    pattern = re.compile(rf"(?:^|[^a-z])(?:{family})(?:[^a-z]|$)", re.IGNORECASE)
    return any(pattern.search(Path(line.strip()).name) for line in listing.splitlines())


def open_streams(events: list[dict]) -> tuple[set[str], str]:
    """The streams of the latest join that were added and not removed, and the browser's name."""
    join, browser = 0, ""
    streams: dict[int, set[str]] = {}
    for e in events:
        j = e.get("join") if isinstance(e.get("join"), int) else 0
        kind, stream = e.get("type"), e.get("stream")
        join = max(join, j)
        if kind == "session_start":
            browser = str(e.get("browser") or browser)
        elif kind == "stream_added" and isinstance(stream, str):
            streams.setdefault(j, set()).add(stream)
        elif kind == "stream_removed" and isinstance(stream, str):
            streams.setdefault(j, set()).discard(stream)
    return streams.get(join, set()), browser


def _last_audio(session_dir: Path) -> float:
    """When the last chunk was stored (this machine's clock, seconds); 0 without any."""
    newest = 0.0
    streams = session_dir / "streams"
    for pattern in ("*.chunks.jsonl", ".pending/*/*"):
        for path in streams.glob(pattern):
            try:
                newest = max(newest, path.stat().st_mtime)
            except OSError:
                continue
    return newest


@dataclass
class _Watched:
    seen: float  # `_last_audio` as last read
    since: float  # when the silence is counted from
    live: bool = False  # audio arrived while we watched
    alerts: int = 0


class Watchdog:
    def __init__(
        self,
        store: SessionStore,
        *,
        language: Callable[[], str],
        send: Callable[[str, str], object] = notify.send,
        running: Callable[[str], bool | None] = browser_running,
    ) -> None:
        self._store = store
        self._language = language
        self._send = send
        self._running = running
        self._watched: dict[str, _Watched] = {}
        self._last_tick: float | None = None

    def tick(self, now: float) -> None:
        """Look at every recording once. ``now``: wall clock, seconds."""
        slept = self._last_tick is not None and not 0 <= now - self._last_tick <= SLEPT_S
        self._last_tick = now
        recording = {s.id for s in self._store.list(RECENT) if s.state == "recording"}
        for sid in self._watched.keys() - recording:
            del self._watched[sid]  # it ended: nothing was lost at the end, and nobody needs to know
        for sid in recording:
            self._check(sid, now, slept)

    def _check(self, sid: str, now: float, slept: bool) -> None:
        session_dir = self._store.session_dir(sid)
        seen = _last_audio(session_dir)
        w = self._watched.get(sid)
        if w is None:
            self._watched[sid] = _Watched(seen, now)
            return
        if seen != w.seen:
            if w.alerts:
                log.info("session %s: audio is arriving again", sid)
                self._tell("back", now - w.since)
            self._watched[sid] = _Watched(seen, now, live=True)
            return
        if slept:
            w.since = now
            return
        silent = now - w.since
        due = ALERT_AFTER_S if w.alerts == 0 else REMIND_AFTER_S
        if not w.live or w.alerts > 1 or silent < due:
            return
        streams, browser = open_streams(load_events(session_dir))
        if not streams or self._running(browser) is False:
            w.live = False  # nobody is left to record; audio that comes after all makes it live again
            return
        w.alerts += 1
        log.warning("session %s: no audio for %d s while %d stream(s) are open", sid, silent, len(streams))
        self._tell("lost" if w.alerts == 1 else "still", silent)

    def _tell(self, what: str, seconds: float) -> None:
        ru = self._language() == "ru"
        title, body = TEXTS["ru" if ru else "en"][what]
        minutes = max(1, round(seconds / 60))
        length = f"{minutes} {'мин' if ru else 'min'}"
        if seconds < 90:
            length = f"{round(seconds)} {'с' if ru else 's'}"
        self._send(title, body.format(seconds=round(seconds), minutes=minutes, length=length))


def start(store: SessionStore, language: Callable[[], str], tick_s: float = TICK_S) -> Callable[[], None]:
    """Watch in a background thread; returns the function that stops it."""
    stop = threading.Event()
    watchdog = Watchdog(store, language=language)

    def loop() -> None:
        while not stop.wait(tick_s):
            try:
                watchdog.tick(time.time())
            except Exception:
                log.exception("the recording watchdog failed")

    thread = threading.Thread(target=loop, name="pleed-watchdog", daemon=True)
    thread.start()

    def stop_watchdog() -> None:
        stop.set()
        thread.join(timeout=2)

    return stop_watchdog
