"""HTTP API: pairing, token auth, origin checks, body limits, error mapping."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path

import pytest
from starlette.testclient import TestClient

import pleed
from pleed import config, paths
from pleed.server.app import create_app
from pleed.server.auth import PairingManager
from pleed.store import SessionStore

SID = "meet-20261203T101530-k3x7"
NOW_MS = 1_800_000_000_000
CHROME_ID = "abcdefghijklmnopabcdefghijklmnop"
BASE = "http://127.0.0.1:47811"
PROTOCOL_FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "protocol"


class Clock:
    """Fake wall clock shared by the store writes (ms) and the pairing manager (s)."""

    def __init__(self) -> None:
        self.ms = NOW_MS

    def __call__(self) -> int:
        return self.ms

    def seconds(self) -> float:
        return self.ms / 1000

    def advance(self, seconds: float) -> None:
        self.ms += int(seconds * 1000)


class ConfigProvider:
    load = staticmethod(config.load)
    save = staticmethod(config.save)


class FakeQueue:
    def __init__(self) -> None:
        self.retried: list[str] = []

    def retry(self, sid: str) -> None:
        self.retried.append(sid)


def start_event(sid=SID, protocol=1):
    return {
        "type": "session_start",
        "protocol": protocol,
        "session": sid,
        "platform": "meet",
        "meeting_code": "abc-defg-hij",
        "title": "Weekly",
        "url": "https://meet.example.test/abc-defg-hij",
        "started_at": NOW_MS - 5000,
        "ext_version": "0.1.0",
        "browser": "chrome/120",
    }


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(tmp_path) -> SessionStore:
    return SessionStore(tmp_path / "sessions")


@pytest.fixture
def pairing(clock) -> PairingManager:
    return PairingManager(paths.config_dir(), clock=clock.seconds)


@pytest.fixture
def queue() -> FakeQueue:
    return FakeQueue()


@pytest.fixture
def app(store, pairing, clock, queue):
    return create_app(
        store,
        ConfigProvider,
        queue,
        clock=clock,
        pairing=pairing,
        chrome_extension_id=CHROME_ID,
    )


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app, base_url=BASE)


@pytest.fixture
def token(pairing) -> str:
    return pairing.redeem(pairing.new_code())


@pytest.fixture
def auth(token) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def started(client, auth):
    r = client.post(f"/v1/sessions/{SID}/events", json=[start_event()], headers=auth)
    assert r.status_code == 200, r.text
    return SID


# ---- open endpoints and auth -------------------------------------------------------------


def test_health_open(client):
    r = client.get("/v1/health")
    assert r.status_code == 200
    assert r.json() == {"ok": True, "version": pleed.__version__, "protocol": 1}


@pytest.mark.parametrize(
    "method, path",
    [
        ("POST", f"/v1/sessions/{SID}/events"),
        ("PUT", f"/v1/sessions/{SID}/streams/s1/chunks/0?t=1"),
        ("GET", "/v1/sessions"),
        ("POST", f"/v1/sessions/{SID}/retry"),
        ("GET", "/v1/status"),
        ("GET", "/v1/engines"),
        ("GET", "/v1/settings"),
        ("PUT", "/v1/settings"),
        ("GET", "/v1/extension-config"),
    ],
)
def test_protected_endpoints_without_token_401(client, method, path):
    assert client.request(method, path).status_code == 401


def test_events_without_token_401(client):
    r = client.post(f"/v1/sessions/{SID}/events", json=[start_event()])
    assert r.status_code == 401
    assert r.json()["error"] == "unauthorized"


def test_wrong_and_malformed_tokens_401(client, token):
    for header in (f"Bearer {token}x", token, "Basic abc", "Bearer "):
        r = client.get("/v1/status", headers={"Authorization": header})
        assert r.status_code == 401, header


# ---- pairing -----------------------------------------------------------------------------


def test_pair_flow(client, pairing, clock):
    code = pairing.new_code()
    assert len(code) == 6 and code.isdigit()

    r = client.post("/v1/pair", json={"code": code})
    assert r.status_code == 200
    token = r.json()["token"]
    assert client.get("/v1/status", headers={"Authorization": f"Bearer {token}"}).status_code == 200

    assert client.post("/v1/pair", json={"code": code}).status_code == 400  # single use

    expired = pairing.new_code()
    clock.advance(11 * 60)
    assert client.post("/v1/pair", json={"code": expired}).status_code == 400


def test_pair_still_valid_just_before_expiry(client, pairing, clock):
    code = pairing.new_code()
    clock.advance(9 * 60 + 59)
    assert client.post("/v1/pair", json={"code": code}).status_code == 200


def test_pair_rejects_bad_bodies(client):
    assert client.post("/v1/pair", content=b"not json").status_code == 400
    assert client.post("/v1/pair", json=["123456"]).status_code == 400
    assert client.post("/v1/pair", json={"code": 123456}).status_code == 400
    assert client.post("/v1/pair", json={}).status_code == 400


def test_pair_locks_out_after_repeated_failures(client, pairing):
    code = pairing.new_code()
    wrong = "000000" if code != "000000" else "111111"
    codes = {client.post("/v1/pair", json={"code": wrong}).status_code for _ in range(12)}
    assert 429 in codes
    # even the right code is refused while locked
    assert client.post("/v1/pair", json={"code": code}).status_code == 429


def test_tokens_stored_hashed_only_with_private_mode(pairing):
    token = pairing.redeem(pairing.new_code())
    tokens_file = paths.config_dir() / "tokens.json"
    raw = tokens_file.read_text()
    assert token not in raw
    assert hashlib.sha256(token.encode()).hexdigest() in raw
    if os.name != "nt":  # Windows has no mode bits: the profile folder's ACL keeps the files private
        assert stat.S_IMODE(tokens_file.stat().st_mode) == 0o600
        assert stat.S_IMODE((paths.config_dir() / "pairing.json").stat().st_mode) == 0o600
    assert len(token) >= 43  # 32 bytes, URL-safe base64


def test_codes_stored_hashed(pairing):
    code = pairing.new_code()
    raw = (paths.config_dir() / "pairing.json").read_text()
    assert hashlib.sha256(code.encode()).hexdigest() in raw
    assert f'"{code}"' not in raw


def test_pairing_state_shared_between_manager_instances(clock):
    cli = PairingManager(paths.config_dir(), clock=clock.seconds)
    daemon = PairingManager(paths.config_dir(), clock=clock.seconds)
    token = daemon.redeem(cli.new_code())
    assert token and cli.valid(token)
    cli.revoke_all()
    assert not daemon.valid(token)


def test_ui_token_expires_after_one_hour(pairing, clock):
    ui = pairing.new_ui_token()
    assert pairing.valid(ui)
    clock.advance(59 * 60)
    assert pairing.valid(ui)
    clock.advance(2 * 60)
    assert not pairing.valid(ui)


def test_ui_token_works_on_api(client, pairing):
    ui = pairing.new_ui_token()
    assert client.get("/v1/status", headers={"Authorization": f"Bearer {ui}"}).status_code == 200


def test_revoke_all_invalidates_tokens(client, pairing, auth):
    assert client.get("/v1/status", headers=auth).status_code == 200
    pairing.revoke_all()
    assert client.get("/v1/status", headers=auth).status_code == 401


def test_module_ui_token_mints_valid_token(clock):
    from pleed.server import auth as auth_mod

    ui = auth_mod.ui_token()
    assert PairingManager(paths.config_dir()).valid(ui)


# ---- origins and CORS --------------------------------------------------------------------


def test_foreign_origin_403(client, auth):
    r = client.get("/v1/status", headers={**auth, "Origin": "https://evil.example"})
    assert r.status_code == 403
    assert "access-control-allow-origin" not in r.headers


def test_allowed_extension_origins_200(client, auth):
    for origin in ("moz-extension://abc-123", f"chrome-extension://{CHROME_ID}"):
        r = client.get("/v1/status", headers={**auth, "Origin": origin})
        assert r.status_code == 200, origin
        assert r.headers["access-control-allow-origin"] == origin
        assert "Origin" in r.headers["vary"]


def test_other_chrome_extension_and_null_origin_403(client, auth):
    for origin in ("chrome-extension://" + "z" * 32, "null", "http://127.0.0.1:1", "https://127.0.0.1:47811"):
        r = client.get("/v1/status", headers={**auth, "Origin": origin})
        assert r.status_code == 403, origin


def test_default_app_allows_the_unpacked_and_the_store_extension(store, pairing, clock, queue, auth):
    import pleed

    app = create_app(store, ConfigProvider, queue, clock=clock, pairing=pairing)
    c = TestClient(app, base_url=BASE)
    assert pleed.CHROME_STORE_EXTENSION_ID == "jnpkgbafoigdbcekfmcpllmlhaiapoff"
    for extension_id in (pleed.CHROME_EXTENSION_ID, pleed.CHROME_STORE_EXTENSION_ID):
        origin = f"chrome-extension://{extension_id}"
        r = c.get("/v1/status", headers={**auth, "Origin": origin})
        assert r.status_code == 200, origin
        assert r.headers["access-control-allow-origin"] == origin
    r = c.get("/v1/status", headers={**auth, "Origin": f"chrome-extension://{CHROME_ID}"})
    assert r.status_code == 403


def test_chrome_origin_rejected_when_id_not_pinned(store, pairing, clock, queue, auth):
    app = create_app(store, ConfigProvider, queue, clock=clock, pairing=pairing, chrome_extension_id="")
    c = TestClient(app, base_url=BASE)
    r = c.get("/v1/status", headers={**auth, "Origin": f"chrome-extension://{CHROME_ID}"})
    assert r.status_code == 403


def test_same_origin_ui_allowed(client, auth):
    r = client.put(
        "/v1/settings",
        json=client.get("/v1/settings", headers=auth).json()["settings"],
        headers={**auth, "Origin": BASE},
    )
    assert r.status_code == 200


def test_foreign_origin_blocked_on_open_endpoints_too(client, pairing):
    code = pairing.new_code()
    r = client.post("/v1/pair", json={"code": code}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    assert client.get("/v1/health", headers={"Origin": "https://evil.example"}).status_code == 403
    # the code was not consumed
    assert client.post("/v1/pair", json={"code": code}).status_code == 200


def test_foreign_host_header_403(app, auth):
    # DNS rebinding: a page on evil.example resolving to 127.0.0.1 is same-origin to itself
    c = TestClient(app, base_url="http://evil.example:47811")
    r = c.get("/v1/status", headers={**auth, "Origin": "http://evil.example:47811"})
    assert r.status_code == 403
    assert c.get("/v1/health").status_code == 403


def test_preflight(client):
    r = client.options(
        f"/v1/sessions/{SID}/events",
        headers={
            "Origin": "moz-extension://abc",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization, content-type",
        },
    )
    assert r.status_code == 204
    assert r.headers["access-control-allow-origin"] == "moz-extension://abc"
    assert set(r.headers["access-control-allow-methods"].replace(" ", "").split(",")) == {
        "GET",
        "POST",
        "PUT",
        "DELETE",
    }
    assert set(h.strip().lower() for h in r.headers["access-control-allow-headers"].split(",")) == {
        "authorization",
        "content-type",
        "if-match",
    }


def test_preflight_foreign_origin_403(client):
    r = client.options(
        "/v1/status",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"},
    )
    assert r.status_code == 403


def test_401_carries_cors_headers_for_allowed_origin(client):
    r = client.get("/v1/status", headers={"Origin": "moz-extension://abc"})
    assert r.status_code == 401
    assert r.headers["access-control-allow-origin"] == "moz-extension://abc"


# ---- events and chunks -------------------------------------------------------------------


def test_events_create_session_and_list(client, auth, started):
    r = client.get("/v1/sessions?limit=5", headers=auth)
    assert r.status_code == 200
    body = r.json()
    assert [s["id"] for s in body] == [SID]
    assert body[0]["state"] == "recording"


def test_events_batch_param_dedupes(client, auth, started, store):
    ev = [{"type": "title", "t": NOW_MS, "title": "A"}]
    for _ in range(2):
        assert client.post(f"/v1/sessions/{SID}/events?batch=b1", json=ev, headers=auth).status_code == 200
    lines = (store.root / SID / "events.jsonl").read_text().splitlines()
    assert sum('"type":"title"' in line for line in lines) == 1


def test_events_unknown_session_409(client, auth):
    r = client.post(
        f"/v1/sessions/{SID}/events", json=[{"type": "title", "t": 1, "title": "x"}], headers=auth
    )
    assert r.status_code == 409
    assert r.json()["error"] == "unknown_session"


def test_events_bad_input_400(client, auth):
    h = {**auth, "Content-Type": "application/json"}
    assert client.post(f"/v1/sessions/{SID}/events", content=b"{oops", headers=h).status_code == 400
    assert client.post(f"/v1/sessions/{SID}/events", json={"type": "title"}, headers=auth).status_code == 400
    assert (
        client.post(f"/v1/sessions/{SID}/events", json=[{"type": "title"}], headers=auth).status_code == 400
    )
    assert client.post("/v1/sessions/bad_sid/events", json=[start_event()], headers=auth).status_code == 400


def test_chunk_put_duplicate_returns_200_duplicate(client, auth, started):
    url = f"/v1/sessions/{SID}/streams/s1/chunks/0?t={NOW_MS}"
    first = client.put(url, content=b"\x1a\x45\xdf\xa3abc", headers=auth)
    assert first.status_code == 200
    assert first.json() == {"duplicate": False}
    second = client.put(url, content=b"\x1a\x45\xdf\xa3abc", headers=auth)
    assert second.status_code == 200
    assert second.json() == {"duplicate": True}


def test_chunk_bad_params_400(client, auth, started):
    assert (
        client.put(f"/v1/sessions/{SID}/streams/s1/chunks/0", content=b"x", headers=auth).status_code == 400
    )
    assert (
        client.put(f"/v1/sessions/{SID}/streams/s1/chunks/abc?t=1", content=b"x", headers=auth).status_code
        == 400
    )
    assert (
        client.put(f"/v1/sessions/{SID}/streams/s1/chunks/-1?t=1", content=b"x", headers=auth).status_code
        == 400
    )
    assert (
        client.put(f"/v1/sessions/{SID}/streams/s~1/chunks/0?t=1", content=b"x", headers=auth).status_code
        == 400
    )


def test_chunk_unknown_session_409(client, auth):
    r = client.put(f"/v1/sessions/{SID}/streams/s1/chunks/0?t=1", content=b"x", headers=auth)
    assert r.status_code == 409


def test_events_body_limit(client, auth, started):
    big = b'[{"type":"raw","t":1,"kind":"k","data":"' + b"a" * (5 * 1024 * 1024) + b'"}]'
    r = client.post(
        f"/v1/sessions/{SID}/events", content=big, headers={**auth, "Content-Type": "application/json"}
    )
    assert r.status_code == 413
    # exactly the limit is not rejected by the size check (it fails later as invalid JSON, 400)
    ok = client.post(
        f"/v1/sessions/{SID}/events",
        content=b" " * (5 * 1024 * 1024 - 2) + b"[]",
        headers={**auth, "Content-Type": "application/json"},
    )
    assert ok.status_code == 200


def test_chunk_body_limit(client, auth, started):
    url = f"/v1/sessions/{SID}/streams/s1/chunks/0?t={NOW_MS}"
    assert client.put(url, content=b"a" * (2 * 1024 * 1024 + 1), headers=auth).status_code == 413
    assert client.put(url, content=b"a" * (2 * 1024 * 1024), headers=auth).status_code == 200


def test_body_limit_enforced_without_content_length(client, auth, started):
    def gen():
        for _ in range(3):
            yield b"a" * (1024 * 1024)

    url = f"/v1/sessions/{SID}/streams/s1/chunks/0?t={NOW_MS}"
    assert client.put(url, content=gen(), headers=auth).status_code == 413


def test_protocol_mismatch_426(client, auth):
    r = client.post(f"/v1/sessions/{SID}/events", json=[start_event(protocol=2)], headers=auth)
    assert r.status_code == 426
    assert r.json() == {"error": "protocol", "daemon": 1, "update": "daemon"}
    r = client.post(f"/v1/sessions/{SID}/events", json=[start_event(protocol=0)], headers=auth)
    assert r.status_code == 426
    assert r.json() == {"error": "protocol", "daemon": 1, "update": "extension"}


def test_store_writes_use_injected_clock(client, auth, started, store, clock):
    clock.advance(3600)
    client.put(f"/v1/sessions/{SID}/streams/s1/chunks/0?t={NOW_MS}", content=b"x", headers=auth)
    meta = json.loads((store.root / SID / "session.json").read_text())
    assert meta["last_write_ms"] == clock()


def test_corrupt_session_500(client, auth, started, store):
    (store.root / SID / "session.json").write_text("{broken")
    r = client.post(
        f"/v1/sessions/{SID}/events", json=[{"type": "title", "t": 1, "title": "x"}], headers=auth
    )
    assert r.status_code == 500
    assert r.json()["error"] == "corrupt_session"


# ---- status, engines, retry, extension config --------------------------------------------


def test_status(client, auth, started):
    r = client.get("/v1/status", headers=auth)
    assert r.json() == {
        "version": pleed.__version__,
        "protocol": 1,
        "sessions": {"recording": 1},
        "hook_failures": 0,
        "paired_browsers": 1,
    }


def test_engines_default_empty_and_injectable(client, auth, store, pairing, clock):
    assert client.get("/v1/engines", headers=auth).json() == []
    app = create_app(
        store,
        ConfigProvider,
        None,
        clock=clock,
        pairing=pairing,
        engines_provider=lambda: [{"name": "fake", "available": True}],
    )
    c = TestClient(app, base_url=BASE)
    assert c.get("/v1/engines", headers=auth).json() == [{"name": "fake", "available": True}]


def test_retry_without_queue_503(store, pairing, clock, auth):
    c = TestClient(create_app(store, ConfigProvider, None, clock=clock, pairing=pairing), base_url=BASE)
    r = c.post(f"/v1/sessions/{SID}/retry", headers=auth)
    assert r.status_code == 503
    assert r.json()["error"] == "no_queue"


def test_retry_calls_queue(client, auth, queue, started):
    assert client.post(f"/v1/sessions/{SID}/retry", headers=auth).status_code == 200
    assert queue.retried == [SID]


def test_extension_config(client, auth):
    body = client.get("/v1/extension-config", headers=auth).json()
    assert body["protocol"] == 1
    assert body["platforms"]["meet"] == {"enabled": True, "start": "ask"}


CHROME_BUILD = "chrome-0123456789ab"


def _bundle(tmp_path, **builds):
    bundle = tmp_path / "bundle"
    for target, build in builds.items():
        (bundle / target).mkdir(parents=True)
        (bundle / target / "BUILD").write_text(f"{build}\n")
    return bundle


def test_extension_config_reports_the_bundled_builds_and_remembers_the_reported_one(tmp_path, pairing):
    from pleed import extension_builds

    bundle = _bundle(tmp_path, chrome="chrome-aaaaaaaaaaaa", firefox="firefox-bbbbbbbbbbbb")
    log = extension_builds.BuildLog(tmp_path / "builds")
    app = create_app(
        SessionStore(tmp_path / "s"),
        pairing=pairing,
        chrome_extension_id="",
        build_log=log,
        extension_bundle=bundle,
    )
    client = TestClient(app, base_url="http://127.0.0.1:47811")
    token = pairing.redeem(pairing.new_code())
    headers = {"Authorization": f"Bearer {token}"}
    body = client.get(
        f"/v1/extension-config?build={CHROME_BUILD}&browser=chrome%2F120", headers=headers
    ).json()
    assert body["bundled_builds"] == {"chrome": "chrome-aaaaaaaaaaaa", "firefox": "firefox-bbbbbbbbbbbb"}
    entries = log.entries()
    assert list(entries.values()) == [
        {"build": CHROME_BUILD, "browser": "chrome/120", "seen_at": entries[next(iter(entries))]["seen_at"]}
    ]
    assert next(iter(entries)) == extension_builds.token_key(token)
    assert (
        token not in (tmp_path / "builds" / extension_builds.LOG_FILE).read_text()
    )  # only a hash of the token


def test_extension_config_without_a_build_is_an_older_extension_unknown_not_an_error(tmp_path, pairing):
    from pleed import extension_builds

    log = extension_builds.BuildLog(tmp_path / "builds")
    app = create_app(
        SessionStore(tmp_path / "s"),
        pairing=pairing,
        chrome_extension_id="",
        build_log=log,
        extension_bundle=_bundle(tmp_path),
    )
    client = TestClient(app, base_url="http://127.0.0.1:47811")
    headers = {"Authorization": f"Bearer {pairing.redeem(pairing.new_code())}"}
    r = client.get("/v1/extension-config", headers=headers)
    assert r.status_code == 200
    assert r.json()["bundled_builds"] == {}
    assert log.entries() == {}
    # malformed values are ignored, never an error
    for query in ("?build=evil%0Aline&browser=x", "?build=chrome-xyz", "?build=" + "a" * 500):
        assert client.get(f"/v1/extension-config{query}", headers=headers).status_code == 200
    assert log.entries() == {}


# ---- settings ----------------------------------------------------------------------------


def test_settings_get_and_put_roundtrip(client, auth):
    current = client.get("/v1/settings", headers=auth).json()["settings"]
    current["general"]["own_name"] = "Alex"
    current["platforms"]["meet"]["start"] = "always"
    r = client.put("/v1/settings", json=current, headers=auth)
    assert r.status_code == 200
    assert config.load().general.own_name == "Alex"
    assert client.get("/v1/extension-config", headers=auth).json()["platforms"]["meet"]["start"] == "always"


def test_settings_put_cannot_change_hooks(client, auth):
    current = client.get("/v1/settings", headers=auth).json()["settings"]
    before = config.load().hooks.model_dump()
    evil = {**current, "hooks": {"run_command": "rm -rf ~", "webhook_url": None}}
    assert client.put("/v1/settings", json=evil, headers=auth).status_code == 400
    assert config.load().hooks.model_dump() == before
    evil = {**current, "hooks": {"webhook_url": "https://evil.example/x"}}
    assert client.put("/v1/settings", json=evil, headers=auth).status_code == 400
    assert config.load().hooks.model_dump() == before


def test_settings_put_without_hooks_keeps_stored_hooks(client, auth):
    s = config.load()
    s.hooks.run_command = ["echo", "done"]
    config.save(s)
    current = client.get("/v1/settings", headers=auth).json()["settings"]
    assert current["hooks"]["run_command"] == ["echo", "••••"]  # arguments may carry a token
    del current["hooks"]
    assert client.put("/v1/settings", json=current, headers=auth).status_code == 200
    assert config.load().hooks.run_command == ["echo", "done"]


def test_settings_hide_run_command_arguments_and_survive_a_malformed_webhook(client, auth):
    s = config.load()
    s.hooks.run_command = ["/usr/bin/curl", "-H", "Authorization: Bearer sk-secret", "https://x.example"]
    s.hooks.webhook_url = "http://[::1"  # urlsplit raises on this
    config.save(s)
    r = client.get("/v1/settings", headers=auth)
    assert r.status_code == 200
    hooks_shown = r.json()["settings"]["hooks"]
    assert hooks_shown["run_command"] == ["/usr/bin/curl", "••••", "••••", "••••"]
    assert hooks_shown["webhook_url"] == "••••"
    assert "sk-secret" not in r.text
    # Echoing the masked form back is no change.
    page = r.json()["settings"]
    assert client.put("/v1/settings", json=page, headers=auth).status_code == 200
    assert config.load().hooks.run_command[2] == "Authorization: Bearer sk-secret"


def test_settings_put_invalid_400(client, auth):
    current = client.get("/v1/settings", headers=auth).json()["settings"]
    current["platforms"]["meet"]["start"] = "sometimes"
    assert client.put("/v1/settings", json=current, headers=auth).status_code == 400
    assert client.put("/v1/settings", json=[1], headers=auth).status_code == 400


def test_settings_revision_refuses_a_save_based_on_settings_changed_elsewhere(client, auth):
    """A page loaded before `pleed setup` (or another tab) changed the settings must not revert
    them silently: its save carries the revision it read (If-Match) and gets 409 settings_changed."""
    got = client.get("/v1/settings", headers=auth)
    page, revision = got.json()["settings"], got.json()["revision"]
    assert got.headers["etag"] == f'"{revision}"'

    # Elsewhere (the wizard, the CLI, another tab): a setting changes.
    s = config.load()
    s.general.own_name = "Changed elsewhere"
    config.save(s)

    page["general"]["ui_language"] = "ru"
    r = client.put("/v1/settings", json=page, headers={**auth, "If-Match": f'"{revision}"'})
    assert r.status_code == 409 and r.json()["error"] == "settings_changed"
    assert config.load().general.own_name == "Changed elsewhere"

    # The current revision saves, and the answer names the new one.
    fresh = client.get("/v1/settings", headers=auth).json()
    fresh["settings"]["general"]["ui_language"] = "ru"
    r = client.put(
        "/v1/settings", json=fresh["settings"], headers={**auth, "If-Match": f'"{fresh["revision"]}"'}
    )
    assert r.status_code == 200
    assert r.headers["etag"] == client.get("/v1/settings", headers=auth).headers["etag"]
    assert r.headers["etag"] != f'"{fresh["revision"]}"'

    # Calendars are merged, never replaced, by a save: adding one elsewhere does not make it stale.
    s = config.load()
    s.calendars = [config.CalendarSettings(id="work", label="Work")]
    config.save(s)
    assert client.get("/v1/settings", headers=auth).headers["etag"] == r.headers["etag"]

    # Without If-Match (the extension's switches, an explicit overwrite) the save goes through.
    page["general"]["ui_language"] = "en"
    assert client.put("/v1/settings", json=page, headers=auth).status_code == 200


# ---- fix round: file locking, fail-closed parsing, CORS on 500 ----------------------------


@pytest.mark.parametrize("mint", ["ui", "redeem"])
def test_revoke_all_is_not_undone_by_concurrent_mint(clock, mint):
    """revoke_all from the CLI lands while the daemon is between its read and write of
    tokens.json: the file lock makes the revoke wait, so the revoked tokens stay revoked."""
    import threading

    daemon = PairingManager(paths.config_dir(), clock=clock.seconds)
    cli = PairingManager(paths.config_dir(), clock=clock.seconds)
    old = daemon.redeem(daemon.new_code())
    code = daemon.new_code() if mint == "redeem" else None

    revoker = threading.Thread(target=cli.revoke_all)
    blocked: list[bool] = []
    real_read = daemon._read

    def read_then_race(name, key):
        data = real_read(name, key)
        if name == "tokens.json" and not revoker.is_alive() and not blocked:
            revoker.start()
            revoker.join(0.3)
            blocked.append(revoker.is_alive())  # must still be waiting for the lock
        return data

    daemon._read = read_then_race
    new = daemon.new_ui_token() if mint == "ui" else daemon.redeem(code)
    revoker.join(5)

    assert blocked == [True]
    assert new
    assert not daemon.valid(old)
    assert not daemon.valid(new)  # the revoke ran after the mint


def test_lock_file_private_and_manager_still_works_across_threads(clock):
    import threading

    pm = PairingManager(paths.config_dir(), clock=clock.seconds)
    tokens: list[str] = []
    threads = [threading.Thread(target=lambda: tokens.append(pm.redeem(pm.new_code()))) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(tokens) == 8 and all(pm.valid(t) for t in tokens)
    if os.name != "nt":
        assert stat.S_IMODE((paths.config_dir() / ".pairing.lock").stat().st_mode) == 0o600


@pytest.mark.parametrize(
    "host", ["[::1", "[", "[]", "", "evil.example", "127.0.0.1.evil.example:1", "[::2]:47811"]
)
def test_malformed_host_header_403_not_500(app, auth, host):
    c = TestClient(app, base_url=BASE)
    r = c.get("/v1/health", headers={"Host": host})
    assert r.status_code == 403


def test_bracketed_loopback_host_allowed(app):
    assert (
        TestClient(app, base_url=BASE).get("/v1/health", headers={"Host": "[::1]:47811"}).status_code == 200
    )


@pytest.mark.parametrize(
    "entry",
    [
        {"hash": "x", "kind": "ui", "expires_at": "x"},
        {"hash": "x", "kind": "ui", "expires_at": [1]},
        {"hash": "x", "kind": "ui", "expires_at": {"a": 1}},
        {"hash": "x", "kind": "ui", "expires_at": True},
        {"hash": 5, "kind": "ui", "expires_at": None},
        {"hash": None},
        "not-a-dict",
    ],
)
def test_bad_token_entry_is_skipped_not_500(client, pairing, entry):
    good = pairing.redeem(pairing.new_code())
    tokens_file = paths.config_dir() / "tokens.json"
    data = json.loads(tokens_file.read_text())
    data["tokens"].insert(0, entry)
    tokens_file.write_text(json.dumps(data))
    assert client.get("/v1/status", headers={"Authorization": f"Bearer {good}"}).status_code == 200
    assert client.get("/v1/status", headers={"Authorization": "Bearer x"}).status_code == 401
    assert pairing.new_ui_token()  # minting prunes and rewrites around the bad entry


def test_bad_token_entry_with_matching_hash_fails_closed(client, pairing):
    secret = "known-secret"
    entry = {"hash": hashlib.sha256(secret.encode()).hexdigest(), "kind": "ui", "expires_at": "tomorrow"}
    paths.config_dir().mkdir(parents=True, exist_ok=True)
    (paths.config_dir() / "tokens.json").write_text(json.dumps({"tokens": [entry]}))
    assert client.get("/v1/status", headers={"Authorization": f"Bearer {secret}"}).status_code == 401


def test_bad_code_entry_is_skipped(client, pairing):
    paths.config_dir().mkdir(parents=True, exist_ok=True)
    (paths.config_dir() / "pairing.json").write_text(
        json.dumps({"codes": [{"hash": "x", "expires_at": "x", "used": False}, 7]})
    )
    code = pairing.new_code()
    assert client.post("/v1/pair", json={"code": code}).status_code == 200


def test_unmapped_exception_is_500_with_cors_and_logged(store, pairing, clock, auth, caplog):
    class Boom(SessionStore):
        def list(self, limit):
            raise RuntimeError("secret internals")

    app = create_app(Boom(store.root), ConfigProvider, None, clock=clock, pairing=pairing)
    c = TestClient(app, base_url=BASE)
    with caplog.at_level("ERROR", logger="pleed.server"):
        r = c.get("/v1/status", headers={**auth, "Origin": "moz-extension://abc"})
    assert r.status_code == 500
    assert r.json() == {"error": "internal"}  # no exception text leaks to the client
    assert r.headers["access-control-allow-origin"] == "moz-extension://abc"
    assert any("RuntimeError" in (rec.exc_text or "") or rec.exc_info for rec in caplog.records)
    assert caplog.records[0].name == "pleed.server"


def test_lost_audio_marker_of_the_shared_fixture_flags_the_session(client, auth, started, store):
    marker = json.loads((PROTOCOL_FIXTURES / "lost_audio_marker.json").read_text())
    r = client.post(f"/v1/sessions/{SID}/events", json=[marker], headers=auth)
    assert r.status_code == 200, r.text
    assert store.get(SID).lost_audio is True


# ---- settings page token ----------------------------------------------------------------------


def test_ui_token_is_minted_for_the_extension_and_expires_in_an_hour(client, auth, token, pairing, clock):
    r = client.post("/v1/ui-token", headers=auth)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["expires_in"] == 3600
    ui = body["token"]
    assert ui != token and pairing.token_kind(ui) == "ui"
    assert client.get("/v1/status", headers={"Authorization": f"Bearer {ui}"}).status_code == 200
    clock.advance(3601)
    assert client.get("/v1/status", headers={"Authorization": f"Bearer {ui}"}).status_code == 401
    assert client.get("/v1/status", headers=auth).status_code == 200  # the extension's token stays


def test_ui_token_needs_the_extension_token(client, pairing):
    assert client.post("/v1/ui-token").status_code == 401
    ui = pairing.new_ui_token()
    r = client.post("/v1/ui-token", headers={"Authorization": f"Bearer {ui}"})
    assert r.status_code == 403  # a page token cannot renew itself
    assert r.json()["error"] == "extension_token_required"
