"""Telemost and Zoom guests: URLs, the fake microphone script and the join flows. No browser, fake pages."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from types import SimpleNamespace

import pytest

import fakemic
import guests
import telemost
import zoom

# --- fakes ---------------------------------------------------------------------------------------------------


class FakeElement:
    """A locator: `key` is a selector string, a regex, or ("role", role)."""

    def __init__(self, page: FakePage, key):
        self.page, self.key = page, key

    @property
    def first(self) -> FakeElement:
        return self

    def count(self) -> int:
        return int(self.is_visible())

    def is_visible(self) -> bool:
        return self.key in self.page.present

    def wait_for(self, state: str = "visible", timeout: int = 0) -> None:
        if not self.is_visible():
            raise RuntimeError(f"timeout waiting for {self.key!r}")

    def click(self, timeout: int = 0) -> None:
        self.wait_for()
        self.page.events.append(("click", self.key))
        self.page.on_click(self.key)

    def fill(self, value: str, timeout: int = 0) -> None:
        self.wait_for()
        self.page.events.append(("fill", self.key, value))

    def inner_text(self, timeout: int = 0) -> str:
        return self.page.body_text


class FakePage:
    """A page and, at once, its own frame: `frames` is the page plus its `children` (each a FakePage too).

    `connected` is whether this frame has a peer connection that connected after the join click (the fake clock says
    the click happened at MARK_MS, the PC connected at MEDIA_MS); `pcs` are further (created_ms, first_connected_ms or
    None) peer connections, connected now when they have a time; `observer=False` is a frame the init script did not
    reach."""

    MARK_MS = 5000.0
    MEDIA_MS = 6000.0

    def __init__(
        self,
        present=(),
        body_text: str = "",
        on_click: Callable[[object], None] | None = None,
        connected: bool = True,
        children: list[FakePage] | None = None,
        pcs: list[tuple[float, bool]] | None = None,
        observer: bool = True,
        url: str = "https://zoom.test/wc/1/join?pwd=secret#x",
    ):
        self.present = set(present)
        self.body_text = body_text
        self.connected = connected
        self.children = children or []
        self.pcs = pcs or []
        self.observer = observer
        self.url = url
        self.events: list[tuple] = []
        self.reloads = 0
        self._on_click = on_click

    @property
    def frames(self) -> list[FakePage]:
        return [self, *self.children]

    def evaluate(self, expression: str, arg=None):
        if "timeOrigin" in expression:
            return self.MARK_MS
        assert "__pleedPeers" in expression
        if not self.observer:
            return None
        since = arg or 0.0
        pcs = [*self.pcs, *([(self.MEDIA_MS, self.MEDIA_MS)] if self.connected else [])]

        def rel(t: float) -> str:
            return f"{t - since:+.0f}ms"

        return {
            "total": len(pcs),
            "connected": sum(1 for _, at in pcs if at is not None and at >= since),
            "states": [
                f"{'connected' if at is not None else 'new'}/x "
                f"(created {rel(created)}, connected {'never' if at is None else rel(at)})"
                for created, at in pcs
            ],
        }

    def on_click(self, key) -> None:
        if self._on_click:
            self._on_click(key)

    def locator(self, selector: str) -> FakeElement:
        return FakeElement(self, selector)

    def get_by_text(self, pattern: re.Pattern[str]) -> FakeElement:
        return FakeElement(self, pattern)

    def get_by_role(self, role: str, name: re.Pattern[str] | None = None) -> FakeElement:
        return FakeElement(self, (role, name))

    def reload(self) -> None:
        self.reloads += 1
        self.events.append(("reload",))


class Clock:
    """time.monotonic / time.sleep replacement: sleeping advances the clock."""

    def __init__(self):
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def fake_time(monkeypatch, module) -> Clock:
    clock = Clock()
    monkeypatch.setattr(module.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(module.time, "sleep", clock.sleep)
    return clock


# --- platform and URLs -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "platform"),
    [
        ("https://meet.google.com/abc-defg-hij", "meet"),
        ("https://telemost.yandex.ru/j/12345678901234", "telemost"),
        ("https://telemost.360.yandex.ru/j/12345678901234", "telemost"),
        ("https://zoom.us/j/12345678901?pwd=Abc123", "zoom"),
        ("https://us05web.zoom.us/j/12345678901?pwd=Abc123", "zoom"),
    ],
)
def test_platform_from_url(url, platform):
    assert guests.platform_of(url) == platform
    assert guests.parse_args([url]).platform == platform


@pytest.mark.parametrize("url", ["https://example.com/j/123", "https://discord.com/channels/1/2", "meet.google.com/abc"])
def test_an_unknown_link_is_an_argparse_error(url, capsys):
    with pytest.raises(ValueError):
        guests.platform_of(url)
    with pytest.raises(SystemExit):
        guests.parse_args([url])
    assert "the url must look like" in capsys.readouterr().err


def test_private_join_url_keeps_the_host():
    assert (
        telemost.private_join_url("https://telemost.yandex.ru/j/12345678901234")
        == "https://telemost.yandex.ru/private-join/12345678901234"
    )
    assert (
        telemost.private_join_url("https://telemost.360.yandex.ru/j/12345678901234?x=1")
        == "https://telemost.360.yandex.ru/private-join/12345678901234"
    )
    already = "https://telemost.yandex.ru/private-join/12345678901234"
    assert telemost.private_join_url(already) == already
    with pytest.raises(ValueError):
        telemost.private_join_url("https://telemost.yandex.ru/")


def test_web_join_url_keeps_pwd():
    want = "https://app.zoom.us/wc/12345678901/join?pwd=Abc123.def"
    assert zoom.web_join_url("https://zoom.us/j/12345678901?pwd=Abc123.def") == want
    assert zoom.web_join_url("https://us05web.zoom.us/j/12345678901?uname=x&pwd=Abc123.def") == want
    assert zoom.web_join_url("zoom.us/j/12345678901?pwd=Abc123.def") == want
    assert zoom.web_join_url("https://app.zoom.us/wc/12345678901/join?pwd=Abc123.def") == want
    assert zoom.web_join_url("https://zoom.us/j/12345678901") == "https://app.zoom.us/wc/12345678901/join"
    with pytest.raises(ValueError):
        zoom.web_join_url("https://example.com/j/1")


def test_only_meet_guests_have_the_mic_gate(monkeypatch, tmp_path):
    for name in ("anna.wav", "boris.wav"):
        (tmp_path / name).write_bytes(b"x")
    seen: list[tuple[str, bool]] = []

    def fake_run(self: guests.Guest) -> None:
        seen.append((self.platform, self.mic_gate))
        self.mic_state = "unknown"
        self.admitted.set()

    monkeypatch.setattr(guests.Guest, "run", fake_run)
    monkeypatch.setattr(guests.time, "sleep", lambda s: None)
    for url in ("https://meet.google.com/abc-defg-hij", "https://telemost.yandex.ru/j/1234", "https://zoom.us/j/1234"):
        assert guests.main([url, "--audio-dir", str(tmp_path), "--seconds", "0"]) == 0
    assert seen[::2] == [("meet", True), ("telemost", False), ("zoom", False)]


# --- the fake microphone ------------------------------------------------------------------------------------------


def test_fake_mic_script_names_the_route_and_the_start_hook():
    script = fakemic.fake_mic_script()
    assert fakemic.WAV_ROUTE == "https://pleed.invalid/guest.wav"
    assert '"https://pleed.invalid/guest.wav"' in script
    assert "__pleedStart" in script
    assert "getUserMedia" in script
    assert '"https://other.invalid/x.wav"' in fakemic.fake_mic_script("https://other.invalid/x.wav")


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_fake_mic_script_is_valid_javascript(tmp_path):
    source = tmp_path / "fakemic.js"
    source.write_text(fakemic.fake_mic_script())
    done = subprocess.run(["node", "--check", str(source)], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr


def test_the_start_hook_is_called_in_every_frame_that_has_it():
    class Frame:
        def __init__(self, has_hook: bool, broken: bool = False):
            self.has_hook, self.broken, self.calls = has_hook, broken, 0

        def evaluate(self, expression: str):
            if self.broken:
                raise RuntimeError("frame was detached")
            assert "__pleedStart" in expression
            self.calls += 1
            return self.has_hook

    class Page:
        frames = [Frame(True), Frame(True), Frame(False), Frame(True, broken=True)]

    assert fakemic.start_in_every_frame(Page) == 2
    assert [f.calls for f in Page.frames] == [1, 1, 1, 0]


# --- the peer-connection observer and «in the call» ---------------------------------------------------------------


def test_peer_watch_script_names_the_hook_and_stays_passive():
    script = fakemic.peer_watch_script()
    assert fakemic.PEERS_HOOK == "__pleedPeers"
    assert '"__pleedPeers"' in script
    assert "extends Native" in script
    assert script.count("addEventListener") == 2  # read-only state-change listeners, for the first-connected timestamp


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_peer_watch_script_is_valid_javascript(tmp_path):
    source = tmp_path / "peerwatch.js"
    source.write_text(fakemic.peer_watch_script())
    done = subprocess.run(["node", "--check", str(source)], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_peer_watch_script_reports_connected_peers_and_changes_nothing(tmp_path):
    """Runs the real script in node against a fake RTCPeerConnection."""
    harness = tmp_path / "harness.js"
    harness.write_text(
        """
const window = {};
class RTCPeerConnection extends EventTarget {
  constructor(config) {
    super(); this.config = config; this.connectionState = "new"; this.iceConnectionState = "new"; }
  static generateCertificate() { return "cert"; }
  hello() { return "native"; }
}
window.RTCPeerConnection = RTCPeerConnection;
window.webkitRTCPeerConnection = RTCPeerConnection;
"""
        + fakemic.peer_watch_script()
        + """
const report = () => window.__pleedPeers();
const out = {};
out.none = report();
const a = new window.RTCPeerConnection({iceServers: []});
const b = new window.webkitRTCPeerConnection();
out.fresh = report();
out.behaviour = [a instanceof RTCPeerConnection, a.hello(), a.config.iceServers.length,
  window.RTCPeerConnection.generateCertificate(), window.RTCPeerConnection.name];
a.connectionState = "connecting";
a.iceConnectionState = "checking";
out.connecting = report();
a.connectionState = "connected";
out.connected_state = report();
a.connectionState = "new";
a.iceConnectionState = "completed";
out.ice_completed = report();
a.connectionState = "closed";
a.iceConnectionState = "closed";
out.closed = report();
b.connectionState = "connected";
out.other = report();
console.log(JSON.stringify(out));
"""
    )
    done = subprocess.run(["node", str(harness)], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out["none"] == {"total": 0, "connected": 0, "states": []}
    assert (out["fresh"]["total"], out["fresh"]["connected"]) == (2, 0)
    assert out["fresh"]["states"] == ["new/new", "new/new"]
    assert out["behaviour"] == [True, "native", 0, "cert", "RTCPeerConnection"]
    assert out["connecting"]["connected"] == 0
    assert out["connected_state"]["connected"] == 1
    assert out["ice_completed"]["connected"] == 1
    assert (out["closed"]["total"], out["closed"]["connected"]) == (1, 0)  # the closed connection is forgotten
    assert (out["other"]["total"], out["other"]["connected"]) == (1, 1)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_peer_watch_counts_only_peers_that_connected_after_since(tmp_path):
    """Judged by the moment a PC first connected, not by its creation: a PC already connected before the join click
    (prejoin page, waiting room) is not media; one created earlier that connects after the click is."""
    harness = tmp_path / "since.js"
    harness.write_text(
        """
const window = {};
class RTCPeerConnection extends EventTarget {
  constructor() { super(); this.connectionState = "new"; this.iceConnectionState = "new"; }
}
window.RTCPeerConnection = RTCPeerConnection;
"""
        + fakemic.peer_watch_script()
        + """
const sleep = (ms) => { const end = performance.now() + ms; while (performance.now() < end) {} };
const now = () => performance.timeOrigin + performance.now();
const up = (pc, state) => { pc.connectionState = state; pc.dispatchEvent(new Event("connectionstatechange")); };
const old = new window.RTCPeerConnection();
const late = new window.RTCPeerConnection();   // created before the click, connects after it
const polled = new window.RTCPeerConnection(); // connects after the click but fires no event
up(old, "connected");
sleep(5);
const since = now();
sleep(5);
const out = {};
out.before = window.__pleedPeers(since);
out.all = window.__pleedPeers();
up(late, "connected");
out.late_up = window.__pleedPeers(since);
polled.iceConnectionState = "completed";
out.polled_up = window.__pleedPeers(since);
sleep(5);
const fresh = new window.RTCPeerConnection();  // created and connected after the click
up(fresh, "connected");
out.fresh_up = window.__pleedPeers(since);
old.connectionState = "disconnected";  // a PC that connected before the click and is down now never counts
out.old_down = window.__pleedPeers(since);
console.log(JSON.stringify(out));
"""
    )
    done = subprocess.run(["node", str(harness)], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert (out["before"]["total"], out["before"]["connected"]) == (3, 0)  # `old` is connected, but before the click
    assert re.fullmatch(r"connected/new \(created -\d+ms, connected -\d+ms\)", out["before"]["states"][0])
    assert re.fullmatch(r"new/new \(created -\d+ms, connected never\)", out["before"]["states"][1])
    assert out["all"]["connected"] == 1  # no `since`: everything counts
    assert out["late_up"]["connected"] == 1
    assert re.fullmatch(r"connected/new \(created -\d+ms, connected \+\d+ms\)", out["late_up"]["states"][1])
    assert out["polled_up"]["connected"] == 2  # the poll fills in a missed event
    assert out["fresh_up"]["connected"] == 3
    assert out["old_down"]["connected"] == 3


class ReportFrame:
    def __init__(self, report=None, broken=False, url="https://zoom.test/wc/1/join?pwd=secret"):
        self.report, self.broken, self.url, self.seen = report, broken, url, []

    def evaluate(self, expression: str, arg=None):
        if self.broken:
            raise RuntimeError("frame was detached")
        assert "__pleedPeers" in expression
        self.seen.append(arg)
        return self.report


def test_connected_peer_frames_counts_frames_with_a_connected_peer():
    class Page:
        frames = [
            ReportFrame({"total": 1, "connected": 1, "states": []}),
            ReportFrame({"total": 2, "connected": 0, "states": []}),
            ReportFrame(None),  # no observer in this frame
            ReportFrame(broken=True),
            ReportFrame({"total": 1, "connected": 3, "states": []}),
        ]

    assert fakemic.connected_peer_frames(Page) == 2
    assert fakemic.connected_peer_frames(type("Empty", (), {"frames": []})) == 0


def test_peer_reports_pass_since_and_strip_the_url():
    frames = [ReportFrame({"total": 1, "connected": 0, "states": ["new/new"]}), ReportFrame(None, url="about:blank")]
    page = type("P", (), {"frames": frames})
    reports = fakemic.peer_reports(page, 1234.5)
    assert [f.seen for f in frames] == [[1234.5], [1234.5]]
    assert reports == [
        {"url": "https://zoom.test/wc/1/join", "total": 1, "connected": 0, "states": ["new/new"]},  # no ?pwd=
        {"url": "about:blank", "observer": False},
    ]


def test_mark_now_reads_the_page_clock_and_falls_back_to_this_machine():
    assert fakemic.mark_now(FakePage()) == FakePage.MARK_MS

    class Navigating:
        def evaluate(self, expression):
            raise RuntimeError("navigating")

    assert abs(fakemic.mark_now(Navigating()) - time.time() * 1000) < 5000


def test_describe_peers_lists_every_frame():
    text = fakemic.describe_peers(
        [
            {"url": "https://a.test/x", "total": 2, "connected": 0, "states": ["new/new", "connecting/checking"]},
            {"url": "https://b.test/y", "observer": False},
        ]
    )
    assert text == ("https://a.test/x: 2 peer(s), 0 connected [new/new, connecting/checking]; https://b.test/y: no observer")
    assert fakemic.describe_peers([]) == "no frames readable"


@pytest.mark.parametrize(
    ("ui", "frames", "admitted"), [(True, 1, True), (True, 3, True), (True, 0, False), (False, 2, False), (False, 0, False)]
)
def test_in_the_call_needs_both_the_ui_and_a_connected_peer(ui, frames, admitted):
    assert fakemic.admitted_with_media(ui, frames) is admitted


def test_meet_guest_is_admitted_only_with_the_ui_and_a_connected_peer():
    leave, lobby = ("button", "leave"), re.compile("lobby")
    cases = [  # (leave button, lobby text, peer connected) -> admitted
        ({leave}, set(), True, True),
        ({leave}, set(), False, False),  # in the UI but no media yet
        ({leave}, {lobby}, True, False),  # the lobby's own hang-up button
        (set(), set(), True, False),
    ]
    for present_leave, present_lobby, connected, want in cases:
        page = FakePage(present=present_leave | present_lobby, connected=connected)
        ui, reports = guests.Guest._meet_state(page, FakeElement(page, leave), FakeElement(page, lobby), FakePage.MARK_MS)
        assert fakemic.admitted_with_media(ui, fakemic.connected_frames(reports)) is want


def test_every_platform_gets_the_peer_observer_and_only_non_meet_the_fake_mic(monkeypatch):
    scripts: list[str] = []

    class Context:
        def route(self, pattern, handler):
            pass

        def add_init_script(self, script):
            scripts.append(script)

        def new_page(self):
            raise StopIteration

    class Browser:
        def new_context(self, **kwargs):
            return Context()

    for url, fake_mic in (
        ("https://meet.google.com/abc-defg-hij", False),
        ("https://telemost.yandex.ru/j/12345678901234", True),
        ("https://zoom.us/j/12345678901", True),
    ):
        scripts.clear()
        guest = guests.Guest("Анна", guests.AUDIO / "anna.wav", url, False, 5, threading.Event(), threading.Event())
        monkeypatch.setattr(type(guest.wav), "read_bytes", lambda self: b"x")
        with pytest.raises(StopIteration):
            guest._session(Browser())
        assert fakemic.peer_watch_script() in scripts
        assert (fakemic.fake_mic_script() in scripts) is fake_mic


# --- the «admit them» hint -------------------------------------------------------------------------------------------


class FakeEvent:
    """threading.Event on the fake clock: set at `set_at`; wait() sleeps the timeout."""

    def __init__(self, clock: Clock, set_at: float | None):
        self.clock, self.set_at = clock, set_at

    def is_set(self) -> bool:
        return self.set_at is not None and self.clock.now >= self.set_at

    def wait(self, timeout: float | None = None) -> bool:
        self.clock.sleep(timeout or 0)
        return self.is_set()


def test_the_admit_hint_repeats_with_the_guests_still_waiting(monkeypatch, capsys):
    clock = Clock()
    monkeypatch.setattr(guests.time, "monotonic", clock.monotonic)
    start = clock.now
    people = [
        SimpleNamespace(name="Анна", admitted=FakeEvent(clock, start + 30)),
        SimpleNamespace(name="Борис", admitted=FakeEvent(clock, start + 65)),
    ]
    guests.wait_for_admission(people, "admit them in Telemost", every_s=20)
    hints = [line.split("] ", 1)[1] for line in capsys.readouterr().out.splitlines()]
    assert hints == [
        "admit them in Telemost; still waiting: Анна, Борис",  # at once
        "admit them in Telemost; still waiting: Анна, Борис",  # +20 s
        "admit them in Telemost; still waiting: Борис",  # +40 s: Анна is in
        "admit them in Telemost; still waiting: Борис",  # +60 s
    ]
    assert 65 <= clock.now - start < 67  # returned as soon as the last guest was in


def test_the_admit_hint_is_silent_when_everybody_is_in_already(monkeypatch, capsys):
    clock = Clock()
    monkeypatch.setattr(guests.time, "monotonic", clock.monotonic)
    people = [SimpleNamespace(name="Анна", admitted=FakeEvent(clock, clock.now))]
    guests.wait_for_admission(people, "admit them", every_s=20)
    assert capsys.readouterr().out == ""


# --- Telemost ------------------------------------------------------------------------------------------------------


def test_telemost_join_clicks_in_order_and_waits_for_the_toolbar(monkeypatch):
    fake_time(monkeypatch, telemost)
    textbox = ("textbox", None)
    camera = ("button", telemost.CAMERA_OFF)

    def on_click(key):
        if key == telemost.ENTER:
            page.present.add(telemost.TOOLBAR)

    page = FakePage(
        present={telemost.CONTINUE_IN_BROWSER, telemost.ONBOARDING_CONFIRM, textbox, camera, telemost.ENTER}, on_click=on_click
    )
    telemost.join(page, "Анна", 60)
    assert page.events == [
        ("click", telemost.CONTINUE_IN_BROWSER),
        ("click", telemost.ONBOARDING_CONFIRM),
        ("fill", textbox, "Анна"),
        ("click", camera),
        ("click", telemost.ENTER),
    ]


def test_telemost_join_skips_the_optional_steps(monkeypatch):
    fake_time(monkeypatch, telemost)
    textbox = ("textbox", None)
    page = FakePage(
        present={textbox, telemost.ENTER},
        on_click=lambda key: page.present.add(telemost.TOOLBAR) if key == telemost.ENTER else None,
    )
    telemost.join(page, "Борис", 60)
    assert [e[:2] for e in page.events] == [("fill", textbox), ("click", telemost.ENTER)]


def test_telemost_join_gives_up_when_the_host_never_admits(monkeypatch):
    fake_time(monkeypatch, telemost)
    page = FakePage(present={("textbox", None), telemost.ENTER})
    with pytest.raises(RuntimeError, match="not in the call in time"):
        telemost.join(page, "Анна", 30)


def test_telemost_toolbar_in_the_waiting_room_is_not_the_call(monkeypatch):
    """Seen live: the toolbar is rendered while the guest still waits for the host; without media it is not admitted."""
    fake_time(monkeypatch, telemost)
    page = FakePage(present={("textbox", None), telemost.ENTER, telemost.TOOLBAR}, connected=False)
    with pytest.raises(RuntimeError, match=r"not in the call in time \(the toolbar is shown but no media is connected"):
        telemost.join(page, "Анна", 30)


def test_telemost_join_returns_when_the_host_admits_and_media_connects(monkeypatch):
    clock = fake_time(monkeypatch, telemost)
    page = FakePage(present={("textbox", None), telemost.ENTER, telemost.TOOLBAR}, connected=False)
    admitted_at = clock.now + 45  # the host admits a while after the toolbar showed up

    original_sleep = clock.sleep

    def sleep(seconds: float) -> None:
        original_sleep(seconds)
        page.connected = clock.now >= admitted_at

    monkeypatch.setattr(telemost.time, "sleep", sleep)
    start = clock.now
    telemost.join(page, "Анна", 300)
    assert 45 <= clock.now - start < 50


def test_telemost_connected_peer_in_a_child_frame_counts(monkeypatch):
    fake_time(monkeypatch, telemost)
    child = FakePage(connected=True)
    page = FakePage(present={("textbox", None), telemost.ENTER, telemost.TOOLBAR}, connected=False, children=[child])
    telemost.join(page, "Анна", 30)  # returns: the call (and its peer connection) lives in a child frame


def test_telemost_a_peer_connected_before_the_enter_click_is_not_media(monkeypatch):
    """The prejoin page (or a probe) had a connected PC; the guest is still in the waiting room: not admitted."""
    fake_time(monkeypatch, telemost)
    old = FakePage.MARK_MS - 4000
    page = FakePage(present={("textbox", None), telemost.ENTER, telemost.TOOLBAR}, connected=False, pcs=[(old, old + 1000)])
    with pytest.raises(RuntimeError) as failure:
        telemost.join(page, "Анна", 30)
    message = str(failure.value)
    assert "no media is connected" in message
    assert "https://zoom.test/wc/1/join: 1 peer(s), 0 connected [connected/x (created -4000ms, connected -3000ms)]" in message
    assert "secret" not in message  # origin and path only
    assert "\n" not in message  # the guest's log prints the first line only


def test_telemost_a_peer_that_connected_after_the_enter_click_is_media(monkeypatch):
    fake_time(monkeypatch, telemost)
    page = FakePage(
        present={("textbox", None), telemost.ENTER, telemost.TOOLBAR},
        connected=False,
        pcs=[(FakePage.MARK_MS - 4000, FakePage.MARK_MS - 4000), (FakePage.MARK_MS + 1, FakePage.MARK_MS + 1)],
    )
    telemost.join(page, "Анна", 30)


def test_telemost_a_peer_created_before_the_click_but_connected_after_it_is_media(monkeypatch):
    """Prejoin created the PC; it only connects once the host admits the guest."""
    fake_time(monkeypatch, telemost)
    page = FakePage(
        present={("textbox", None), telemost.ENTER, telemost.TOOLBAR},
        connected=False,
        pcs=[(FakePage.MARK_MS - 4000, None), (FakePage.MARK_MS - 3000, FakePage.MARK_MS + 40_000)],
    )
    telemost.join(page, "Анна", 30)


def test_telemost_says_once_what_it_sees_while_waiting_for_media(monkeypatch, capsys):
    fake_time(monkeypatch, telemost)
    page = FakePage(present={("textbox", None), telemost.ENTER, telemost.TOOLBAR}, connected=False, observer=False)
    with pytest.raises(RuntimeError, match="https://zoom.test/wc/1/join: no observer"):
        telemost.join(page, "Анна", 10)
    out = capsys.readouterr().out
    assert out.count("guest Анна: toolbar shown, waiting for media: https://zoom.test/wc/1/join: no observer") == 1


def test_the_join_moment_is_marked_right_before_the_click(monkeypatch):
    fake_time(monkeypatch, telemost)
    fake_time(monkeypatch, zoom)
    for module, key, present in (
        (telemost, telemost.ENTER, {("textbox", None), telemost.ENTER, telemost.TOOLBAR}),
        (zoom, zoom.JOIN_BUTTON, {zoom.NAME_INPUT, zoom.JOIN_BUTTON}),
    ):
        page = FakePage(present=present)
        page._on_click = lambda k, page=page: page.present.update({telemost.TOOLBAR, zoom.IN_MEETING})
        monkeypatch.setattr(fakemic, "mark_now", lambda p: p.events.append(("mark",)) or FakePage.MARK_MS)
        module.join(page, "Анна", 60)
        at = page.events.index(("click", key))
        assert page.events[at - 1] == ("mark",)


def test_telemost_guest_opens_the_private_join_page(monkeypatch):
    """The guest drives /private-join/<id>, joins, and the wav starts only at GO."""
    opened: list[str] = []
    joined: list[str] = []

    class Page(FakePage):
        frames: list = []

        def goto(self, url: str) -> None:
            opened.append(url)

    monkeypatch.setattr(telemost, "join", lambda page, name, timeout_s: joined.append(name))
    monkeypatch.setattr(fakemic, "start_in_every_frame", lambda page: 2)
    stop, go = threading.Event(), threading.Event()
    guest = guests.Guest("Анна", guests.AUDIO / "anna.wav", "https://telemost.yandex.ru/j/12345678901234", False, 5, stop, go)
    runner = threading.Thread(target=guest._platform_session, args=(Page(),), daemon=True)
    runner.start()
    assert guest.admitted.wait(5)
    assert opened == ["https://telemost.yandex.ru/private-join/12345678901234"]
    assert joined == ["Анна"]
    assert guest.mic_state == "unknown"
    go.set()
    stop.set()
    runner.join(5)
    assert not runner.is_alive()


# --- Zoom ----------------------------------------------------------------------------------------------------------


def zoom_page(**kw) -> FakePage:
    return FakePage(present={zoom.NAME_INPUT, zoom.JOIN_BUTTON}, **kw)


def test_zoom_join_fills_the_name_and_joins(monkeypatch):
    fake_time(monkeypatch, zoom)

    def on_click(key):
        if key == zoom.JOIN_BUTTON:
            page.present.add(zoom.IN_MEETING)

    page = zoom_page(on_click=on_click)
    zoom.join(page, "Анна", 60)
    assert page.events[:2] == [("fill", zoom.NAME_INPUT, "Анна"), ("click", zoom.JOIN_BUTTON)]
    assert page.reloads == 0


def test_zoom_guest_reloads_once_when_the_join_hangs(monkeypatch):
    clock = fake_time(monkeypatch, zoom)

    def on_click(key):
        if key == zoom.JOIN_BUTTON:  # the first load hangs on «Joining Meeting…»
            page.present -= {zoom.NAME_INPUT, zoom.JOIN_BUTTON}
            page.present.add(zoom.JOINING)

    page = zoom_page(on_click=on_click)
    original_reload = page.reload

    def reload() -> None:  # the second load auto-rejoins with the remembered name
        original_reload()
        page.present -= {zoom.JOINING}
        page.present |= {zoom.IN_MEETING, zoom.JOIN_AUDIO}

    page.reload = reload
    start = clock.now
    zoom.join(page, "Анна", 600)
    assert page.reloads == 1
    assert 60 <= clock.now - start < 70  # waited JOIN_HANG_S, no longer


def test_zoom_join_raises_on_a_second_hang(monkeypatch):
    fake_time(monkeypatch, zoom)
    page = FakePage(present={zoom.JOINING})  # every load hangs
    with pytest.raises(RuntimeError, match="zoom join hung"):
        zoom.join(page, "Анна", 600)
    assert page.reloads == 1


def test_zoom_join_gives_up_when_nobody_admits(monkeypatch):
    fake_time(monkeypatch, zoom)
    page = FakePage(present=set())  # a waiting room: nothing we know
    with pytest.raises(RuntimeError, match="not in the meeting in time"):
        zoom.join(page, "Анна", 30)


@pytest.mark.parametrize(
    "text", ["Automated bots aren’t allowed in this meeting", "We detected you may be a bot", "You must use Zoom RTMS"]
)
def test_zoom_guest_stops_clearly_on_the_bot_wall(monkeypatch, text):
    fake_time(monkeypatch, zoom)
    page = zoom_page(body_text=text)
    with pytest.raises(RuntimeError, match="this meeting blocks automated guests: use a meeting from your own account"):
        zoom.join(page, "Анна", 60)
    assert page.events == []  # it did not even try to join


def test_zoom_guest_stops_on_a_visible_captcha(monkeypatch):
    fake_time(monkeypatch, zoom)
    page = zoom_page()
    page.present.add(zoom.CAPTCHA_CHALLENGE)
    with pytest.raises(RuntimeError, match="captcha: join this guest by hand"):
        zoom.join(page, "Анна", 60)


def test_the_bot_wall_patterns_match_the_extension_constant():
    source = (guests.HERE.parents[1] / "extension/src/page/adapters/zoom/dom.ts").resolve()
    if not source.is_file():
        pytest.skip("Task 13's dom.ts is not in this checkout")
    text = source.read_text(encoding="utf-8")
    assert "BOT_WALL_TEXTS" in text
    for pattern in zoom.BOT_WALL_TEXTS:
        assert f"/{pattern.pattern}/i" in text


def test_zoom_meeting_ui_without_media_is_not_admitted(monkeypatch):
    fake_time(monkeypatch, zoom)
    page = FakePage(present={zoom.IN_MEETING, zoom.JOIN_AUDIO}, connected=False, on_click=lambda key: None)
    with pytest.raises(RuntimeError, match=r"not in the meeting in time \(the meeting UI is shown but no media is connected"):
        zoom.join(page, "Анна", 30)
    assert page.events.count(("click", zoom.JOIN_AUDIO)) == 1  # audio is joined once, not on every poll


def test_zoom_join_waits_for_media_after_joining_audio(monkeypatch):
    clock = fake_time(monkeypatch, zoom)

    def on_click(key) -> None:
        if key == zoom.JOIN_AUDIO:  # the audio peer connection comes up after «Join Audio by Computer»
            page.present.discard(zoom.JOIN_AUDIO)
            page.connected = True

    page = FakePage(present={zoom.IN_MEETING, zoom.JOIN_AUDIO}, connected=False, on_click=on_click)
    zoom.join(page, "Анна", 60)
    assert page.events == [("click", zoom.JOIN_AUDIO)]
    assert clock.now == 1000.0


class DetachedFrame(FakePage):
    """A frame that went away between listing and reading."""

    def locator(self, selector: str):
        raise RuntimeError("Frame was detached")


def test_zoom_bot_wall_only_in_a_child_frame_is_found(monkeypatch):
    fake_time(monkeypatch, zoom)
    wall = FakePage(body_text="Automated bots aren\u2019t allowed in this meeting")
    page = zoom_page(body_text="Zoom", children=[FakePage(body_text="ad"), wall])
    with pytest.raises(RuntimeError, match="this meeting blocks automated guests: use a meeting from your own account"):
        zoom.join(page, "Анна", 60)
    assert page.events == []


def test_zoom_bot_wall_wins_over_the_join_hang(monkeypatch):
    """The wall sits in the web client's iframe while the top page shows «Joining Meeting…»: say it, do not hang."""
    clock = fake_time(monkeypatch, zoom)
    wall = FakePage(body_text="We detected you may be a bot")
    page = FakePage(present={zoom.JOINING}, body_text="Joining Meeting...", children=[wall])
    with pytest.raises(RuntimeError, match="this meeting blocks automated guests"):
        zoom.join(page, "Анна", 600)
    assert page.reloads == 0
    assert clock.now == 1000.0  # found on the first look, not after JOIN_HANG_S


def test_zoom_bot_wall_appearing_during_the_hang_stops_the_join(monkeypatch):
    clock = fake_time(monkeypatch, zoom)
    wall = FakePage()
    page = FakePage(present={zoom.JOINING}, children=[wall])
    original_sleep = clock.sleep

    def sleep(seconds: float) -> None:
        original_sleep(seconds)
        if clock.now >= 1010:
            wall.body_text = "Automated bots aren't allowed"

    monkeypatch.setattr(zoom.time, "sleep", sleep)
    with pytest.raises(RuntimeError, match="blocks automated guests"):
        zoom.join(page, "Анна", 600)
    assert clock.now - 1000 < zoom.JOIN_HANG_S


def test_zoom_captcha_in_a_child_frame_is_found(monkeypatch):
    fake_time(monkeypatch, zoom)
    captcha = FakePage(present={zoom.CAPTCHA_CHALLENGE})
    page = zoom_page(children=[captcha])
    with pytest.raises(RuntimeError, match="captcha: join this guest by hand"):
        zoom.join(page, "Анна", 60)


def test_zoom_detached_frames_are_skipped_not_fatal(monkeypatch):
    fake_time(monkeypatch, zoom)
    page = zoom_page(children=[DetachedFrame()], on_click=lambda key: page.present.add(zoom.IN_MEETING))
    zoom.join(page, "Анна", 60)  # no crash, joins as usual


def test_the_bot_wall_check_is_pure_over_texts():
    assert zoom.bot_wall_in(["hello", "Automated bots aren't allowed"])
    assert not zoom.bot_wall_in(["hello", "Join audio"])
    assert not zoom.bot_wall_in([])


def test_zoom_a_peer_connected_before_the_join_click_is_not_media(monkeypatch):
    fake_time(monkeypatch, zoom)
    other = FakePage(url="https://zoom.test/frame/a", connected=False, observer=False)
    page = FakePage(
        present={zoom.IN_MEETING, zoom.JOIN_AUDIO},
        connected=False,
        pcs=[(FakePage.MARK_MS - 100, FakePage.MARK_MS - 50)],
        children=[other],
    )
    with pytest.raises(RuntimeError) as failure:
        zoom.join(page, "Анна", 30)
    message = str(failure.value)
    assert "the meeting UI is shown but no media is connected" in message
    assert "https://zoom.test/wc/1/join: 1 peer(s), 0 connected [connected/x (created -100ms, connected -50ms)]" in message
    assert "https://zoom.test/frame/a: no observer" in message
    assert "secret" not in message
    assert "\n" not in message


def test_zoom_a_peer_that_connected_after_the_join_click_is_media(monkeypatch):
    fake_time(monkeypatch, zoom)
    page = FakePage(present={zoom.IN_MEETING}, connected=False, pcs=[(FakePage.MARK_MS + 5, FakePage.MARK_MS + 5)])
    zoom.join(page, "Анна", 30)


def test_zoom_a_peer_created_before_the_click_but_connected_after_it_is_media(monkeypatch):
    fake_time(monkeypatch, zoom)
    page = FakePage(present={zoom.IN_MEETING}, connected=False, pcs=[(FakePage.MARK_MS - 900, FakePage.MARK_MS + 20_000)])
    zoom.join(page, "Анна", 30)


def test_zoom_join_audio_is_retried_until_it_shows_after_the_admit(monkeypatch, capsys):
    """Seen as a risk: the Leave selector matches in the waiting room, the audio dialog only after admission."""
    clock = fake_time(monkeypatch, zoom)
    page = FakePage(present={zoom.IN_MEETING}, connected=False, on_click=lambda key: page.present.discard(zoom.JOIN_AUDIO))
    admitted_at = clock.now + 25  # longer than JOIN_AUDIO_WAIT_S: the old one-shot wait would have given up

    original_sleep = clock.sleep

    def sleep(seconds: float) -> None:
        original_sleep(seconds)
        if clock.now >= admitted_at:
            page.present.add(zoom.JOIN_AUDIO)
            page.connected = True

    monkeypatch.setattr(zoom.time, "sleep", sleep)
    zoom.join(page, "Анна", 120)
    assert page.events == [("click", zoom.JOIN_AUDIO)]
    assert "may be silent" not in capsys.readouterr().out


def test_zoom_join_audio_needs_no_media_first(monkeypatch):
    """The audio peer connection may exist only after «Join Audio by Computer»: click without waiting for media."""
    fake_time(monkeypatch, zoom)

    def on_click(key) -> None:
        if key == zoom.JOIN_AUDIO:
            page.connected = True

    page = FakePage(present={zoom.IN_MEETING, zoom.JOIN_AUDIO}, connected=False, on_click=on_click)
    zoom.join(page, "Анна", 30)
    assert page.events == [("click", zoom.JOIN_AUDIO)]


def test_zoom_join_audio_helper_returns_whether_it_clicked(monkeypatch, capsys):
    fake_time(monkeypatch, zoom)
    assert zoom._join_audio(FakePage(present={zoom.JOIN_AUDIO}), "Анна", 0) is True
    assert zoom._join_audio(FakePage(), "Анна", 0) is False
    assert capsys.readouterr().out == ""  # a single look says nothing
    assert zoom._join_audio(FakePage(), "Анна", 3) is False
    assert "no Join Audio button" in capsys.readouterr().out


# --- Zoom audio join ------------------------------------------------------------------------------------------------


def in_meeting_page(**kw) -> FakePage:
    return FakePage(present={zoom.IN_MEETING}, **kw)


def test_zoom_join_audio_button_that_appears_late_is_clicked(monkeypatch, capsys):
    clock = fake_time(monkeypatch, zoom)
    page = in_meeting_page(on_click=lambda key: page.present.discard(zoom.JOIN_AUDIO))
    appears_at = clock.now + 4

    original_sleep = clock.sleep

    def sleep(seconds: float) -> None:
        original_sleep(seconds)
        if clock.now >= appears_at:
            page.present.add(zoom.JOIN_AUDIO)

    monkeypatch.setattr(zoom.time, "sleep", sleep)
    zoom.join(page, "Анна", 60)
    assert ("click", zoom.JOIN_AUDIO) in page.events
    assert "may be silent" not in capsys.readouterr().out


def test_zoom_join_continues_with_a_warning_when_there_is_no_join_audio_button(monkeypatch, capsys):
    clock = fake_time(monkeypatch, zoom)
    page = in_meeting_page()
    start = clock.now
    zoom.join(page, "Анна", 60)  # does not raise
    assert "guest Анна: no Join Audio button" in capsys.readouterr().out
    assert zoom.JOIN_AUDIO_WAIT_S <= clock.now - start < zoom.JOIN_AUDIO_WAIT_S + 3


def test_zoom_join_audio_button_present_at_once_is_clicked_without_waiting(monkeypatch, capsys):
    clock = fake_time(monkeypatch, zoom)
    page = FakePage(present={zoom.IN_MEETING, zoom.JOIN_AUDIO}, on_click=lambda key: page.present.discard(zoom.JOIN_AUDIO))
    start = clock.now
    zoom.join(page, "Анна", 60)
    assert page.events == [("click", zoom.JOIN_AUDIO)]
    assert clock.now == start
    assert capsys.readouterr().out == ""


# --- the browser context ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "bypass"),
    [
        ("https://meet.google.com/abc-defg-hij", False),
        ("https://telemost.yandex.ru/j/12345678901234", True),
        ("https://zoom.us/j/12345678901", True),
    ],
)
def test_the_call_page_csp_is_bypassed_for_telemost_and_zoom_only(monkeypatch, url, bypass):
    created: dict = {}

    class Context:
        def route(self, pattern, handler):
            created["route"] = pattern

        def add_init_script(self, script):
            created["init"] = script

        def new_page(self):
            raise StopIteration  # the page flow is not under test here

    class Browser:
        def new_context(self, **kwargs):
            created.update(kwargs)
            return Context()

    guest = guests.Guest("Анна", guests.AUDIO / "anna.wav", url, False, 5, threading.Event(), threading.Event())
    monkeypatch.setattr(type(guest.wav), "read_bytes", lambda self: b"x")
    with pytest.raises(StopIteration):
        guest._session(Browser())
    assert created["bypass_csp"] is bypass
    assert ("route" in created) is bypass  # the fake microphone is wired for the non-Meet platforms only
