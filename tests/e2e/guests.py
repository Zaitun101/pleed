#!/usr/bin/env python3
"""Scripted call guests (Анна, Борис) for Meet, Telemost, Zoom: one Chromium each, the guest's wav as the microphone.

Usage: uv run guests.py <meet|telemost|zoom-url> [--seconds N] [--names Анна,Борис]
       (first time: uv run playwright install chromium; wavs: uv run make_audio.py)
       The platform comes from the link. Discord has no scripted guests (automating a user account is a
       self-bot); it is tested by hand, see the checklist.

Each guest opens the Meet link in its own headful Chromium (fake camera and microphone, the guest's wav as
the microphone), types its name, mutes the microphone and knocks. The host admits the guests by hand.
When every guest is in, each one checks that its microphone is still off (Meet may drop the lobby mute when
it admits the guest) and mutes it if not. Only when every guest's microphone state is known does the script
clock start: the microphones are turned on (so every wav plays from its start, whatever the admit delay was)
and `GO` is printed, which is when the owner starts his cues.
The guests leave after --seconds from GO, or on Ctrl-C.

«In the call» means admitted WITH MEDIA on every platform: the platform's own in-call UI is shown and a
passive RTCPeerConnection observer (fakemic.peer_watch_script, injected into every frame) reports a connected
peer connection; Telemost's toolbar, for one, is also rendered in the waiting room. Until every guest is in,
the «admit them» hint is repeated every 20 s with the names still waiting, and GO waits.

Telemost and Zoom guests have no mute gate: their microphone is a fake one (fakemic.py) that is silent until
GO, when `__pleedStart()` is called in every frame and each wav plays from its start. Telemost guests
open /private-join/<id> directly (the call lives there) and turn the camera off; Zoom guests use the web
client (app.zoom.us/wc/<id>/join) and stop with a clear message on a captcha or the anti-bot wall.
In all cases the host admits the guests by hand.

The wavs loop: if Meet keeps the capture device open while muted, they play from the lobby instead
and the timeline is shifted. Attribution is graded by the labels in the phrases, so that still grades.
"""

from __future__ import annotations

import argparse
import contextlib
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import fakemic
import telemost
import zoom
from scriptfile import DEFAULT_SCRIPT, end_s, load_script

HERE = Path(__file__).resolve().parent
AUDIO = HERE / "audio"
GUEST_FILES = {"Анна": "anna.wav", "Борис": "boris.wav"}

NAME_BOX = re.compile(r"your name|ваше имя|имя", re.I)
MIC_OFF = re.compile(r"turn off microphone|отключить микрофон|выключить микрофон", re.I)
MIC_ON = re.compile(r"turn on microphone|включить микрофон", re.I)
JOIN = re.compile(r"^(ask to join|join now|join anyway|попросить присоединиться|присоединиться|принять участие)$", re.I)
LOBBY = re.compile(r"please wait until|asking to be let in|someone will let you in|подождите|попросили", re.I)
LEAVE = re.compile(r"leave call|покинуть|выйти из", re.I)
GOT_IT = re.compile(r"^(got it|dismiss|понятно|закрыть)$", re.I)
# newer Meet lobby: the name box appears only after choosing to join without a Google account
AS_GUEST = re.compile(r"^(continue as guest|продолжить как гость|продолжить в качестве гостя)$", re.I)
STEP_TIMEOUT_MS = 30_000
STAY_S = end_s(load_script(DEFAULT_SCRIPT)) + 10

Platform = Literal["meet", "telemost", "zoom"]
PLATFORM_URLS: dict[Platform, re.Pattern[str]] = {
    "meet": re.compile(r"^https://meet\.google\.com/[a-z0-9-]+"),
    "telemost": re.compile(r"^https://telemost(?:\.360)?\.yandex\.(?:ru|com)/(?:j|private-join)/\d+"),
    "zoom": re.compile(r"^https://(?:[a-z0-9-]+\.)*zoom\.us/(?:j|wc)/\d+", re.I),
}


def platform_of(url: str) -> Platform:
    """Which call platform a link belongs to; ValueError for anything else."""
    for platform, pattern in PLATFORM_URLS.items():
        if pattern.match(url):
            return platform
    raise ValueError(f"unknown meeting link (Meet, Telemost or Zoom expected): {url!r}")


ADMIT_HINT: dict[Platform, str] = {
    "meet": "admit them in Meet (people icon > Admit)",
    "telemost": "admit them in Telemost (waiting room > Admit)",
    "zoom": "admit them in Zoom (Participants > Admit)",
}


ADMIT_HINT_EVERY_S = 20


def log(who: str, *message: object) -> None:
    print(time.strftime("%H:%M:%S"), f"[{who}]", *message, flush=True)


def wait_for_admission(guests: list[Guest], hint: str, every_s: float = ADMIT_HINT_EVERY_S) -> None:
    """Block until every guest is in (or failed), repeating the «admit them» hint every `every_s` with who still waits."""
    next_hint = 0.0
    while True:
        waiting = [g for g in guests if not g.admitted.is_set()]
        if not waiting:
            return
        now = time.monotonic()
        if now >= next_hint:
            log("guests", f"{hint}; still waiting: {', '.join(g.name for g in waiting)}")
            next_hint = now + every_s
        waiting[0].admitted.wait(min(1.0, max(next_hint - now, 0.0)))


@dataclass
class Guest:
    name: str
    wav: Path
    url: str
    mic_gate: bool
    admit_timeout_s: int
    stop: threading.Event
    go: threading.Event
    admitted: threading.Event = field(default_factory=threading.Event)
    failed: bool = False
    #: "off" | "on" | "unknown" once the guest is in the call (set before `admitted`); None until then
    mic_state: str | None = None

    @property
    def platform(self) -> Platform:
        return platform_of(self.url)

    def run(self) -> None:
        from playwright.sync_api import sync_playwright

        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(
                    headless=False,
                    # Zoom shows "Automated bots aren't allowed" to Playwright's bundled Chromium; installed Chrome passes
                    **({"channel": "chrome"} if self.platform == "zoom" else {}),
                    # Meet refuses browsers that announce automation ("You can't join this video call")
                    ignore_default_args=["--enable-automation"],
                    args=[
                        "--disable-blink-features=AutomationControlled",
                        "--use-fake-ui-for-media-stream",
                        "--use-fake-device-for-media-stream",
                        # Meet: the wav is Chrome's fake capture; Telemost and Zoom get it through fakemic.py
                        *([f"--use-file-for-fake-audio-capture={self.wav}"] if self.platform == "meet" else []),
                        "--lang=en-US",
                        "--autoplay-policy=no-user-gesture-required",
                    ],
                )
                try:
                    self._session(browser)
                finally:
                    browser.close()
        except Exception as exc:  # one broken guest must not hide the others' logs
            log(self.name, "FAILED:", str(exc).splitlines()[0] if str(exc) else type(exc).__name__)
            self.failed = True
        finally:
            self.admitted.set()  # never leave main waiting on a dead guest

    def _session(self, browser) -> None:
        context = browser.new_context(
            locale="en-US",
            permissions=["microphone", "camera"],
            viewport={"width": 900, "height": 640},
            # Telemost and Zoom fetch the guest wav from inside the call page: its CSP connect-src must not block it
            bypass_csp=self.platform != "meet",
        )
        # on every platform: «in the call» needs a connected peer connection, not just the platform's own UI
        context.add_init_script(fakemic.peer_watch_script())
        if self.platform != "meet":
            self._fake_microphone(context)
        page = context.new_page()
        if self.platform != "meet":
            self._platform_session(page)
            return
        page.goto(self.url)
        log(self.name, "opened the meeting page")
        self._dismiss_tips(page)
        self._type_name(page)
        if self.mic_gate:
            self._click(page, MIC_OFF, "microphone muted in the lobby", quiet=True)
        since = fakemic.mark_now(page)  # only a peer connection created after the knock counts as media
        page.get_by_role("button", name=JOIN).first.click(timeout=STEP_TIMEOUT_MS)
        log(self.name, "knocked; waiting for the host to admit")
        leave = page.get_by_role("button", name=LEAVE)
        deadline = time.time() + self.admit_timeout_s
        lobby = page.get_by_text(LOBBY)
        said = False
        # the lobby screen has its own hang-up button: in the call = hang-up present, no lobby text, media connected
        # (Meet's peer connection exists in the main frame: unverified; pin at the next live run)
        while True:
            ui, reports = self._meet_state(page, leave, lobby, since)
            if fakemic.admitted_with_media(ui, fakemic.connected_frames(reports)):
                break
            if ui and not said:
                said = True
                log(self.name, "call UI shown, waiting for media:", fakemic.describe_peers(reports))
            if self.stop.is_set() or time.time() > deadline:
                if self.stop.is_set():
                    raise RuntimeError("stopped before admit")
                raise RuntimeError(
                    "not admitted in time"
                    + (f" (the call UI is shown but no media is connected: {fakemic.describe_peers(reports)})" if ui else "")
                )
            time.sleep(1)
        log(self.name, "in the call")
        if self.mic_gate:
            self.mic_state = self._ensure_muted(page)
        else:
            self.mic_state = "unknown"  # no gate: the microphone was never touched
        self.admitted.set()  # only now: the main thread logs GO when every mic state is known
        while not self.go.wait(1):
            if self.stop.is_set():
                break
        if self.mic_gate and not self.stop.is_set():
            self._unmute(page)
        while not self.stop.wait(1):
            pass
        try:
            leave.first.click(timeout=3000)
            log(self.name, "left the call")
        except Exception:
            log(self.name, "closing the browser")

    @staticmethod
    def _meet_state(page, leave, lobby, since: float) -> tuple[bool, list[dict]]:
        """(the call UI is shown, the per-frame peer reports); the reports are read only once the UI is shown."""
        ui = bool(leave.count()) and not lobby.count()
        return ui, fakemic.peer_reports(page, since) if ui else []

    def _fake_microphone(self, context) -> None:
        wav = self.wav.read_bytes()
        context.route(
            fakemic.WAV_ROUTE,
            lambda route: route.fulfill(
                status=200, body=wav, content_type="audio/wav", headers={"Access-Control-Allow-Origin": "*"}
            ),
        )
        context.add_init_script(fakemic.fake_mic_script())  # runs in every frame, the call may be in an iframe

    def _platform_session(self, page) -> None:
        """Telemost / Zoom: join (the host admits by hand), wait for GO, start the wav everywhere, stay."""
        if self.platform == "telemost":
            page.goto(telemost.private_join_url(self.url))
            log(self.name, "opened the meeting page")
            telemost.join(page, self.name, self.admit_timeout_s)
            leave = telemost.LEAVE
        else:
            page.goto(zoom.web_join_url(self.url))
            log(self.name, "opened the meeting page")
            zoom.join(page, self.name, self.admit_timeout_s)
            leave = None  # Zoom asks to confirm; closing the browser is enough
        log(self.name, "in the call")
        self.mic_state = "unknown"  # the fake microphone is silent until GO
        self.admitted.set()
        while not self.go.wait(1):
            if self.stop.is_set():
                break
        if not self.stop.is_set():
            started = fakemic.start_in_every_frame(page)
            if started:
                log(self.name, f"microphone on: the wav starts now ({started} frame(s))")
            else:
                log(self.name, "WARNING: no frame took the wav; this guest is silent")
        while not self.stop.wait(1):
            pass
        if leave:
            try:
                page.locator(leave).first.click(timeout=3000)
                log(self.name, "left the call")
                return
            except Exception:
                pass
        log(self.name, "closing the browser")

    def _type_name(self, page) -> None:
        # Meet re-renders the lobby while it loads and can eat a fill: type, read back, retry
        for attempt in range(1, 6):
            try:
                self._dismiss_tips(page)
                box = page.get_by_role("textbox", name=NAME_BOX)
                box = box.first if box.count() else page.get_by_role("textbox").first
                box.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
                self._dismiss_tips(page)
                box.fill(self.name, timeout=5000)
                time.sleep(1)
                if box.input_value(timeout=2000) == self.name:
                    log(self.name, "name typed")
                    return
            except Exception as exc:
                last = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
                log(self.name, f"name attempt {attempt} failed: {last}")
        raise RuntimeError("could not type the name in the lobby")

    def _mic_state(self, page) -> str:
        """ "on" when the call offers to turn the microphone off, "off" when it offers to turn it on."""
        if page.get_by_role("button", name=MIC_OFF).count():
            return "on"
        if page.get_by_role("button", name=MIC_ON).count():
            return "off"
        return "unknown"

    def _ensure_muted(self, page) -> str:
        """Meet may drop the lobby mute when it admits the guest: read the state back, mute if needed.

        Returns the final state ("off", "on" or "unknown"); never raises."""
        state = "unknown"
        for attempt in range(1, 7):
            self._dismiss_tips(page)
            state = self._mic_state(page)
            if state == "off":
                log(self.name, "microphone is off in the call" + ("" if attempt == 1 else f" (after {attempt - 1} fixes)"))
                return state
            if state == "on":
                log(self.name, "microphone came on at admission: muting it")
                with contextlib.suppress(Exception):
                    if attempt <= 3:
                        page.get_by_role("button", name=MIC_OFF).first.click(timeout=3000)
                    else:
                        page.keyboard.press("Meta+d" if sys.platform == "darwin" else "Control+d")
            time.sleep(1)  # unknown: the call controls are still rendering
        state = self._mic_state(page)
        log(self.name, f"WARNING: microphone state after the checks: {state}" + ("; it may play early" if state == "on" else ""))
        return state

    def _unmute(self, page) -> None:
        # a tip bubble or the join animation can hide the button: retry, then the Meet shortcut, read back each time
        mic_on = page.get_by_role("button", name=MIC_ON)
        for attempt in range(1, 6):
            self._dismiss_tips(page)
            with contextlib.suppress(Exception):
                if attempt <= 3:
                    mic_on.first.click(timeout=3000)
                else:
                    page.keyboard.press("Meta+d" if sys.platform == "darwin" else "Control+d")
            time.sleep(1)
            if not mic_on.count():
                log(self.name, f"microphone on: the wav starts now (attempt {attempt})")
                return
        log(self.name, "WARNING: microphone still off; this guest is silent")

    @staticmethod
    def _dismiss_tips(page) -> None:
        with contextlib.suppress(Exception):
            page.get_by_role("button", name=GOT_IT).first.click(timeout=2000)
        with contextlib.suppress(Exception):
            page.get_by_text(AS_GUEST).first.click(timeout=2000)

    def _click(self, page, label: re.Pattern[str], done: str, quiet: bool = False) -> None:
        try:
            page.get_by_role("button", name=label).first.click(timeout=5000)
            log(self.name, done)
        except Exception:
            log(self.name, f"WARNING: could not find the button for '{done}'" + ("" if quiet else "; timeline may be off"))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description="Scripted call guests for Meet, Telemost and Zoom (Chromium, fake microphone from a wav)."
    )
    ap.add_argument("url", help="the Meet, Telemost or Zoom link the host (the owner) shares")
    ap.add_argument(
        "--seconds", type=int, default=STAY_S, help=f"how long to stay after GO (default {STAY_S}: the script's end plus 10 s)"
    )
    ap.add_argument("--names", default=",".join(GUEST_FILES), help="comma-separated guests (default Анна,Борис)")
    ap.add_argument("--audio-dir", type=Path, default=AUDIO)
    ap.add_argument("--admit-timeout", type=int, default=300, help="seconds to wait for the host to admit a guest")
    ap.add_argument("--no-mic-gate", action="store_true", help="Meet only: do not mute in the lobby and unmute at GO")
    args = ap.parse_args(argv)
    try:
        args.platform = platform_of(args.url)
    except ValueError:
        ap.error(
            "the url must look like https://meet.google.com/abc-defg-hij, https://telemost.yandex.ru/j/<id> "
            "or https://zoom.us/j/<id>"
        )
    args.guests = [n.strip() for n in args.names.split(",") if n.strip()]
    unknown = [n for n in args.guests if n not in GUEST_FILES]
    if unknown or not args.guests:
        ap.error(f"known guests: {', '.join(GUEST_FILES)}; got {args.names!r}")
    return args


def main(argv: list[str] | None = None) -> int:
    # A Windows console or pipe defaults to the ANSI code page; names are Cyrillic.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = parse_args(argv)
    wavs = {n: args.audio_dir / GUEST_FILES[n] for n in args.guests}
    missing = [str(w) for w in wavs.values() if not w.is_file()]
    if missing:
        print("guests: missing audio (run `uv run make_audio.py` on the Mac first):", *missing, sep="\n  ", file=sys.stderr)
        return 1
    stop, go = threading.Event(), threading.Event()
    mic_gate = args.platform == "meet" and not args.no_mic_gate
    guests = [Guest(n, wavs[n], args.url, mic_gate, args.admit_timeout, stop, go) for n in args.guests]
    threads = [threading.Thread(target=g.run, name=g.name, daemon=True) for g in guests]
    try:
        for thread in threads:
            thread.start()
            time.sleep(3)  # Chromium launches one at a time, the host sees the knocks one by one
        wait_for_admission(guests, ADMIT_HINT[args.platform])
        ready = [g for g in guests if not g.failed]
        if not ready:
            log("guests", "nobody got in")
            return 1
        log("guests", "in the call:", ", ".join(f"{g.name} (mic {g.mic_state})" for g in ready))
        loud = [g.name for g in ready if g.mic_state == "on"]
        if loud:
            log("guests", "WARNING: microphone still on for", ", ".join(loud), "- its wav may be playing already")
        go.set()
        log("guests", f"GO  (script clock starts now; guests stay {args.seconds} s)")
        stop.wait(args.seconds)
    except KeyboardInterrupt:
        log("guests", "Ctrl-C: leaving")
    finally:
        stop.set()
        for thread in threads:
            thread.join(timeout=20)
        log("guests", "done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
