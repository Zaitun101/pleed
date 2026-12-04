"""Recorder reservations, guest admission, scoped ingest and persisted recovery."""

from __future__ import annotations

import json
import threading

import pytest
from starlette.testclient import TestClient

from pleed import config, paths, recorder, recorder_telemost
from pleed.server.app import create_app
from pleed.server.auth import PairingManager
from pleed.store import SessionStore

URL = "https://telemost.yandex.ru/j/12345678901234"
SID = "telemost-20261204T090000-m4x2"
GUEST_SID = "telemost-20261204T090001-abcd"
T = 1796374800000


def start(sid, role=None, attempt=None):
    event = {
        "type": "session_start",
        "protocol": 1,
        "session": sid,
        "platform": "telemost",
        "meeting_code": URL.split("/")[-1],
        "title": "",
        "url": URL,
        "started_at": T,
        "ext_version": "0.1.1",
        "browser": "chrome/158",
    }
    if role:
        event.update(recording_role=role, recording_attempt=attempt)
    return event


@pytest.fixture
def recorder_api(tmp_path, monkeypatch):
    pairing = PairingManager(paths.config_dir())
    settings = config.load()
    settings.telemost.choose_recorder = True
    config.save(settings)
    store = SessionStore(tmp_path / "sessions")
    app = create_app(store, config, pairing=pairing, clock=lambda: T)
    monkeypatch.setattr(recorder, "chrome_path", lambda: tmp_path / "chrome.exe")
    worker_done = threading.Event()

    def fake_guest(manager, attempt, executable, port):
        worker_done.wait(3)

    monkeypatch.setattr(recorder_telemost, "run_guest", fake_guest)
    normal = {"Authorization": f"Bearer {pairing.redeem(pairing.new_code())}"}
    with TestClient(app, base_url="http://127.0.0.1:47811") as client:
        yield client, normal, app.state.recorders, store
        worker_done.set()


def test_old_addon_excluded_and_disabled_rooms(recorder_api):
    client, auth, _, _ = recorder_api
    assert not client.get("/v1/extension-config", headers=auth).json()["platforms"]["telemost"]["enabled"]
    enabled = client.get("/v1/extension-config?recording_chooser=1", headers=auth).json()["platforms"]
    assert enabled["telemost"]["choose_recorder"]
    assert client.post(f"/v1/sessions/{SID}/events", json=[start(SID)], headers=auth).status_code == 422
    settings = config.load()
    settings.recording.exclude = [URL[-5:]]
    config.save(settings)
    guest = {"url": URL, "role": "guest"}
    assert client.post("/v1/recorder", json=guest, headers=auth).json()["error"] == "excluded"
    settings.telemost.enabled = False
    config.save(settings)
    assert client.post("/v1/recorder", json=guest, headers=auth).json()["error"] == "unavailable"


@pytest.mark.parametrize("suffix", ["?next=/other", "#abc", "/different"])
def test_recorder_request_rejects_noncanonical_address(recorder_api, suffix):
    client, auth, _, _ = recorder_api
    response = client.post("/v1/recorder", headers=auth, json={"role": "guest", "url": URL + suffix})
    assert response.status_code == 400


def test_roles_cannot_overlap_or_merge_and_guest_token_is_scoped(recorder_api):
    client, auth, manager, store = recorder_api
    personal = {"role": "personal", "session": SID, "url": URL, "title": ""}
    guest = {"role": "guest", "url": URL}
    claim = client.post("/v1/recorder", json=personal, headers=auth).json()
    assert client.post("/v1/recorder", json=personal, headers=auth).json() == claim
    assert client.post("/v1/recorder", json=guest, headers=auth).json()["error"] == "busy"
    active = start(SID, "personal", claim["attempt"])
    ended = {"type": "session_end", "reason": "user_stop", "t": T + 10}
    events_url = lambda sid: f"/v1/sessions/{sid}/events"  # noqa: E731
    assert client.post(events_url(SID), json=[active, ended], headers=auth).status_code == 200
    assert client.post("/v1/recorder", json=guest, headers=auth).json()["state"] == "joining"
    assert client.post("/v1/recorder", json=guest, headers=auth).json()["state"] == "joining"
    attempt = manager.guest
    assert attempt is not None
    assert attempt.token not in json.dumps(attempt.status())
    scoped = {"Authorization": f"Bearer {attempt.token}"}
    for route in ("/v1/settings", "/v1/ui-token", "/v1/sessions", "/v1/recorder"):
        assert client.get(route, headers=scoped).status_code == 403
    presentation = client.get("/v1/extension-config?recording_chooser=1", headers=scoped).json()
    assert presentation["recorder"]["attempt"] == attempt.id
    guest_start = start(GUEST_SID, "guest", attempt.id)
    lobby = client.post(events_url(GUEST_SID), json=[guest_start], headers=scoped)
    assert lobby.json()["error"] == "not_admitted"
    attempt.admitted = True
    attempt.phase = "waiting"
    mic = {"type": "stream_added", "t": T, "kind": "mic", "stream": "mic", "recorder_start": T}
    mix = {**mic, "kind": "lane", "stream": "mix"}
    assert client.post(events_url(GUEST_SID), json=[guest_start, mic], headers=scoped).status_code == 403
    assert client.post(events_url(GUEST_SID), json=[guest_start, mix], headers=scoped).status_code == 200
    destination = f"/v1/sessions/{GUEST_SID}/streams"
    assert client.put(f"{destination}/mic/chunks/0?t={T}", content=b"", headers=scoped).status_code == 403
    assert client.put(f"{destination}/mix/chunks/0?t={T}", content=b"", headers=auth).status_code == 403
    assert client.put(f"{destination}/mix/chunks/0?t={T}", content=b"", headers=scoped).status_code == 200
    assert attempt.phase == "recording"
    assert client.request("DELETE", "/v1/recorder", json=guest, headers=auth).json()["state"] == "saving"
    assert client.post(events_url(GUEST_SID), json=[ended], headers=scoped).status_code == 200
    assert attempt.ended
    assert store.get(GUEST_SID).id != store.get(SID).id


def test_recover_shows_interrupted_attempt_without_starting_chrome(recorder_api):
    client, auth, manager, _ = recorder_api
    manager.root.mkdir()
    (manager.root / "active.json").write_text(json.dumps({"url": URL, "name": "Transcript · Test"}))
    (manager.root / "guest").mkdir()
    status = client.get("/v1/recorder", params={"url": URL}, headers=auth).json()
    assert status["state"] == "failed" and status["error"] == "interrupted"
    assert manager.worker is None
    assert not (manager.root / "guest").exists()
