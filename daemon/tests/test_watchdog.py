"""The watchdog: one alert for a recording that died, none for a call that ended or a sleeping computer."""

from __future__ import annotations

import os
import subprocess

import pytest
from test_store import NOW, SID, SID2, T0, append, put, start_event

from pleed import notify, watchdog
from pleed.store import SessionStore

ADDED = {"type": "stream_added", "t": T0, "stream": "lane0", "kind": "lane", "recorder_start": T0}


class Call:
    """A recorded call on a clock the test turns; the file times follow that clock."""

    def __init__(self, tmp_path, *, running=True):
        self.store = SessionStore(tmp_path / "store")
        self.now = NOW / 1000
        self.seq: dict[str, int] = {}
        self.sent: list[str] = []
        self.language = "ru"
        self.running = running
        self.dog = watchdog.Watchdog(
            self.store,
            language=lambda: self.language,
            send=lambda title, body: self.sent.append(f"{title} | {body}"),
            running=lambda browser: self.running,
        )
        append(self.store, SID, [start_event(), ADDED])

    def events(self, *events, sid=SID):
        append(self.store, sid, list(events), now_ms=int(self.now * 1000))

    def chunk(self, sid=SID, stream="lane0"):
        seq = self.seq[sid] = self.seq.get(sid, -1) + 1
        t = T0 + int(self.now * 1000) - NOW
        put(self.store, sid, stream, seq, t, b"x", now_ms=int(self.now * 1000))
        for path in (self.store.session_dir(sid) / "streams").glob("*.chunks.jsonl"):
            os.utime(path, (self.now, self.now))

    def run(self, seconds, *, audio, sid=SID, dog=True):
        for _ in range(int(seconds / 5)):
            self.now += 5
            if audio:
                self.chunk(sid)
            if dog:
                self.dog.tick(self.now)


@pytest.fixture
def call(tmp_path):
    return Call(tmp_path)


def test_a_dead_recording_is_reported_once_reminded_once_and_its_return_too(call):
    call.run(60, audio=True)
    call.run(40, audio=False)
    assert call.sent == []
    call.run(10, audio=False)
    assert len(call.sent) == 1
    assert "запись прервалась" in call.sent[0] and "обнови его страницу" in call.sent[0]
    call.run(600, audio=False)
    assert len(call.sent) == 2 and "всё ещё не идёт" in call.sent[1]
    call.run(5, audio=True)
    assert len(call.sent) == 3 and "снова идёт" in call.sent[2]
    call.run(60, audio=True)
    assert len(call.sent) == 3


def test_the_page_reload_goes_on_in_the_same_session_and_is_reported(call):
    call.run(60, audio=True)
    call.run(300, audio=False)
    t = T0 + int(call.now * 1000) - NOW
    call.events(start_event(sid=SID2, started_at=t), {**ADDED, "t": t, "recorder_start": t}, sid=SID2)
    assert call.store.get(SID2).id == SID  # five minutes later, still the same transcript
    call.run(10, audio=True, sid=SID2)
    assert "снова идёт" in call.sent[-1]


def test_an_ended_call_is_no_outage(call):
    call.run(60, audio=True)
    call.events({"type": "session_end", "t": T0 + 60_000, "reason": "left"})
    call.run(600, audio=False)
    assert call.sent == []


def test_a_call_with_no_open_stream_is_no_outage(call):
    call.run(60, audio=True)
    call.events({"type": "stream_removed", "t": T0 + 60_000, "stream": "lane0"})
    call.run(600, audio=False)
    assert call.sent == []


def test_a_closed_browser_is_no_outage(call):
    call.run(60, audio=True)
    call.running = False
    call.run(600, audio=False)
    assert call.sent == []


def test_a_session_left_over_from_before_the_daemon_started_is_no_outage(call):
    call.run(60, audio=True, dog=False)
    call.run(600, audio=False)
    assert call.sent == []


def test_the_time_the_computer_slept_does_not_count(call):
    call.run(60, audio=True)
    call.now += 3600
    call.run(30, audio=False)
    call.run(60, audio=True)
    assert call.sent == []


def test_english_text(call):
    call.language = "en"
    call.run(10, audio=True)
    call.run(60, audio=False)
    assert call.sent[0].startswith("Pleed: the recording stopped | No audio for 45 s.")


@pytest.mark.parametrize(
    ("browser", "processes", "expected"),
    [
        ("firefox/161", "/Applications/Zen.app/Contents/MacOS/zen\n/usr/sbin/cfprefsd\n", True),
        ("firefox/161", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome\n", False),
        ("chrome/120", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome\n", True),
        ("chrome/120", "/opt/brave.com/brave/brave\n", True),
        ("chrome/120", "/usr/libexec/searchpartyd\n", False),
    ],
)
def test_browser_running(monkeypatch, browser, processes, expected):
    monkeypatch.setattr(watchdog.sys, "platform", "darwin")
    done = subprocess.CompletedProcess([], 0, stdout=processes)
    monkeypatch.setattr(watchdog.subprocess, "run", lambda *a, **k: done)
    assert watchdog.browser_running(browser) is expected


def test_browser_running_unknown_when_processes_cannot_be_listed(monkeypatch):
    def refuse(*a, **k):
        raise PermissionError("ps")

    monkeypatch.setattr(watchdog.subprocess, "run", refuse)
    assert watchdog.browser_running("firefox/161") is None


def test_the_notification_text_is_an_argument_never_script(monkeypatch):
    calls = []
    monkeypatch.setattr(notify.sys, "platform", "darwin")
    monkeypatch.setattr(notify.subprocess, "run", lambda command, **k: calls.append(command))
    body = '" & (do shell script "true") & "'
    assert notify.send("Pleed", body)
    (command,) = calls
    assert command[-1] == body and all(body not in part for part in command[:-1])


def test_no_way_to_notify_is_only_logged(monkeypatch):
    monkeypatch.setattr(notify.sys, "platform", "win32")
    assert notify.send("a", "b") is False
