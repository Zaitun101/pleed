"""The settings web page: static files, headers, the API the page uses, packaging of the files."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import get_args

import pytest
from conftest import BASE, ConfigProvider
from starlette.testclient import TestClient

from pleed import config, engine_sample, engines, secrets
from pleed.outputs import WRITERS
from pleed.server.app import create_app
from pleed.store import SessionStore, State

CSP = "default-src 'self'; frame-ancestors 'none'; base-uri 'none'"
WEB = Path(__file__).resolve().parents[1] / "src" / "pleed" / "web"


# ---- static page -----------------------------------------------------------------------


PAGE_SCRIPTS = sorted(p.name for p in WEB.glob("*.js"))  # every module of the page
UI_MODULES = [n for n in PAGE_SCRIPTS if n not in ("i18n.js", "logic.js", "theme.js")]  # they call t()


@pytest.mark.parametrize(
    "path, content_type",
    [
        ("/ui/", "text/html"),
        ("/ui/index.html", "text/html"),
        *((f"/ui/{name}", "text/javascript") for name in PAGE_SCRIPTS),
        ("/ui/style.css", "text/css"),
        ("/ui/tokens.css", "text/css"),
        ("/ui/favicon.svg", "image/svg+xml"),
    ],
)
def test_ui_served_with_csp(client, path, content_type):
    r = client.get(path)  # no token: the page itself is open, its API is not
    assert r.status_code == 200
    assert r.headers["content-type"].startswith(content_type)
    assert r.headers["content-security-policy"] == CSP
    assert r.headers["x-content-type-options"] == "nosniff"
    # Revalidated on every load: after an upgrade the browser must not keep running the old page.
    assert r.headers["cache-control"] == "no-cache"


@pytest.mark.parametrize("path, status", [("/ui", 307), ("/ui/nope.js", 404)])
def test_ui_csp_also_on_redirect_and_missing_file(client, path, status):
    r = client.get(path, follow_redirects=False)
    assert r.status_code == status
    assert r.headers["content-security-policy"] == CSP
    assert r.headers["x-content-type-options"] == "nosniff"


def test_ui_path_traversal_refused(client):
    r = client.get("/ui/..%2f..%2fconfig.py")
    assert r.status_code == 404


def test_api_responses_carry_no_csp(client, auth):
    assert "content-security-policy" not in client.get("/v1/status", headers=auth).headers


def test_html_has_no_inline_script_or_style():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert "<style" not in html.lower()
    assert not re.search(r"\sstyle\s*=", html, re.IGNORECASE)
    assert not re.search(r"\son[a-z]+\s*=", html, re.IGNORECASE)  # onclick=...
    scripts = re.findall(r"<script\b([^>]*)>(.*?)</script>", html, re.IGNORECASE | re.DOTALL)
    assert scripts, "the page needs its script"
    for attrs, body in scripts:
        assert "src=" in attrs and not body.strip()
    for url in re.findall(r"""(?:src|href)\s*=\s*["']([^"']+)""", html, re.IGNORECASE):
        assert not re.match(r"^(https?:)?//", url), f"external resource {url}"


@pytest.mark.parametrize("name", PAGE_SCRIPTS)
def test_js_never_renders_data_as_html(name):
    source = (WEB / name).read_text(encoding="utf-8")
    for forbidden in (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "eval(",
        "new Function",
    ):
        assert forbidden not in source, f"{name} uses {forbidden}"


def _node(script: str):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    out = subprocess.run(
        [node, "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=120,  # a cold node start on a shared Windows CI runner has taken over 30 s
    ).stdout
    return json.loads(out)


def _module_url(name: str) -> str:
    return json.dumps((WEB / name).as_uri())


def _i18n() -> dict:
    return _node(
        f"import {{STRINGS, LANGUAGES}} from {_module_url('i18n.js')};"
        "console.log(JSON.stringify({keys: Object.fromEntries("
        "Object.entries(STRINGS).map(([k, v]) => [k, Object.keys(v)])), languages: LANGUAGES}));"
    )


def _i18n_keys() -> dict[str, set[str]]:
    return {lang: set(keys) for lang, keys in _i18n()["keys"].items()}


def test_i18n_has_the_same_keys_in_english_and_russian():
    keys = _i18n_keys()
    assert set(keys) == {"en", "ru"}
    assert keys["en"] == keys["ru"]
    assert len(keys["en"]) > 40


def _ui_source() -> str:
    return "\n".join((WEB / name).read_text(encoding="utf-8") for name in UI_MODULES)


def test_i18n_covers_every_key_the_page_uses():
    keys = _i18n_keys()["en"]
    source = _ui_source()
    used = set(re.findall(r"""\bt\(\s*["']([\w.]+)["']""", source))
    html = (WEB / "index.html").read_text("utf-8")
    html_used = set(re.findall(r"""data-i18n(?:-[a-z]+)?\s*=\s*["']([\w.]+)["']""", html))
    assert used | html_used
    assert (used | html_used) - keys == set()


CALENDAR_ERROR_CODES = (
    "bad_address", "link_rejected", "web_page", "not_ical", "unreadable", "redirects", "http_error",
    "timeout", "too_large", "network", "not_modified", "no_secret", "unexpected",
)  # fmt: skip
SECTIONS = (
    "recording",
    "transcription",
    "outputs",
    "calendar",
    "names",
    "glossary",
    "hooks",
    "sessions",
    "about",
)


def test_i18n_covers_the_keys_built_at_runtime():
    """``t(`start.${m}`)`, ``label("fmt", type)``: every prefix the page builds must be known here and
    exist for every value."""
    from pleed.outputs.naming import PLACEHOLDERS

    i18n = _i18n()
    keys = set(i18n["keys"]["en"])
    expected = {
        "start": get_args(config.StartMode),
        "platform": config.PLATFORM_NAMES,
        "state": get_args(State),
        "lang": ["auto", *i18n["languages"]],
        "nav": SECTIONS,
        "calerr": CALENDAR_ERROR_CODES,
        "engerr": ("unavailable", "model_missing", "failed", "busy", "request"),
        "ph": PLACEHOLDERS,
        "fmt": config.OUTPUT_TYPES,
        "prov": get_args(config.RefineProvider),
    }
    source = _ui_source()
    prefixes = set(re.findall(r"\bt\(`([\w]+)\.\$\{", source))
    prefixes |= set(re.findall(r"""\blabel\(\s*["'](\w+)["']""", source))
    assert prefixes, "the page builds no keys at runtime? update this test"
    assert prefixes <= set(expected), (
        f"new runtime key prefix, list its values here: {prefixes - set(expected)}"
    )
    for prefix in prefixes:
        missing = {f"{prefix}.{value}" for value in expected[prefix]} - keys
        assert not missing, missing
    # Keys completed by a known suffix.
    for key in ("cal.fix_relink", "cal.fix_network", "out.dir_empty", "out.dir_relative",
                "out.err_dir_empty", "out.err_dir_relative"):  # fmt: skip
        assert key in keys, key


def test_calendar_error_codes_are_the_ones_the_daemon_uses():
    from pleed import calendar
    from pleed.calendar import feeds

    source = Path(feeds.__file__).read_text("utf-8")
    raised = set(re.findall(r"""FeedError\([^)]*?,\s*"(\w+)"\)""", source, re.S))
    raised |= set(calendar.LINK_ERROR_CODES) | {"no_secret", "unexpected", "network", "timeout"}
    assert raised <= set(CALENDAR_ERROR_CODES), raised - set(CALENDAR_ERROR_CODES)


def test_exclude_hint_states_the_rule_in_both_languages():
    strings = _node(
        f"import {{STRINGS}} from {_module_url('i18n.js')};"
        "const k = 'rec.exclude_hint';"
        "console.log(JSON.stringify({en: STRINGS.en[k], ru: STRINGS.ru[k]}));"
    )
    for phrase in ("meeting title", "meeting code", "case-insensitive", "not recorded at all"):
        assert phrase in strings["en"]
    for phrase in ("названия", "кода встречи", "без учёта регистра", "не записываются"):
        assert phrase in strings["ru"]


def test_empty_sessions_text_names_every_platform_with_an_adapter():
    strings = _node(
        f"import {{STRINGS}} from {_module_url('i18n.js')};"
        "console.log(JSON.stringify({en: STRINGS.en['ses.empty'], ru: STRINGS.ru['ses.empty']}));"
    )
    for name in ("Google Meet", "Telemost", "Discord", "Zoom"):
        assert name in strings["en"]
    for name in ("Google Meet", "Телемост", "Discord", "Zoom"):
        assert name in strings["ru"]


# ---- logic.js: alias rows, URL mask, schema lookups (run with node) ------------------------


def _logic(expression: str):
    return _node(f"import * as L from {_module_url('logic.js')}; console.log(JSON.stringify({expression}));")


def test_typing_an_alias_name_never_overwrites_another_alias():
    # {"Ann": "Anna K"} plus a new row typed one letter at a time: "A", "An", "Ann", "Anna".
    result = _logic(
        """(() => {
          const rows = L.aliasRowsFrom({Ann: "Anna K"});
          rows.push({from: "", to: ""});
          const steps = [];
          for (const typed of ["A", "An", "Ann", "Anna"]) {
            rows[1].from = typed;
            steps.push({rows: structuredClone(rows), problems: L.aliasProblems(rows).map(p => p.kind)});
          }
          rows[1].to = "Anna Two";
          return {steps, final: L.aliasesFromRows(rows)};
        })()"""
    )
    for step in result["steps"]:
        assert [r["from"] for r in step["rows"]][0] == "Ann"
        assert step["rows"][0]["to"] == "Anna K"  # the original row is never touched
    assert result["steps"][2]["problems"] == ["empty_to", "duplicate"]  # typed "Ann": flagged, not merged
    assert result["steps"][3]["problems"] == ["empty_to"]
    assert result["final"] == {"Ann": "Anna K", "Anna": "Anna Two"}


def test_alias_rows_report_empty_and_duplicate_names_instead_of_dropping_them():
    result = _logic(
        """(() => {
          const rows = [
            {from: "Ann", to: "A"}, {from: "  ann ", to: "B"}, {from: "", to: "C"}, {from: "Bob", to: " "},
          ];
          return {
            problems: L.aliasProblems(rows),
            throws: (() => { try { L.aliasesFromRows(rows); return false; } catch { return true; } })(),
          };
        })()"""
    )
    assert result["problems"] == [
        {"index": 1, "kind": "duplicate", "name": "  ann ", "of": 0},
        {"index": 2, "kind": "empty_from", "name": ""},
        {"index": 3, "kind": "empty_to", "name": "Bob"},
    ]
    assert result["throws"] is True


def test_alias_names_compare_like_the_daemon_does():
    result = _logic(
        """L.aliasProblems([
          {from: "Anna   Petrova", to: "x"}, {from: "anna petrova", to: "y"},
        ]).map(p => p.kind)"""
    )
    assert result == ["duplicate"]


def test_alias_rows_roundtrip_the_object_in_order():
    aliases = {"b": "B", "a": "A", "Ольга": "О"}
    assert _logic(f"L.aliasesFromRows(L.aliasRowsFrom({json.dumps(aliases)}))") == aliases
    assert list(_logic(f"L.aliasesFromRows(L.aliasRowsFrom({json.dumps(aliases)}))")) == ["b", "a", "Ольга"]


@pytest.mark.parametrize(
    "url, masked",
    [
        (
            "https://user:pw@hooks.example.com:8443/services/T0/B0/secret?x=1#f",
            "https://hooks.example.com:8443/...",
        ),
        ("http://127.0.0.1:9000/hook", "http://127.0.0.1:9000/..."),
        ("not a url", None),
        ("", None),
    ],
)
def test_webhook_url_is_masked_to_scheme_and_host(url, masked):
    assert _logic(f"L.maskUrl({json.dumps(url)})") == masked


def test_schema_helpers_read_enums_and_defaults():
    schema = config.Settings.model_json_schema()
    answer = _logic(
        f"""(() => {{
          const schema = {json.dumps(schema)};
          return {{
            start: L.enumFromSchema(schema, "PlatformSettings", "start"),
            type: L.enumFromSchema(schema, "OutputSettings", "type"),
            filename: L.defaultFromSchema(schema, "OutputSettings", "filename"),
            missing: L.enumFromSchema(schema, "Nope", "x"),
            withCurrent: L.choicesWith(["a"], "z"),
            sameCurrent: L.choicesWith(["a"], "a"),
          }};
        }})()"""
    )
    assert answer["start"] == list(get_args(config.StartMode))
    assert answer["type"] == list(config.OUTPUT_TYPES)
    assert answer["filename"] == config.OutputSettings.model_fields["filename"].default
    assert answer["missing"] == []
    assert answer["withCurrent"] == ["a", "z"]
    assert answer["sameCurrent"] == ["a"]


def test_output_types_in_the_schema_match_the_writers():
    assert set(config.OUTPUT_TYPES) == set(WRITERS)


def test_page_has_no_copies_of_config_enums():
    source = (WEB / "app.js").read_text(encoding="utf-8")
    assert "START_MODES" not in source and "OUTPUT_TYPES" not in source
    assert '"{date} {time}' not in source


# ---- GET /v1/settings ------------------------------------------------------------------


def test_settings_get_marks_hooks_readonly(client, auth):
    body = client.get("/v1/settings", headers=auth).json()
    assert set(body) == {"settings", "schema", "readonly", "config_path", "revision"}
    assert body["readonly"] == ["hooks"]
    assert body["settings"]["platforms"]["meet"] == {"enabled": True, "start": "ask", "engines": None}
    assert body["schema"]["$defs"]["PlatformSettings"]["properties"]["engines"]["anyOf"][0]["type"] == "array"
    assert body["schema"]["type"] == "object"
    assert "platforms" in body["schema"]["properties"]


def test_extension_config_carries_the_exclude_list(client, auth):
    assert client.get("/v1/extension-config", headers=auth).json()["exclude"] == []
    current = client.get("/v1/settings", headers=auth).json()["settings"]
    current["recording"]["exclude"] = ["standup", "HR-"]
    assert client.put("/v1/settings", json=current, headers=auth).status_code == 200
    assert client.get("/v1/extension-config", headers=auth).json()["exclude"] == ["standup", "HR-"]


def test_settings_put_roundtrip_changes_start_mode(client, auth):
    current = client.get("/v1/settings", headers=auth).json()["settings"]
    current["platforms"]["meet"]["start"] = "always"
    r = client.put("/v1/settings", json=current, headers={**auth, "Origin": BASE})
    assert r.status_code == 200
    assert r.json()["platforms"]["meet"]["start"] == "always"
    assert config.load().platforms["meet"].start == "always"
    assert 'start = "always"' in config.path().read_text(encoding="utf-8")
    assert (
        client.get("/v1/settings", headers=auth).json()["settings"]["platforms"]["meet"]["start"] == "always"
    )


def test_settings_put_without_hooks_is_what_the_page_sends(client, auth):
    stored = config.load()
    stored.hooks.run_command = ["echo", "done"]
    config.save(stored)
    body = client.get("/v1/settings", headers=auth).json()
    current = body["settings"]
    for key in body["readonly"]:
        del current[key]
    current["general"]["own_name"] = "Alex"
    assert client.put("/v1/settings", json=current, headers=auth).status_code == 200
    after = config.load()
    assert after.general.own_name == "Alex"
    assert after.hooks.run_command == ["echo", "done"]


def test_ui_requires_token_for_api(client, auth):
    assert client.get("/ui/").status_code == 200
    for method, path in [
        ("GET", "/v1/settings"),
        ("PUT", "/v1/settings"),
        ("GET", "/v1/engines"),
        ("GET", "/v1/sessions"),
        ("GET", "/v1/status"),
    ]:
        r = client.request(method, path, headers={"Origin": BASE})
        assert r.status_code == 401, (method, path)
    r = client.get("/v1/settings", headers={"Origin": BASE, "Authorization": "Bearer wrong"})
    assert r.status_code == 401
    assert client.get("/v1/settings", headers={**auth, "Origin": BASE}).status_code == 200


def test_ui_token_from_the_cli_works_for_the_page(client, pairing):
    token = pairing.new_ui_token()
    r = client.get("/v1/engines", headers={"Authorization": f"Bearer {token}", "Origin": BASE})
    assert r.status_code == 200


# ---- engines: key_set ------------------------------------------------------------------


def _by_name(rows):
    return {row["name"]: row for row in rows}


def test_engines_report_whether_a_key_is_stored(client, auth):
    rows = _by_name(client.get("/v1/engines", headers=auth).json())
    assert rows["openai"]["key_set"] is False
    assert rows["faster-whisper"]["key_set"] is None
    assert rows["mlx-whisper"]["key_set"] is None

    secrets.set("openai", "sk-secret-value")
    response = client.get("/v1/engines", headers=auth)
    assert _by_name(response.json())["openai"]["key_set"] is True
    assert "sk-secret-value" not in response.text


def test_engines_key_set_checks_the_keychain_entry_the_engine_names(memory_keyring):
    needs = engines.registry["openai"].info.needs_key
    memory_keyring.set_password(secrets.SERVICE, needs, "k")
    assert _by_name(engines.describe_all(config.Settings()))["openai"]["key_set"] is True
    memory_keyring.delete_password(secrets.SERVICE, needs)
    assert _by_name(engines.describe_all(config.Settings()))["openai"]["key_set"] is False


def test_engines_and_calendars_load_when_the_keychain_cannot_be_read(client, auth):
    """Headless Linux without a keyring backend, or a locked keychain: the page still loads."""
    import keyring
    from keyring.backends import fail

    s = config.load()
    s.calendars = [config.CalendarSettings(id="work", label="Work")]
    config.save(s)
    previous = keyring.get_keyring()
    keyring.set_keyring(fail.Keyring())
    try:
        engines_r = client.get("/v1/engines", headers=auth)
        calendars_r = client.get("/v1/calendars", headers=auth)
    finally:
        keyring.set_keyring(previous)
    assert engines_r.status_code == 200
    row = _by_name(engines_r.json())["openai"]
    assert row["key_set"] is None and row["available"] is False and "keychain" in row["reason"]
    assert calendars_r.status_code == 200
    (cal,) = calendars_r.json()
    assert (
        cal["last_sync"]["error_code"] == "keychain_unavailable"
        and cal["last_sync"]["fix_kind"] == "keychain"
    )


def test_engines_never_log_the_key(memory_keyring, caplog):
    memory_keyring.set_password(secrets.SERVICE, engines.registry["openai"].info.needs_key, "sk-hidden")
    with caplog.at_level("DEBUG"):
        engines.describe_all(config.Settings())
    assert "sk-hidden" not in caplog.text


# ---- packaging -------------------------------------------------------------------------


def test_web_files_exist_for_the_wheel():
    assert {p.name for p in WEB.iterdir()} >= {
        "index.html", "app.js", "i18n.js", "logic.js", "style.css", "tokens.css", "icons.js", "theme.js",
        "favicon.svg", "glossary.js", "edits.js", "page-icons.js",
    }  # fmt: skip


def test_page_has_its_favicon():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert '<link rel="icon" href="favicon.svg" type="image/svg+xml">' in html
    assert (WEB / "favicon.svg").read_text(encoding="utf-8").startswith("<svg ")


def test_page_modules_import_only_each_other():
    for name in PAGE_SCRIPTS:
        source = (WEB / name).read_text(encoding="utf-8")
        for target in re.findall(r"""^import .*? from ["']([^"']+)["']""", source, re.M):
            assert target.startswith("./") and (WEB / target[2:]).is_file(), (name, target)


# ---- Task 7: endpoints the redesigned page uses -------------------------------------------

SID = "meet-20261204T101530-k3x7"
OTHER_SID = "meet-20261204T111530-zz22"
NOW_MS = 1_800_000_000_000


def _start(sid: str, title: str = "Weekly") -> dict:
    return {
        "type": "session_start",
        "protocol": 1,
        "session": sid,
        "platform": "meet",
        "meeting_code": "abc-defg-hij",
        "title": title,
        "url": "https://meet.example.test/abc-defg-hij",
        "started_at": NOW_MS - 600_000,
        "ext_version": "0.1.0",
        "browser": "chrome/120",
    }


class Recorder:
    def __init__(self, result=None):
        self.calls: list = []
        self.result = result

    def __call__(self, *args):
        self.calls.append(args)
        return self.result


@pytest.fixture
def store(tmp_path) -> SessionStore:
    return SessionStore(tmp_path / "sessions")


@pytest.fixture
def make_client(store, pairing):
    def build(**kwargs) -> TestClient:
        kwargs.setdefault("engines_provider", lambda: engines.describe_all(config.load()))
        app = create_app(store, ConfigProvider, pairing=pairing, chrome_extension_id="", **kwargs)
        return TestClient(app, base_url=BASE)

    return build


def _done_session(store: SessionStore, tmp_path: Path, sid: str = SID) -> list[str]:
    store.append_events(sid, [_start(sid)], now_ms=NOW_MS)
    out = tmp_path / "out" / sid
    out.mkdir(parents=True)
    files = [out / "Weekly.md", out / "Weekly.json"]
    for f in files:
        f.write_text("x", encoding="utf-8")
    store.set_state(sid, "done", outputs=[str(f) for f in files], done_at=NOW_MS)
    return [str(f) for f in files]


def test_reveal_endpoint_opens_only_session_outputs(make_client, store, auth, tmp_path):
    revealer = Recorder()
    client = make_client(revealer=revealer)
    outputs = _done_session(store, tmp_path)
    other = _done_session(store, tmp_path, OTHER_SID)
    url = f"/v1/sessions/{SID}/reveal"

    assert client.post(url, json={"path": outputs[1]}, headers=auth).json() == {"ok": True}
    assert revealer.calls == [(Path(outputs[1]),)]
    # No path: the first output.
    assert client.post(url, headers=auth).status_code == 200
    assert revealer.calls[-1] == (Path(outputs[0]),)

    # Anything that is not one of this session's outputs is refused and nothing is opened.
    for path in [other[0], "/etc/passwd", str(Path(outputs[0]).parent), outputs[0] + "/../Weekly.json"]:
        r = client.post(url, json={"path": path}, headers=auth)
        assert r.status_code == 403, path
        assert r.json()["error"] == "not_an_output"
    assert len(revealer.calls) == 2

    # An output that was deleted since: 404, nothing opened.
    Path(outputs[1]).unlink()
    r = client.post(url, json={"path": outputs[1]}, headers=auth)
    assert r.status_code == 404 and r.json()["error"] == "missing_file"
    assert len(revealer.calls) == 2
    assert client.post(url, json={"path": 5}, headers=auth).status_code == 400
    assert client.post(url, json={"path": outputs[0]}).status_code == 401


def test_reveal_endpoint_without_outputs(make_client, store, auth):
    client = make_client(revealer=Recorder())
    store.append_events(SID, [_start(SID)], now_ms=NOW_MS)
    r = client.post(f"/v1/sessions/{SID}/reveal", headers=auth)
    assert r.status_code == 404 and r.json()["error"] == "no_outputs"


def test_engine_test_endpoint_local_only_without_confirm(make_client, auth):
    tester = Recorder({"ok": True, "text": "привет", "seconds": 1.2, "audio_seconds": 6.0})
    client = make_client(engine_tester=tester)

    r = client.post("/v1/engines/faster-whisper/test", headers=auth)
    assert r.status_code == 200
    assert r.json() == {
        "engine": "faster-whisper", "kind": "local", "ok": True, "text": "привет", "seconds": 1.2,
        "audio_seconds": 6.0,
    }  # fmt: skip
    assert tester.calls == [("faster-whisper",)]

    # A cloud engine is never called without a confirmation that names it.
    for body in (None, {}, {"confirm": True}, {"confirm": "yes"}, {"confirm": "faster-whisper"}):
        r = client.post("/v1/engines/openai/test", json=body, headers=auth)
        assert r.status_code == 409, body
        assert r.json() == {"error": "confirm_required", "detail": {"provider": "OpenAI", "engine": "openai"}}
    assert tester.calls == [("faster-whisper",)]

    r = client.post("/v1/engines/openai/test", json={"confirm": "openai"}, headers=auth)
    assert r.status_code == 200 and r.json()["kind"] == "cloud"
    assert tester.calls[-1] == ("openai",)

    # auto resolves to this computer's local engine; unknown names are refused.
    client.post("/v1/engines/auto/test", headers=auth)
    assert tester.calls[-1] == (engines.auto_engine(),)
    assert client.post("/v1/engines/nope/test", headers=auth).status_code == 404
    assert client.post("/v1/engines/faster-whisper/test").status_code == 401


def test_engine_test_runs_one_at_a_time(make_client, auth):
    import threading

    gate = threading.Event()
    started = threading.Event()

    def slow(name):
        started.set()
        gate.wait(5)
        return {"ok": True}

    client = make_client(engine_tester=slow)
    results = {}

    def first():
        results["first"] = client.post("/v1/engines/faster-whisper/test", headers=auth)

    worker = threading.Thread(target=first)
    worker.start()
    assert started.wait(5)
    second = client.post("/v1/engines/mlx-whisper/test", headers=auth)
    gate.set()
    worker.join(5)
    assert second.status_code == 409 and second.json()["error"] == "busy"
    assert results["first"].status_code == 200


def test_engine_sample_is_packaged():
    sample = Path(engine_sample.__file__).parent / "assets" / "sample.wav"
    fixture = Path(__file__).parent / "fixtures" / "audio" / "speech_ru.wav"
    assert sample.read_bytes() == fixture.read_bytes()
    audio = engine_sample.load_sample()
    assert audio.dtype.name == "float32" and 4.5 * 16_000 <= len(audio) <= 6.5 * 16_000
    assert 0.01 < float(abs(audio).max()) <= 1.0


def test_engine_test_runs_the_sample_through_a_local_engine(monkeypatch):
    from pleed.engines.fake import FakeEngine

    monkeypatch.setitem(engines.registry, "fake", FakeEngine)
    result = engine_sample.run_sample("fake", config.Settings())
    assert result["ok"] is True
    assert result["text"] == f"<{len(engine_sample.load_sample())}>"
    assert result["audio_seconds"] == pytest.approx(len(engine_sample.load_sample()) / 16_000, abs=0.01)
    assert result["seconds"] >= 0


def test_engine_test_reports_problems_instead_of_raising(monkeypatch):
    from pleed.engines.fake import FakeEngine

    class Missing(FakeEngine):
        def model_cached(self):
            return False

    class Broken(FakeEngine):
        def available(self):
            return False, "not installed: pip install x"

    monkeypatch.setitem(engines.registry, "fake", Missing)
    missing = engine_sample.run_sample("fake", config.Settings())
    assert missing["ok"] is False and missing["error_code"] == "model_missing"
    assert "pleed engines test fake" in missing["fix"]

    monkeypatch.setitem(engines.registry, "fake", Broken)
    broken = engine_sample.run_sample("fake", config.Settings())
    assert broken == {"ok": False, "error_code": "unavailable", "error": "not installed: pip install x"}

    settings = config.Settings()
    settings.transcription.options["fake"] = {"script": [{"error": "boom"}]}
    monkeypatch.setitem(engines.registry, "fake", FakeEngine)
    failed = engine_sample.run_sample("fake", settings)
    assert failed["ok"] is False and failed["error_code"] == "failed" and "boom" in failed["error"]


def test_engine_test_subprocess_answers_json(monkeypatch):
    """The daemon runs the test in a child process (a model never stays loaded in the daemon)."""
    calls = {}

    def run(argv, **kwargs):
        calls.update(argv=argv, **kwargs)
        return subprocess.CompletedProcess(argv, 0, stdout='noise\n{"ok": true, "text": "hi"}\n', stderr="")

    monkeypatch.setattr(engine_sample.subprocess, "run", run)
    assert engine_sample.run_in_child("faster-whisper") == {"ok": True, "text": "hi"}
    assert calls["argv"] == [sys.executable, "-m", "pleed.engine_sample", "faster-whisper"]
    assert calls.get("shell", False) is False and calls["timeout"] > 0

    def crash(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="Traceback ...\nRuntimeError: no\n")

    monkeypatch.setattr(engine_sample.subprocess, "run", crash)
    answer = engine_sample.run_in_child("faster-whisper")
    assert answer["ok"] is False and answer["error_code"] == "failed"
    assert "RuntimeError: no" in answer["error"]


def test_engines_list_names_the_provider_and_install_command(client, auth):
    rows = _by_name(client.get("/v1/engines", headers=auth).json())
    assert rows["openai"]["provider"] == "OpenAI"
    assert rows["faster-whisper"]["provider"] is None
    for name in ("faster-whisper", "mlx-whisper"):
        row = rows[name]
        assert "install_command" in row
        if row["install_command"] is not None:
            assert row["install_command"] and not row["available"]


def test_doctor_endpoint_is_localized_by_lang(make_client, auth):
    seen = []

    def provider(lang):
        seen.append(lang)
        return [{"id": "daemon_reachable", "ok": True, "message": f"m-{lang}", "fix": "", "warn": False}]

    client = make_client(doctor_provider=provider)
    assert client.get("/v1/doctor", headers=auth).json()[0]["message"] == "m-en"
    assert client.get("/v1/doctor?lang=ru", headers=auth).json()[0]["message"] == "m-ru"
    assert seen == ["en", "ru"]
    assert client.get("/v1/doctor?lang=de", headers=auth).status_code == 400
    assert client.get("/v1/doctor").status_code == 401


def test_status_reports_paired_browsers_but_no_paths(make_client, pairing, auth):
    client = make_client()
    before = client.get("/v1/status", headers=auth).json()["paired_browsers"]
    pairing.redeem(pairing.new_code())
    status = client.get("/v1/status", headers=auth).json()
    assert status["paired_browsers"] == before + 1
    # The status is polled by every token holder (the extension too): no file system paths in it.
    assert "config_path" not in status


def _provider_with_path(where: Path):
    class Provider:
        load = staticmethod(config.load)
        save = staticmethod(config.save)

        @staticmethod
        def path() -> Path:
            return where

    return Provider


def test_settings_name_the_settings_file_with_the_home_folder_as_tilde(store, pairing, auth):
    home = Path.home()
    for where, shown in [
        (home / ".config" / "pleed" / "config.toml", str(Path("~", ".config", "pleed", "config.toml"))),
        (Path("/etc/pleed/config.toml"), str(Path("/etc/pleed/config.toml"))),
    ]:
        app = create_app(store, _provider_with_path(where), pairing=pairing, chrome_extension_id="")
        body = TestClient(app, base_url=BASE).get("/v1/settings", headers=auth).json()
        assert body["config_path"] == shown


def test_sessions_list_carries_speakers_and_coverage(make_client, store, auth, tmp_path):
    client = make_client()
    _done_session(store, tmp_path)
    store.append_events(OTHER_SID, [_start(OTHER_SID, "Other")], now_ms=NOW_MS)
    transcript = {
        "session_id": SID,
        "speakers": [
            {"id": "a", "name": "Ann", "attribution": "stream"},
            {"id": "b", "name": "Bob", "attribution": "signal"},
            {"id": "c", "name": None, "attribution": "unresolved"},
            {"id": "d", "name": "Dan", "attribution": "mixed"},
            {"id": "overlap:a+d", "name": "Ann + Dan", "attribution": "overlap", "members": ["a", "d"]},
            {"id": "unattributed", "name": "Unattributed", "attribution": "unresolved"},
        ],
        "coverage": 0.8731,
    }
    (store.session_dir(SID) / "transcript.json").write_text(json.dumps(transcript), encoding="utf-8")
    rows = {r["id"]: r for r in client.get("/v1/sessions", headers=auth).json()}
    # people only: the overlap group and the unattributed pseudo-speaker are not counted
    assert rows[SID]["speakers"] == 4
    assert rows[SID]["coverage"] == 0.8731
    assert rows[SID]["attribution"] == {"stream": 1, "signal": 1, "mixed": 1, "unresolved": 1}
    assert rows[OTHER_SID]["speakers"] is None and rows[OTHER_SID]["coverage"] is None
    (store.session_dir(SID) / "transcript.json").write_text("{broken", encoding="utf-8")
    assert {r["id"]: r for r in client.get("/v1/sessions", headers=auth).json()}[SID]["speakers"] is None


def test_sessions_list_says_which_sessions_can_be_processed_again(make_client, store, auth, tmp_path):
    client = make_client()
    _done_session(store, tmp_path)  # done, no audio (retention or keep_audio off), no failed hooks
    store.append_events(OTHER_SID, [_start(OTHER_SID, "Other")], now_ms=NOW_MS)
    store.put_chunk(OTHER_SID, "lane0", 0, 1, b"AUDIO", now_ms=NOW_MS)
    store.set_state(OTHER_SID, "done")
    rows = {r["id"]: r for r in client.get("/v1/sessions", headers=auth).json()}
    assert rows[SID]["retryable"] is False
    assert rows[OTHER_SID]["retryable"] is True


def test_filename_placeholders_in_the_schema_match_the_daemon():
    from pleed.outputs.naming import PLACEHOLDERS

    schema = config.Settings.model_json_schema()
    prop = schema["$defs"]["OutputSettings"]["properties"]["filename"]
    assert prop["placeholders"] == list(PLACEHOLDERS)


# ---- logic.js: chain, unsaved changes, outputs, file name preview (run with node) ---------------


def test_chain_reorder_keeps_unique_names():
    result = _logic(
        """(() => {
          const chain = ["auto", "openai", "faster-whisper"];
          const moves = [
            L.moveItem(chain, 0, 2), L.moveItem(chain, 2, 0), L.moveItem(chain, 1, 1),
            L.moveItem(chain, 0, 99), L.moveItem(chain, -3, 1),
          ];
          return {
            moves,
            original: chain,
            added: L.addUnique(chain, "openai"),
            addedNew: L.addUnique(chain, "mlx-whisper"),
            deduped: L.uniqueChain(["openai", "auto", "openai", "", "auto"]),
            candidates: L.chainCandidates(["openai"], ["mlx-whisper", "openai", "faster-whisper"]),
          };
        })()"""
    )
    assert result["moves"] == [
        ["openai", "faster-whisper", "auto"],
        ["faster-whisper", "auto", "openai"],
        ["auto", "openai", "faster-whisper"],
        ["openai", "faster-whisper", "auto"],
        ["openai", "auto", "faster-whisper"],
    ]
    for moved in result["moves"]:
        assert sorted(moved) == sorted(result["original"])  # nothing lost, nothing doubled
    assert result["original"] == ["auto", "openai", "faster-whisper"]  # never changed in place
    assert result["added"] == ["auto", "openai", "faster-whisper"]
    assert result["addedNew"] == ["auto", "openai", "faster-whisper", "mlx-whisper"]
    assert result["deduped"] == ["openai", "auto"]
    assert result["candidates"] == ["auto", "mlx-whisper", "faster-whisper"]


def test_unsaved_indicator_tracks_changes():
    result = _logic(
        """(() => {
          const draft = {settings: {general: {own_name: "Al"}, calendars: [{id: "w", enabled: true}]},
                         aliasRows: [{from: "A", to: "B"}]};
          const baseline = structuredClone(draft);
          const steps = [L.isDirty(baseline, draft)];
          draft.settings.general.own_name = "Alex"; steps.push(L.isDirty(baseline, draft));
          draft.settings.general.own_name = "Al"; steps.push(L.isDirty(baseline, draft));
          draft.aliasRows.push({from: "", to: ""}); steps.push(L.isDirty(baseline, draft));
          draft.aliasRows.pop(); steps.push(L.isDirty(baseline, draft));
          // Key order never counts as a change.
          const reordered = {aliasRows: [{to: "B", from: "A"}],
                             settings: {calendars: [{enabled: true, id: "w"}], general: {own_name: "Al"}}};
          steps.push(L.isDirty(baseline, reordered));
          // A calendar added through its own route lands in both: still clean.
          const cal = {id: "h", enabled: true};
          draft.settings.calendars.push(structuredClone(cal));
          baseline.settings.calendars.push(structuredClone(cal));
          steps.push(L.isDirty(baseline, draft));
          draft.settings.calendars[1].enabled = false; steps.push(L.isDirty(baseline, draft));
          return steps;
        })()"""
    )
    assert result == [False, True, False, True, False, False, False, True]


def test_outputs_group_into_destinations_and_back_without_losing_anything():
    outputs = [
        {"type": "markdown", "dir": "~/t", "filename": "{date} {title}", "template": "~/my.j2"},
        {"type": "json", "dir": "~/t", "filename": "{date} {title}", "extra_key": 1},
        {"type": "srt", "dir": "/subs", "filename": "{title}"},
    ]
    result = _logic(
        f"""(() => {{
          const outputs = {json.dumps(outputs)};
          const groups = L.groupOutputs(outputs);
          const back = L.outputsFromGroups(groups);
          const edited = structuredClone(groups);
          edited[0].dir = "~/notes";
          edited[0] = L.toggleType(edited[0], "txt", true);
          edited[0] = L.toggleType(edited[0], "json", false);
          edited[1].filename = "{{code}}";
          return {{groups: groups.map(g => ({{dir: g.dir, filename: g.filename, types: L.groupTypes(g)}})),
                   back, edited: L.outputsFromGroups(edited)}};
        }})()"""
    )
    assert result["groups"] == [
        {"dir": "~/t", "filename": "{date} {title}", "types": ["markdown", "json"]},
        {"dir": "/subs", "filename": "{title}", "types": ["srt"]},
    ]
    assert result["back"] == outputs
    assert result["edited"] == [
        {"type": "markdown", "dir": "~/notes", "filename": "{date} {title}", "template": "~/my.j2"},
        {"type": "txt", "dir": "~/notes", "filename": "{date} {title}"},
        {"type": "srt", "dir": "/subs", "filename": "{code}"},
    ]


def test_filename_preview_follows_the_daemon_rules():
    schema = config.Settings.model_json_schema()
    result = _logic(
        f"""(() => {{
          const schema = {json.dumps(schema)};
          const placeholders = L.schemaProperty(schema, "OutputSettings", "filename").placeholders;
          const sample = {{date: "2026-12-04", time: "1030", platform: "meet", title: "Weekly: plan/Q1",
                          code: "abc-defg-hij", session: "meet-20261204T103000-abcd"}};
          return {{
            plain: L.previewFilename("{{date}} {{time}} {{platform}} {{title}}", sample, placeholders, "md"),
            unknown: L.previewFilename("{{date}} {{who}}", sample, placeholders, "md"),
            empty: L.previewFilename("", sample, placeholders, "json"),
            long: L.previewFilename("x".repeat(300), sample, placeholders, "srt").name.length,
            ext: [L.extensionFor("markdown"), L.extensionFor("vtt")],
            dirs: ["", "notes", "~/t", "/abs", "C:\\\\Users\\\\x"].map(L.dirProblem),
          }};
        }})()"""
    )
    assert result["plain"] == {"name": "2026-12-04 1030 meet Weekly plan Q1.md"}
    assert result["unknown"] == {"error": "unknown", "placeholder": "who"}
    assert result["empty"] == {"name": "transcript.json"}
    assert result["long"] == 120
    assert result["ext"] == ["md", "vtt"]
    assert result["dirs"] == ["empty", "relative", None, None, None]


def test_small_formatters():
    result = _logic(
        """({
          durations: [0, 42_000, 754_000, 3_903_000, null].map(L.formatDuration),
          levels: [0.95, 0.7, 0.2, null].map(L.coverageLevel),
          themes: [["system", true], ["system", false], ["light", true], ["dark", false], ["bogus", true]]
            .map(([pref, dark]) => L.resolveTheme(pref, dark)),
        })"""
    )
    assert result["durations"] == ["0:00", "0:42", "12:34", "1:05:03", ""]
    assert result["levels"] == ["good", "fair", "poor", "none"]
    assert result["themes"] == ["dark", "light", "light", "dark", "dark"]


# ---- design tokens: one file for the settings page and the extension ------------------------------

EXTENSION = Path(__file__).resolve().parents[2] / "extension"
TOKEN_NAMES = (
    "--ct-font", "--ct-font-mono", "--ct-space-1", "--ct-space-2", "--ct-space-3", "--ct-space-4",
    "--ct-radius", "--ct-bg", "--ct-surface", "--ct-fg", "--ct-fg-muted", "--ct-border", "--ct-accent",
    "--ct-accent-fg", "--ct-good", "--ct-warn", "--ct-bad", "--ct-focus",
)  # fmt: skip


def test_tokens_shared_with_extension_build():
    tokens = (WEB / "tokens.css").read_text(encoding="utf-8")
    for name in TOKEN_NAMES:
        assert f"{name}:" in tokens, name
    # Light and dark: the system preference and the manual toggle (html[data-theme]).
    assert "prefers-color-scheme: dark" in tokens and '[data-theme="dark"]' in tokens
    assert "prefers-reduced-motion" in tokens
    # The dark values are written twice (system preference, manual toggle): they must stay the same.
    dark = r'(?:not\(\[data-theme="light"\]\)|:root\[data-theme="dark"\]) \{(.*?)\}'
    blocks = re.findall(dark, tokens, re.S)
    assert len(blocks) == 2 and blocks[0].split() == blocks[1].split()
    assert not re.search(r"@import|url\(", tokens), "tokens load nothing (no fonts, no images)"
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert html.index('href="tokens.css"') < html.index('href="style.css"')

    if shutil.which("node") is None or not (EXTENSION / "node_modules" / "esbuild").exists():
        pytest.skip("node or the extension's node_modules are missing")
    shared = _node(
        f"import {{SHARED_FILES}} from {json.dumps((EXTENSION / 'build.mjs').as_uri())};"
        "console.log(JSON.stringify(SHARED_FILES));"
    )
    assert {Path(source).resolve(): name for name, source in shared.items()} == {
        (WEB / "tokens.css").resolve(): "tokens.css",
        (WEB / "favicon.svg").resolve(): "favicon.svg",
    }


# ---- fix round 1 ---------------------------------------------------------------------------


def _no_buffering(monkeypatch):
    """Request.body() buffers everything it is sent; the API must read through its size limit."""
    from starlette.requests import Request

    async def buffered(self):
        raise AssertionError("request.body() read an unbounded body")

    monkeypatch.setattr(Request, "body", buffered)


def test_optional_bodies_are_read_through_the_size_limit(make_client, store, auth, tmp_path, monkeypatch):
    revealer = Recorder()
    client = make_client(revealer=revealer, engine_tester=lambda name: {"ok": True})
    outputs = _done_session(store, tmp_path)
    _no_buffering(monkeypatch)
    url = f"/v1/sessions/{SID}/reveal"
    assert client.post(url, json={"path": outputs[1]}, headers=auth).status_code == 200
    assert client.post(url, headers=auth).status_code == 200  # empty body: the first output
    assert revealer.calls == [(Path(outputs[1]),), (Path(outputs[0]),)]
    assert client.post("/v1/engines/openai/test", headers=auth).json()["error"] == "confirm_required"
    assert client.post("/v1/engines/openai/test", json={"confirm": "openai"}, headers=auth).status_code == 200

    from pleed.server.app import SETTINGS_LIMIT

    def chunks():  # streamed, no Content-Length: the limit is checked while reading
        for _ in range(SETTINGS_LIMIT // 65536 + 2):
            yield b" " * 65536

    big = client.post(url, content=chunks(), headers={**auth, "Content-Type": "application/json"})
    assert big.status_code == 413


def test_the_engine_test_lock_is_taken_and_released_in_the_worker_thread(make_client, auth):
    """Held for as long as the tester runs, whatever happens to the request meanwhile: the lock is
    taken and released by the thread that runs the test, not by the request handler."""
    import threading

    seen = {}
    client_holder = {}

    def tester(name):
        seen["thread"] = threading.current_thread()
        # A second test from inside the first one's run must be refused: the lock is held here.
        seen["nested"] = (
            client_holder["client"].post("/v1/engines/mlx-whisper/test", headers=auth).status_code
        )
        return {"ok": True}

    client = make_client(engine_tester=tester)
    client_holder["client"] = client
    assert client.post("/v1/engines/faster-whisper/test", headers=auth).status_code == 200
    assert seen["nested"] == 409
    assert seen["thread"] is not threading.main_thread()
    # Released afterwards, also after a tester that raised.
    assert client.post("/v1/engines/faster-whisper/test", headers=auth).status_code == 200


def test_the_settings_api_masks_the_webhook_address_and_an_echo_changes_nothing(client, auth):
    stored = config.load()
    stored.hooks.webhook_url = "https://user:pw@hooks.example.com:8443/services/T0/B0/zz-hook-token?x=1"
    config.save(stored)
    body = client.get("/v1/settings", headers=auth).json()
    assert body["settings"]["hooks"]["webhook_url"] == "https://hooks.example.com:8443/..."
    assert "zz-hook-token" not in json.dumps(body) and "pw@" not in json.dumps(body)
    assert client.put("/v1/settings", json=body["settings"], headers=auth).status_code == 200
    assert config.load().hooks.webhook_url == stored.hooks.webhook_url
    body["settings"]["hooks"]["webhook_url"] = "https://evil.example.com/..."
    assert client.put("/v1/settings", json=body["settings"], headers=auth).status_code == 400


REFINE_EXEC_FIELDS = [
    ("command", ["evil"]),
    ("base_url", "https://evil.example/v1"),
    ("claude_path", "/tmp/x"),
    ("codex_path", "/tmp/x"),
]


@pytest.mark.parametrize("field, value", REFINE_EXEC_FIELDS)
def test_put_settings_refuses_refine_exec_fields(client, auth, field, value):
    stored = config.load()
    stored.refine.command = ["llm", "-m", "gpt"]
    stored.refine.base_url = "http://localhost:11434/v1"
    stored.refine.claude_path = "/opt/claude"
    stored.refine.codex_path = "/opt/codex"
    config.save(stored)
    body = client.get("/v1/settings", headers=auth).json()["settings"]
    # Echoing what was read back changes nothing.
    assert client.put("/v1/settings", json=body, headers=auth).status_code == 200
    assert config.load().refine == stored.refine
    body["refine"][field] = value
    r = client.put("/v1/settings", json=body, headers=auth)
    assert r.status_code == 400 and r.json()["error"] == "refine_read_only"
    assert config.load().refine == stored.refine


def test_put_settings_refuses_refine_exec_fields_even_when_unset_before(client, auth):
    body = client.get("/v1/settings", headers=auth).json()["settings"]
    body["refine"]["command"] = "evil --flag"
    r = client.put("/v1/settings", json=body, headers=auth)
    assert r.status_code == 400 and r.json()["error"] == "refine_read_only"
    assert config.load().refine.command is None


def test_put_settings_without_refine_keeps_the_stored_one(client, auth):
    stored = config.load()
    stored.refine.command = ["llm"]
    stored.refine.enabled = True
    config.save(stored)
    body = client.get("/v1/settings", headers=auth).json()["settings"]
    del body["refine"]
    assert client.put("/v1/settings", json=body, headers=auth).status_code == 200
    assert config.load().refine == stored.refine


def test_put_settings_accepts_refine_page_fields(client, auth):
    body = client.get("/v1/settings", headers=auth).json()["settings"]
    body["refine"].update(
        enabled=True,
        provider="openai-compatible",
        model="gpt-4.1-mini",
        preset="openai",
        second_engine="gigaam",
        timeout_s=600,
        effort="low",
    )
    body["glossary"] = [{"term": "Fast Sell", "variants": ["фастсел"]}]
    body["glossary_dismissed"] = ["noise"]
    body["transcription"]["keep_reactions"] = True
    r = client.put("/v1/settings", json=body, headers=auth)
    assert r.status_code == 200
    saved = config.load()
    assert saved.refine.enabled and saved.refine.provider == "openai-compatible"
    assert saved.refine.model == "gpt-4.1-mini" and saved.refine.preset == "openai"
    assert saved.refine.second_engine == "gigaam" and saved.refine.timeout_s == 600
    assert saved.refine.effort == "low" and saved.refine.command is None
    assert saved.glossary[0].term == "Fast Sell" and saved.glossary_dismissed == ["noise"]
    assert saved.transcription.keep_reactions is True
    assert r.json()["refine"]["preset"] == "openai"


def test_put_settings_rejects_a_bad_refine_model(client, auth):
    body = client.get("/v1/settings", headers=auth).json()["settings"]
    body["refine"]["model"] = "haiku; rm -rf /"
    assert client.put("/v1/settings", json=body, headers=auth).status_code == 400


def test_a_missing_local_engine_names_its_exact_install_command(client, auth, monkeypatch):
    from pleed import install_method

    monkeypatch.setattr(engines._whisper, "module_available", lambda name: False)
    monkeypatch.setattr(engines, "current_platform", lambda: "darwin-arm64")
    rows = _by_name(client.get("/v1/engines", headers=auth).json())
    assert rows["faster-whisper"]["install_command"] == install_method.install_hint("faster")
    assert rows["mlx-whisper"]["install_command"] == install_method.install_hint("mlx")
    assert rows["openai"]["install_command"] is None


def test_engines_list_their_model_catalog_and_default(client, auth):
    from pleed import wizard_base
    from pleed.engines import catalog

    assert wizard_base.MODELS is catalog.MODELS  # one catalog for the setup wizard and the page
    rows = _by_name(client.get("/v1/engines", headers=auth).json())
    for name in ("faster-whisper", "mlx-whisper"):
        models = rows[name]["models"]
        assert [m["value"] for m in models] == [m.value for m in catalog.MODELS[name]]
        assert all(set(m) == {"value", "label", "size_mb", "cached"} for m in models)
        assert all(isinstance(m["cached"], bool) for m in models)
    assert rows["faster-whisper"]["default_model"] == "large-v3-turbo"
    assert rows["mlx-whisper"]["default_model"] == "mlx-community/whisper-large-v3-turbo"
    assert rows["openai"]["models"] == [] and rows["openai"]["default_model"] == "gpt-4o-transcribe"


def test_a_duplicate_format_in_one_destination_gets_its_own_card_and_is_never_dropped():
    # Two Markdown files with the same folder and name but different templates (written by hand in
    # TOML): each lands in its own card, so unchecking and checking Markdown again cannot merge them.
    outputs = [
        {"type": "markdown", "dir": "~/t", "filename": "{title}", "template": "~/a.j2"},
        {"type": "json", "dir": "~/t", "filename": "{title}"},
        {"type": "markdown", "dir": "~/t", "filename": "{title}", "template": "~/b.j2"},
    ]
    result = _logic(
        f"""(() => {{
          const groups = L.groupOutputs({json.dumps(outputs)});
          let g0 = L.toggleType(groups[0], "markdown", false);
          g0 = L.toggleType(g0, "markdown", true);
          return {{types: groups.map(L.groupTypes), back: L.outputsFromGroups(groups),
                   toggled: L.outputsFromGroups([groups[0], groups[1]].map((g, i) => i === 0 ? g0 : g))}};
        }})()"""
    )
    assert result["types"] == [["markdown", "json"], ["markdown"]]
    assert result["back"] == outputs
    # The other card's Markdown (template b) is untouched; the toggled one starts fresh.
    assert sorted((o["type"], o.get("template", "")) for o in result["toggled"]) == [
        ("json", ""),
        ("markdown", ""),
        ("markdown", "~/b.j2"),
    ]


def test_model_choice_offers_default_catalog_and_other():
    row = {
        "default_model": "large-v3-turbo",
        "models": [
            {"value": "small", "label": "small", "size_mb": 486, "cached": True},
            {"value": "large-v3-turbo", "label": "large-v3-turbo", "size_mb": 1622, "cached": False},
        ],
    }
    result = _logic(
        f"""(() => {{
          const row = {json.dumps(row)};
          const pick = (m) => {{
            const c = L.modelChoice(row, m);
            return [c.selected, c.other, c.info && c.info.value];
          }};
          return {{label: L.modelChoice(row, "").defaultLabel, none: pick(""), small: pick("small"),
                   custom: pick("~/models/mine"),
                   cloud: L.modelChoice({{default_model: "gpt-4o-transcribe", models: []}}, "")}};
        }})()"""
    )
    assert result["label"] == "large-v3-turbo"
    assert result["none"] == ["", False, "large-v3-turbo"]  # the default and what it downloads
    assert result["small"] == ["small", False, "small"]
    assert result["custom"] == ["__other__", True, None]
    assert result["cloud"]["models"] == [] and result["cloud"]["defaultLabel"] == "gpt-4o-transcribe"


def test_sizes_read_like_the_setup_wizard():
    sizes = _logic('[486, 1622, 3084].map((mb) => L.formatSize(mb, "en")).concat(L.formatSize(1622, "ru"))')
    assert sizes == ["486 MB", "1.6 GB", "3.1 GB", "1,6 ГБ"]


def test_language_choice_names_common_languages_in_the_page_language():
    result = _logic(
        """(() => ({
          codes: L.SPOKEN_LANGUAGES,
          en: L.languageName("de", "en"), ru: L.languageName("de", "ru"), odd: L.languageName("xx-yy", "en"),
          auto: L.languageChoice("auto"), known: L.languageChoice("uk"), other: L.languageChoice("eo"),
        }))()"""
    )
    assert result["codes"] == ["en", "ru", "uk", "de", "es", "fr", "pt", "it", "tr", "zh", "ja", "ko"]
    assert (result["en"], result["ru"]) == ("German", "Немецкий")
    assert result["odd"] == "xx-yy"
    assert result["auto"] == {"selected": "auto", "other": False}
    assert result["known"] == {"selected": "uk", "other": False}
    assert result["other"] == {"selected": "__other__", "other": True}


def test_engine_options_dirty_only_for_that_engine():
    result = _logic(
        """(() => {
          const base = {transcription: {options: {"faster-whisper": {model: "small"}}}};
          const same = structuredClone(base);
          const other = structuredClone(base); other.transcription.options.openai = {model: "x"};
          const changed = structuredClone(base);
          changed.transcription.options["faster-whisper"].model = "medium";
          const f = (d) => L.engineOptionsDirty(base, d, "faster-whisper");
          return [f(same), f(other), f(changed), L.engineOptionsDirty(base, other, "openai")];
        })()"""
    )
    assert result == [False, False, True, True]


def test_translation_tables_have_no_duplicate_keys():
    # A JS object literal silently keeps the last of two equal keys: one string would never show.
    source = (WEB / "i18n.js").read_text(encoding="utf-8")
    for lang in ("en", "ru"):
        table = source.split(f"\n  {lang}: {{\n", 1)[1].split("\n  },\n", 1)[0]
        keys = re.findall(r'^    "([^"]+)":', table, flags=re.MULTILINE)
        assert keys, lang
        duplicates = sorted({k for k in keys if keys.count(k) > 1})
        assert duplicates == [], (lang, duplicates)


def _theme_tokens(css: str, selector: str) -> dict[str, str]:
    block = css.split(selector, 1)[1].split("}", 1)[0]
    return dict(re.findall(r"--(ct-[a-z0-9-]+):\s*([^;]+);", block))


def _rgb(value: str, under: tuple[float, float, float] | None = None) -> tuple[float, float, float]:
    value = value.strip()
    if value.startswith("#"):
        return tuple(int(value[i : i + 2], 16) / 255 for i in (1, 3, 5))  # type: ignore[return-value]
    r, g, b, a = (float(x) for x in re.findall(r"[\d.]+", value))
    base = under or (1.0, 1.0, 1.0)
    return tuple(a * c / 255 + (1 - a) * u for c, u in zip((r, g, b), base, strict=True))  # type: ignore[return-value]


def _contrast(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    def lum(rgb):
        lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]

    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_token_contrast_meets_wcag_in_both_themes(theme):
    css = (WEB / "tokens.css").read_text(encoding="utf-8")
    tok = _theme_tokens(css, ":root {" if theme == "light" else ':root[data-theme="dark"] {')
    if theme == "dark":
        tok = {**_theme_tokens(css, ":root {"), **tok}
    surface, bg = _rgb(tok["ct-surface"]), _rgb(tok["ct-bg"])

    def c(fg: str, back: str) -> float:
        under = _rgb(tok["ct-surface"])
        return _contrast(_rgb(tok[fg], under), _rgb(tok[back], under))

    text_pairs = [
        ("ct-fg", "ct-bg"), ("ct-fg", "ct-surface"), ("ct-fg-muted", "ct-bg"), ("ct-fg-muted", "ct-surface"),
        ("ct-fg-muted", "ct-surface-2"), ("ct-accent-fg", "ct-accent"), ("ct-accent", "ct-surface"),
        ("ct-accent", "ct-accent-soft"), ("ct-good", "ct-good-soft"), ("ct-warn", "ct-warn-soft"),
        ("ct-bad", "ct-bad-soft"), ("ct-good", "ct-surface"), ("ct-warn", "ct-surface"),
        ("ct-bad", "ct-surface"),
    ]  # fmt: skip
    low = {f"{a}/{b}": round(c(a, b), 2) for a, b in text_pairs if c(a, b) < 4.6}
    assert low == {}, low  # 4.5 plus a margin, so a rounding step cannot fall below it
    border = _rgb(tok["ct-control-border"])
    # Control boundaries (inputs, switches, checkboxes) need 3:1 against what is around them.
    assert _contrast(border, surface) >= 3 and _contrast(border, bg) >= 3, theme


def test_focus_stays_visible_in_forced_colors_mode():
    css = (WEB / "style.css").read_text(encoding="utf-8")
    assert re.search(r":focus-visible \{ outline: 2px solid transparent;", css)
    assert "@media (forced-colors: active)" in css
    assert "outline: none; box-shadow" not in css
    controls = re.findall(r"(input\[type=\"text\"\][^{]*\{[^}]*\})", css)[0]
    assert "var(--ct-control-border)" in controls


def test_moves_are_announced_through_one_live_region_that_outlives_re_renders():
    page = (WEB / "index.html").read_text(encoding="utf-8")
    assert re.search(r'<div id="announcer" class="visually-hidden" aria-live="polite"', page)
    forms = (WEB / "forms.js").read_text(encoding="utf-8")
    chain_editor = forms.split("function chainEditor", 1)[1].split("\nexport function", 1)[0]
    assert "aria-live" not in chain_editor and "hooks.announce(" in chain_editor
    assert "hooks.announce = " in (WEB / "app.js").read_text(encoding="utf-8")


def test_calendar_edit_section_keeps_its_open_state_across_re_renders():
    panels = (WEB / "panels.js").read_text(encoding="utf-8")
    edit = panels.split("function editDetails", 1)[1].split("\n}\n", 1)[0]
    assert "open: Boolean(state.calendarOpen[id])" in edit
    assert 'addEventListener("toggle"' in edit


# ---- access: no token, expired token, shared token -------------------------------------------------


def test_access_state_of_the_page():
    states = _logic(
        """{
          none: L.accessState({token: null, status: null, statusDown: false, expired: false}),
          expired: L.accessState({token: null, status: {version: "1"}, statusDown: false, expired: true}),
          down: L.accessState({token: "t", status: null, statusDown: true, expired: false}),
          loading: L.accessState({token: "t", status: null, statusDown: false, expired: false}),
          ok: L.accessState({token: "t", status: {version: "1"}, statusDown: false, expired: false}),
        }"""
    )
    assert states == {
        "none": "no_token",
        "expired": "expired",
        "down": "down",
        "loading": "loading",
        "ok": "ok",
    }


def test_token_and_section_from_the_address_fragment():
    found = _logic(
        """[
          L.tokenFromFragment("#token=abc&section=calendar"),
          L.tokenFromFragment("#token=a%2Bb"),
          L.tokenFromFragment("#calendar"),
          L.tokenFromFragment(""),
        ]"""
    )
    assert found == [
        {"token": "abc", "section": "calendar"},
        {"token": "a+b", "section": None},
        {"token": None, "section": None},
        {"token": None, "section": None},
    ]


def test_a_rejected_token_is_forgotten_only_if_no_other_tab_replaced_it():
    result = _logic(
        """(() => {
          const store = (value) => {
            const data = new Map(value ? [["pleed.token", value]] : []);
            return {getItem: (k) => data.get(k) ?? null, removeItem: (k) => data.delete(k), data};
          };
          const same = store("old");
          L.forgetToken(same, "old");
          const replaced = store("fresh");
          L.forgetToken(replaced, "old");
          const deny = () => { throw new Error("denied"); };
          const blocked = {getItem: deny, removeItem: deny};
          L.forgetToken(blocked, "old");
          return {same: same.data.size, replaced: replaced.data.get("pleed.token")};
        })()"""
    )
    assert result == {"same": 0, "replaced": "fresh"}


def test_the_token_is_kept_for_the_browser_not_the_tab():
    source = (WEB / "api.js").read_text(encoding="utf-8")
    assert "sessionStorage" not in source
    assert "localStorage.setItem(TOKEN_KEY" in source
    assert "tokenAfterRefusal(" in source  # a refused token is forgotten (see the node tests)
    assert "hooks.accessLost" in source  # a 401 tells the page, which shows the access banner


def test_navigation_works_before_the_page_has_access():
    source = (WEB / "app.js").read_text(encoding="utf-8")
    start = source.split("async function start()", 1)[1].split("\n}\n", 1)[0]
    assert start.index("installListeners()") < start.index("return")
    listeners = source.split("function installListeners()", 1)[1].split("\n}\n", 1)[0]
    for event in ('"hashchange"', '"change"', '"keydown"', '"visibilitychange"', '"storage"'):
        assert event in listeners, event
    assert 'window.addEventListener("hashchange"' not in start  # registered once, in installListeners


def test_access_banner_offers_the_extension_and_the_terminal_command():
    source = (WEB / "app.js").read_text(encoding="utf-8")
    banner = source.split("function showAccessBanner", 1)[1].split("\n}\n", 1)[0]
    assert 'command("pleed settings"' in banner
    assert 't("access.from_extension")' in banner and 't("access.from_terminal")' in banner
    strings = _node(
        f"import {{STRINGS}} from {_module_url('i18n.js')}; console.log(JSON.stringify(STRINGS));"
    )
    for lang, settings_button in (("en", "Settings"), ("ru", "Настройки")):
        table = strings[lang]
        for key in ("status.no_access", "status.expired", "access.none_title", "access.expired_title",
                    "access.from_extension", "access.from_terminal", "access.locked"):  # fmt: skip
            assert table.get(key), (lang, key)
        assert settings_button in table["access.from_extension"]  # the popup button's own label
    assert "msg.no_token" not in strings["en"] and "msg.token_expired" not in strings["en"]


def test_a_refused_token_gives_way_to_one_another_tab_stored():
    result = _logic(
        """(() => {
          const store = (value) => {
            const data = new Map(value ? [["pleed.token", value]] : []);
            return {getItem: (k) => data.get(k) ?? null, removeItem: (k) => data.delete(k), data};
          };
          const fresh = store("fresh");
          const none = store("old");
          const deny = () => { throw new Error("denied"); };
          return {
            fresh: L.tokenAfterRefusal(fresh, "old"),
            freshKept: fresh.data.get("pleed.token"),
            none: L.tokenAfterRefusal(none, "old"),
            noneLeft: none.data.size,
            blocked: L.tokenAfterRefusal({getItem: deny, removeItem: deny}, "old"),
          };
        })()"""
    )
    assert result == {"fresh": "fresh", "freshKept": "fresh", "none": None, "noneLeft": 0, "blocked": None}
    source = (WEB / "app.js").read_text(encoding="utf-8")
    lost = source.split("hooks.accessLost = ", 1)[1].split("\n};\n", 1)[0]
    assert "adoptToken(" in lost  # another tab's token is used at once: no "expired" flash
    assert "tokenAfterRefusal(browserStorage(), used)" in (WEB / "api.js").read_text(encoding="utf-8")


def test_no_request_is_sent_without_a_token():
    result = _node(
        f"""import {{ api }} from {_module_url("api.js")};
        import {{ state }} from {_module_url("state.js")};
        let calls = 0;
        const answer = {{ status: 200, ok: true, json: async () => ({{}}) }};
        globalThis.fetch = async () => {{ calls += 1; return answer; }};
        state.token = null;
        let status = null;
        try {{ await api("/v1/status"); }} catch (error) {{ status = error.status; }}
        console.log(JSON.stringify({{ calls, status }}));"""
    )
    assert result == {"calls": 0, "status": 401}


def test_switching_sections_without_access_scrolls_to_the_top():
    source = (WEB / "app.js").read_text(encoding="utf-8")
    go = source.split("function go(", 1)[1].split("\n}\n", 1)[0]
    locked = go.split("if (!state.draft) {", 1)[1].split("return;", 1)[0]
    assert "window.scrollTo" in locked


def test_settings_revision_from_etag_and_calendars_still_known():
    result = _logic(
        """({
          plain: L.revisionFromEtag('"abc123"'),
          weak: L.revisionFromEtag('W/"abc123"'),
          none: L.revisionFromEtag(null),
          empty: L.revisionFromEtag(""),
          kept: L.keepKnownCalendars([{id: "work"}, {id: "gone"}], ["work", "home"]),
        })"""
    )
    assert result == {
        "plain": "abc123",
        "weak": "abc123",
        "none": None,
        "empty": None,
        "kept": [{"id": "work"}],
    }


def test_page_types_do_not_come_from_the_windows_registry():
    """Windows fills `mimetypes` from the registry, where `.js` is sometimes `text/plain`: Chrome then
    refuses the page's module scripts and the settings page stays blank."""
    import mimetypes

    from pleed.server.app import pin_page_types

    mimetypes.add_type("text/plain", ".js")  # what such a registry says
    mimetypes.add_type("text/plain", ".css")
    try:
        pin_page_types()
        assert mimetypes.guess_type("app.js")[0] == "text/javascript"
        assert mimetypes.guess_type("style.css")[0] == "text/css"
        assert mimetypes.guess_type("favicon.svg")[0] == "image/svg+xml"
    finally:
        pin_page_types()


# ---- refine: info, test, suggestions, edits, refine again -----------------------------------


@pytest.fixture
def no_ai_programs(monkeypatch):
    """No test finds (or runs) the machine's own Claude Code or Codex."""
    from pleed.refine import providers

    monkeypatch.setattr(providers, "find_cli", lambda name, configured=None: None)


def _program(tmp_path: Path, name: str) -> Path:
    path = tmp_path / "bin" / name
    path.parent.mkdir(exist_ok=True)
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def _saved(**refine) -> config.Settings:
    settings = config.load()
    settings.refine = config.Refine.model_validate({**settings.refine.model_dump(), **refine})
    config.save(settings)
    return settings


def test_refine_info_reports_key_presence_not_key(client, auth, no_ai_programs):
    secrets.set("refine-api:api.openai.com", "sk-very-secret")
    r = client.get("/v1/refine?preset=openai", headers=auth)
    assert r.status_code == 200
    body = r.json()
    assert body["key_set"] is True and body["key_host"] == "api.openai.com"
    assert "sk-very-secret" not in r.text
    # key_set is about the endpoint being shown: another preset's host has no key
    other = client.get("/v1/refine?preset=openrouter", headers=auth).json()
    assert other["key_set"] is False and other["key_host"] == "openrouter.ai"
    # nothing chosen at all (Claude Code saved): no host
    none = client.get("/v1/refine", headers=auth).json()
    assert none["key_set"] is False and none["key_host"] is None
    # the saved endpoint is the default one
    _saved(provider="openai-compatible", model="m", preset="openai")
    saved = client.get("/v1/refine", headers=auth).json()
    assert saved["key_set"] is True and saved["key_host"] == "api.openai.com"
    secrets.delete("refine-api:api.openai.com")
    assert client.get("/v1/refine", headers=auth).json()["key_set"] is False


class FakeHttp:
    """Stands in for httpx for the model list and the chat call: remembers each request's address and
    Authorization header, answers like a server."""

    def __init__(self):
        self.requests: list[tuple[str, str | None]] = []

    def get(self, url, headers=None, timeout=None, **kw):
        self.requests.append((url, (headers or {}).get("Authorization")))
        return _FakeResponse({"data": [{"id": "m"}]})

    def client(self, **kw):
        outer = self

        class Client:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def post(self, url, json=None, headers=None):
                outer.requests.append((url, (headers or {}).get("Authorization")))
                return _FakeResponse({"choices": [{"message": {"content": SAMPLE_REPLY}}]})

        return Client()


SAMPLE_REPLY = json.dumps(
    [{"i": 0, "t": "Давайте посмотрим на Fast Sell в пятницу."}, {"i": 1, "t": "Да."}, {"i": 2, "t": "Угу."}],
    ensure_ascii=False,
)


class _FakeResponse:
    status_code = 200

    def __init__(self, body):
        self._body = body

    def raise_for_status(self):
        return None

    def json(self):
        return self._body


@pytest.fixture
def fake_http(monkeypatch):
    import httpx

    fake = FakeHttp()
    monkeypatch.setattr(httpx, "get", fake.get)
    monkeypatch.setattr(httpx, "Client", fake.client)
    return fake


SECRET = "sk-bound-to-openai"


def test_a_key_stored_for_one_host_is_never_sent_to_another_preset(client, auth, no_ai_programs, fake_http):
    secrets.set("refine-api:api.openai.com", SECRET)
    for preset in ("openrouter", "ollama", "lmstudio"):
        r = client.get(f"/v1/refine?preset={preset}", headers=auth)
        assert r.status_code == 200 and SECRET not in r.text
        r = client.post(
            "/v1/refine/test",
            json={"provider": "openai-compatible", "preset": preset, "model": "m"},
            headers=auth,
        )
        assert r.status_code == 200 and SECRET not in r.text
    assert len(fake_http.requests) == 6
    assert all(auth_header is None for _, auth_header in fake_http.requests), fake_http.requests


def test_a_key_stored_for_openai_goes_to_openai_only(client, auth, no_ai_programs, fake_http):
    secrets.set("refine-api:api.openai.com", SECRET)
    assert client.get("/v1/refine?preset=openai", headers=auth).status_code == 200
    r = client.post(
        "/v1/refine/test",
        json={"provider": "openai-compatible", "preset": "openai", "model": "m"},
        headers=auth,
    )
    assert r.status_code == 200 and r.json()["ok"] is True and SECRET not in r.text
    assert [h for _, h in fake_http.requests] == [f"Bearer {SECRET}"] * 2
    assert all(url.startswith("https://api.openai.com/") for url, _ in fake_http.requests)


def test_the_key_is_in_no_log(client, auth, no_ai_programs, fake_http, caplog):
    import logging

    secrets.set("refine-api:api.openai.com", SECRET)
    with caplog.at_level(logging.DEBUG):
        client.get("/v1/refine?preset=openai", headers=auth)
        client.post(
            "/v1/refine/test",
            json={"provider": "openai-compatible", "preset": "openai", "model": "m"},
            headers=auth,
        )
    assert SECRET not in caplog.text


def test_refine_info_shape_without_programs(client, auth, no_ai_programs):
    body = client.get("/v1/refine", headers=auth).json()
    assert body["claude_path"] is None and body["codex_path"] is None
    assert body["default_provider"] == "claude-code"
    assert body["command"] is None and body["base_url"] is None
    assert body["destination"] is None  # Claude Code is not there: refine cannot run
    assert body["audio_destination"] is None
    assert [p["id"] for p in body["presets"]] == list(config.REFINE_PRESETS)
    ollama = next(p for p in body["presets"] if p["id"] == "ollama")
    assert ollama == {"id": "ollama", "label": "Ollama", "url": "http://localhost:11434/v1", "local": True}
    assert next(p for p in body["presets"] if p["id"] == "openai")["local"] is False
    claude = body["models"]["claude-code"]
    assert [m["id"] for m in claude["items"]] == ["haiku", "sonnet", "opus"]
    assert claude["error"] == "program or address not found"  # a list is there, the program is not
    assert [m["id"] for m in body["models"]["codex"]["items"]] == ["luna", "terra", "sol"]


def test_refine_info_words_the_models_error_in_the_page_language(client, auth, no_ai_programs):
    body = client.get("/v1/refine?lang=ru", headers=auth).json()
    assert body["models"]["claude-code"]["error"] == "программа или адрес не найдены"
    assert client.get("/v1/refine?lang=xx", headers=auth).status_code == 400


def test_refine_info_finds_the_programs_and_names_who_gets_the_text(client, auth, monkeypatch, tmp_path):
    from pleed.refine import providers

    claude, codex = _program(tmp_path, "claude"), _program(tmp_path, "codex")
    monkeypatch.setattr(
        providers, "find_cli", lambda name, configured=None: {"claude": claude, "codex": codex}[name]
    )
    monkeypatch.setattr(providers, "_codex_slugs", lambda path: None)  # never run the fake program
    body = client.get("/v1/refine", headers=auth).json()
    assert body["claude_path"] == str(claude) and body["codex_path"] == str(codex)
    assert body["models"]["claude-code"]["error"] is None
    assert body["destination"] == {"label": "Anthropic", "local": False, "kind": "service"}
    _saved(provider="codex")
    assert client.get("/v1/refine", headers=auth).json()["destination"]["label"] == "OpenAI"


def test_refine_info_destination_of_a_server_and_a_command(client, auth, no_ai_programs, monkeypatch):
    from pleed.refine import providers

    monkeypatch.setattr(providers, "server_models", lambda base_url: [])
    _saved(provider="openai-compatible", model="m", base_url="https://user:pw@api.example.com/v1")
    body = client.get("/v1/refine", headers=auth).json()
    assert body["destination"] == {"label": "api.example.com", "local": False, "kind": "api"}
    assert body["base_url"] == "https://***@api.example.com/v1"  # the credentials are never shown
    assert "pw" not in json.dumps(body)
    _saved(provider="openai-compatible", model="m", base_url="http://localhost:11434/v1")
    assert client.get("/v1/refine", headers=auth).json()["destination"]["local"] is True
    _saved(provider="command", command=["/usr/local/bin/llm", "-m", "x"])
    body = client.get("/v1/refine", headers=auth).json()
    assert body["destination"] == {"label": "llm", "local": False, "kind": "command"}
    assert body["command"] == ["/usr/local/bin/llm", "••••", "••••"]  # an argument may be a token


def test_refine_info_server_models_come_with_a_reason(client, auth, no_ai_programs, monkeypatch):
    from pleed.refine import providers
    from pleed.refine.providers import ProviderError

    def refused(base_url):
        raise ProviderError("auth", "HTTP 401")

    monkeypatch.setattr(providers, "server_models", refused)
    _saved(provider="openai-compatible", model="m", preset="openai")
    models = client.get("/v1/refine", headers=auth).json()["models"]["openai-compatible"]
    assert models == {"items": [], "error": "key rejected"}
    monkeypatch.setattr(
        providers, "server_models", lambda base_url: [{"id": "m", "label": "m", "detail": ""}]
    )
    models = client.get("/v1/refine", headers=auth).json()["models"]["openai-compatible"]
    assert models["items"] == [{"id": "m", "label": "m", "detail": ""}] and models["error"] is None


def test_refine_info_preset_asks_that_servers_models(client, auth, no_ai_programs, monkeypatch):
    from pleed.refine import providers

    asked = []
    monkeypatch.setattr(providers, "server_models", lambda url: asked.append(url) or [])
    body = client.get("/v1/refine", headers=auth).json()  # nothing chosen: nobody is asked
    assert "openai-compatible" not in body["models"] and asked == []
    body = client.get("/v1/refine?preset=openrouter", headers=auth).json()
    assert asked == ["https://openrouter.ai/api/v1"] and "openai-compatible" in body["models"]
    assert client.get("/v1/refine?preset=evil", headers=auth).status_code == 400


def test_refine_info_names_a_cloud_second_engine_audio_destination(client, auth, no_ai_programs):
    assert client.get("/v1/refine", headers=auth).json()["audio_destination"] is None
    _saved(second_engine="gigaam")
    assert client.get("/v1/refine", headers=auth).json()["audio_destination"] is None  # local
    cloud = next(n for n, c in engines.registry.items() if c.info.kind == "cloud")
    _saved(second_engine=cloud)
    expected = engines.registry[cloud].info.provider or cloud
    assert client.get("/v1/refine", headers=auth).json()["audio_destination"] == {"label": expected}


SAMPLE_ANSWER = [
    {"i": 0, "t": "Давайте посмотрим на Fast Sell в пятницу."},
    {"i": 1, "t": "Да, я уже запустил проверку."},
    {"i": 2, "t": "Угу."},
]


class SampleProvider:
    """Answers the sample the way a model would: the garbled term restored, the sign-off a reaction."""

    label, local = "Fake", True

    def __init__(self, answer=None, error=None):
        self.prompts: list[str] = []
        self.answer, self.error = answer, error
        self.model = "fake-1"

    def complete(self, prompt, timeout_s):
        self.prompts.append(prompt)
        if self.error:
            raise self.error
        if self.answer is not None:
            return self.answer
        return json.dumps(SAMPLE_ANSWER, ensure_ascii=False)


def test_refine_test_runs_the_sample_and_shows_before_and_after(make_client, auth, no_ai_programs):
    provider = SampleProvider()
    made: list = []
    client = make_client(refine_provider=lambda refine: made.append(refine) or provider)
    r = client.post("/v1/refine/test", json={"provider": "claude-code", "model": "sonnet"}, headers=auth)
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["seconds"] >= 0
    assert len(body["lines"]) == 3
    assert all(set(line) == {"before", "after"} for line in body["lines"])
    assert any(line["before"] != line["after"] for line in body["lines"])
    assert any("Fast Sell" in line["after"] for line in body["lines"])
    assert made[0].model == "sonnet" and len(provider.prompts) == 1
    assert "Fast Sell" in provider.prompts[0]  # the sample's own glossary, not the user's


def test_refine_test_cannot_set_command(make_client, auth, no_ai_programs):
    made: list = []
    client = make_client(refine_provider=lambda refine: made.append(refine) or SampleProvider())
    for field, value in (
        ("command", ["evil"]),
        ("base_url", "https://evil.example/v1"),
        ("claude_path", "/tmp/x"),
        ("codex_path", "/tmp/x"),
    ):
        r = client.post("/v1/refine/test", json={"provider": "command", field: value}, headers=auth)
        assert r.status_code == 400 and r.json()["error"] == "refine_read_only", field
        assert "evil" not in r.text and "/tmp/x" not in r.text
    assert made == []  # nothing was built, let alone run
    r = client.post("/v1/refine/test", json={"provider": "claude-code", "nonsense": 1}, headers=auth)
    assert r.status_code == 400


def test_refine_test_uses_the_saved_command_and_address_only(make_client, auth, no_ai_programs):
    _saved(command=["/saved/llm", "-m", "x"], base_url="http://localhost:1/v1")
    made: list = []
    client = make_client(refine_provider=lambda refine: made.append(refine) or SampleProvider())
    client.post("/v1/refine/test", json={"provider": "command"}, headers=auth)
    assert made[0].command == ["/saved/llm", "-m", "x"] and made[0].base_url == "http://localhost:1/v1"


def test_refine_test_page_fields_are_validated(make_client, auth, no_ai_programs):
    client = make_client(refine_provider=lambda refine: SampleProvider())
    for body in ({"provider": "carrier-pigeon"}, {"effort": "extreme"}, {"model": "--evil"}, []):
        assert client.post("/v1/refine/test", json=body, headers=auth).status_code == 400, body


def test_refine_test_resets_a_model_that_does_not_fit_the_provider(make_client, auth, no_ai_programs):
    made: list = []
    client = make_client(refine_provider=lambda refine: made.append(refine) or SampleProvider())
    _saved(provider="claude-code")
    client.post(
        "/v1/refine/test", json={"provider": "codex", "model": "haiku", "effort": "medium"}, headers=auth
    )
    assert (made[-1].provider, made[-1].model, made[-1].effort) == ("codex", None, None)
    client.post(
        "/v1/refine/test", json={"provider": "codex", "model": "terra", "effort": "low"}, headers=auth
    )
    assert (made[-1].model, made[-1].effort) == ("terra", "low")
    client.post("/v1/refine/test", json={"provider": "codex", "model": "gpt-6.2-sol"}, headers=auth)
    assert made[-1].model == "gpt-6.2-sol"


@pytest.mark.parametrize(
    "error, code, fragment",
    [
        (("not_logged_in", "claude exited"), "not_logged_in", "Fake is not logged in"),
        (("auth", "HTTP 401"), "auth", "key rejected"),
        (("quota", "usage limit"), "quota", "usage limit reached"),
    ],
)
def test_refine_test_failures_in_plain_words(make_client, auth, no_ai_programs, error, code, fragment):
    from pleed.refine.providers import ProviderError

    client = make_client(refine_provider=lambda refine: SampleProvider(error=ProviderError(*error)))
    body = client.post("/v1/refine/test", json={}, headers=auth).json()
    assert body["ok"] is False and body["error_code"] == code
    assert body["error"] == fragment and body["fix"]
    assert "lines" not in body or body["lines"] == []


def test_refine_test_failure_words_follow_the_page_language(make_client, auth, no_ai_programs):
    from pleed.refine.providers import ProviderError

    client = make_client(
        refine_provider=lambda refine: SampleProvider(error=ProviderError("not_logged_in", "x"))
    )
    body = client.post("/v1/refine/test?lang=ru", json={}, headers=auth).json()
    assert body["error"] == "Fake не залогинен"
    assert "claude" in body["fix"].lower() or "терминал" in body["fix"]


def test_refine_test_provider_that_cannot_be_made_is_a_failure_not_a_500(make_client, auth, no_ai_programs):
    from pleed.refine.providers import ProviderError

    def missing(refine):
        raise ProviderError("not_found", "Claude Code was not found")

    body = make_client(refine_provider=missing).post("/v1/refine/test", json={}, headers=auth).json()
    assert body["ok"] is False and body["error_code"] == "not_found" and body["fix"]


def test_refine_test_an_unreadable_answer_is_a_failure(make_client, auth, no_ai_programs):
    body = (
        make_client(refine_provider=lambda refine: SampleProvider(answer="sorry, I cannot"))
        .post("/v1/refine/test", json={}, headers=auth)
        .json()
    )
    assert body["ok"] is False and body["error_code"] == "bad_output"
    body = (
        make_client(refine_provider=lambda refine: SampleProvider(answer="[]"))
        .post("/v1/refine/test", json={}, headers=auth)
        .json()
    )
    assert body["ok"] is False and body["error_code"] == "bad_output"  # nothing came back to compare


def test_refine_test_one_at_a_time(make_client, auth, no_ai_programs):
    import threading

    entered, release = threading.Event(), threading.Event()

    class Slow(SampleProvider):
        def complete(self, prompt, timeout_s):
            entered.set()
            release.wait(10)
            return super().complete(prompt, timeout_s)

    client = make_client(refine_provider=lambda refine: Slow())
    first: list = []
    thread = threading.Thread(
        target=lambda: first.append(client.post("/v1/refine/test", json={}, headers=auth))
    )
    thread.start()
    try:
        assert entered.wait(10)
        r = client.post("/v1/refine/test", json={}, headers=auth)
        assert r.status_code == 409 and r.json()["error"] == "busy"
    finally:
        release.set()
        thread.join(10)
    assert first[0].json()["ok"] is True


def test_glossary_suggestions_lists_the_pending_and_the_dismissed_terms(client, auth):
    """Dismissed terms come back with their counts, so «Вернуть» on one dismissed in an earlier save
    puts it straight back among the suggestions."""
    from pleed.refine import suggestions

    url = "/v1/glossary/suggestions"
    assert client.get(url, headers=auth).json() == {"pending": [], "dismissed": []}
    suggestions.record("s1", {"Дозорный", "Grafana"})
    suggestions.record("s2", {"Дозорный"})
    assert client.get(url, headers=auth).json() == {
        "pending": [{"term": "Дозорный", "calls": 2}], "dismissed": [],
    }  # fmt: skip
    settings = config.load()
    settings.glossary_dismissed = ["дозорный", "Grafana", "Never-seen"]  # Grafana: one call only
    config.save(settings)
    assert client.get(url, headers=auth).json() == {
        "pending": [], "dismissed": [{"term": "Дозорный", "calls": 2}],
    }  # fmt: skip


def _write_transcript(store: SessionStore, sid: str, segments: list[dict], **extra) -> Path:
    from pleed.model import RefineInfo, Segment, Speaker, Transcript
    from pleed.pipeline.run import write_transcript

    session_dir = store.session_dir(sid)
    transcript = Transcript(
        session_id=sid,
        platform="meet",
        title="Weekly",
        meeting_code="abc",
        started_at=NOW_MS,
        language="ru",
        engine="gigaam",
        second_engine="mlx-whisper",
        speakers=[Speaker(id="s1", name="Anna"), Speaker(id="s2", name="Max")],
        segments=[Segment.model_validate(s) for s in segments],
        refine=RefineInfo(
            status="refined", provider="Claude Code", model="haiku", edits=3, reason=extra.get("reason")
        ),
    )
    return write_transcript(session_dir, transcript)


def _seg(speaker, start, text, main, second, refined):
    return {
        "speaker_id": speaker,
        "start_ms": start,
        "end_ms": start + 1000,
        "text": text,
        "hypotheses": {"gigaam": main, "mlx-whisper": second},
        "refined": refined,
    }


def test_edits_kinds_and_terms(client, auth, store, tmp_path):
    _done_session(store, tmp_path)  # the session is done and has outputs
    settings = config.load()
    settings.glossary = [
        config.GlossaryEntry(term="Fast Sell", variants=["фастсел"]),
        config.GlossaryEntry(term="Grafana"),
    ]
    config.save(settings)
    _write_transcript(
        store,
        SID,
        [
            _seg(
                "s1",
                1000,
                "Посмотрим на Fast Sell в пятницу.",
                "посмотрим на фастсел в пятницу",
                "Посмотрим на фаст сел",
                True,
            ),
            _seg("s2", 5000, "Да.", "", "Да", True),
            _seg("s1", 9000, "", "Спасибо.", "Спасибо.", True),
            _seg("s2", 12000, "Всё понятно.", "всё понятно", "Всё понятно", False),
            _seg("s1", 15000, "Grafana опять упала.", "Grafana опять упала", "графана опять упала", True),
        ],
    )
    body = client.get(f"/v1/sessions/{SID}/edits", headers=auth).json()
    assert body["status"] == "refined" and body["provider"] == "Claude Code" and body["model"] == "haiku"
    assert body["reason"] is None
    assert [(i["kind"], i["speaker"], i["start_ms"]) for i in body["items"]] == [
        ("changed", "Anna", 1000),
        ("added", "Max", 5000),
        ("removed", "Anna", 9000),
        ("changed", "Anna", 15000),
    ]
    first, added, removed, last = body["items"]
    assert first["before"] == "посмотрим на фастсел в пятницу" and first["after"].startswith(
        "Посмотрим на Fast Sell"
    )
    assert first["terms"] == ["Fast Sell"]  # in the final text, not in what was recognised
    assert added["before"] == "" and added["after"] == "Да." and added["terms"] == []
    assert removed["before"] == "Спасибо." and removed["after"] == "" and removed["terms"] == []
    assert last["terms"] == []  # Grafana was heard as such: not a restored term


def test_edits_carry_the_reason_and_pass_it_through(client, auth, store, tmp_path):
    _done_session(store, tmp_path)
    _write_transcript(store, SID, [_seg("s1", 0, "Да.", "да", "Да", True)], reason="time limit")
    body = client.get(f"/v1/sessions/{SID}/edits", headers=auth).json()
    assert body["reason"] == "time limit"


def test_edits_of_a_reverted_session_are_empty(client, auth, store, tmp_path):
    _done_session(store, tmp_path)
    _write_transcript(store, SID, [_seg("s1", 0, "да", "да", "Да", False)])
    body = client.get(f"/v1/sessions/{SID}/edits", headers=auth).json()
    assert body["items"] == [] and body["status"] == "refined"


def test_edits_of_a_session_without_refine_or_transcript(client, auth, store, tmp_path):
    from pleed.model import Transcript
    from pleed.pipeline.run import write_transcript

    _done_session(store, tmp_path)
    assert client.get(f"/v1/sessions/{SID}/edits", headers=auth).status_code == 404
    write_transcript(
        store.session_dir(SID),
        Transcript(session_id=SID, platform="meet", title="t", meeting_code="c", started_at=NOW_MS),
    )
    body = client.get(f"/v1/sessions/{SID}/edits", headers=auth).json()
    assert body == {"status": None, "provider": None, "model": None, "reason": None, "items": []}


def test_edits_of_an_unknown_session(client, auth):
    assert client.get(f"/v1/sessions/{OTHER_SID}/edits", headers=auth).status_code == 409
    assert client.get("/v1/sessions/..%2F..%2Fx/edits", headers=auth).status_code in (400, 404, 409)


class RefineQueue:
    def __init__(self, error=None):
        self.calls: list = []
        self.error = error

    def refine_again(self, sid, mode):
        self.calls.append((sid, mode))
        if self.error:
            raise self.error


def test_refine_endpoint_passes_the_mode_to_the_queue(make_client, auth, store):
    queue = RefineQueue()
    client = make_client(queue=queue)
    for mode in ("refine", "revert"):
        r = client.post(f"/v1/sessions/{SID}/refine", json={"mode": mode}, headers=auth)
        assert r.status_code == 202 and r.json() == {"ok": True}
    assert queue.calls == [(SID, "refine"), (SID, "revert")]


@pytest.mark.parametrize("body", [{"mode": "plain"}, {"mode": "other"}, {}, {"mode": 1}, [], None])
def test_refine_endpoint_accepts_refine_and_revert_only(make_client, auth, body):
    queue = RefineQueue()
    client = make_client(queue=queue)
    r = client.post(f"/v1/sessions/{SID}/refine", json=body, headers=auth)
    assert r.status_code == 400
    assert queue.calls == []


def test_refine_endpoint_409_when_processing(make_client, auth):
    from pleed.queue import NotRetryable

    queue = RefineQueue(
        error=NotRetryable(f"session {SID}: it is processing: only a done session can be refined again")
    )
    r = make_client(queue=queue).post(f"/v1/sessions/{SID}/refine", json={"mode": "refine"}, headers=auth)
    assert r.status_code == 409
    assert r.json()["error"] == "not_refinable" and "processing" in r.json()["detail"]


def test_refine_endpoint_without_queue_503(make_client, auth):
    r = make_client().post(f"/v1/sessions/{SID}/refine", json={"mode": "refine"}, headers=auth)
    assert r.status_code == 503 and r.json()["error"] == "no_queue"


def test_refine_endpoint_needs_the_token(client):
    assert client.post(f"/v1/sessions/{SID}/refine", json={"mode": "refine"}).status_code == 401
    assert client.get("/v1/refine").status_code == 401
    assert client.post("/v1/refine/test", json={}).status_code == 401
    assert client.get("/v1/glossary/suggestions").status_code == 401
    assert client.get(f"/v1/sessions/{SID}/edits").status_code == 401


def test_sessions_list_carries_phase_refine_and_refinable(client, auth, store, tmp_path):
    _done_session(store, tmp_path)
    store.set_state(SID, "done", refine={"status": "refined", "edits": 2, "reason": None})
    row = client.get("/v1/sessions", headers=auth).json()[0]
    assert row["phase"] is None
    assert row["refine"]["status"] == "refined"
    assert row["refinable"] is False  # no stored transcript yet
    _write_transcript(store, SID, [_seg("s1", 0, "Да.", "да", "Да", True)])
    assert client.get("/v1/sessions", headers=auth).json()[0]["refinable"] is True
    store.set_state(SID, "processing", expect="done", phase="refine")
    row = client.get("/v1/sessions", headers=auth).json()[0]
    assert row["phase"] == "refine" and row["refinable"] is False


def test_settings_mask_the_credentials_of_the_server_address(client, auth):
    _saved(base_url="https://user:pw@api.example.com/v1?token=abc")
    shown = client.get("/v1/settings", headers=auth).json()["settings"]["refine"]["base_url"]
    assert shown == "https://***@api.example.com/v1?***"
    body = client.get("/v1/settings", headers=auth).json()["settings"]
    # Echoing the masked value back counts as unchanged; the stored address is kept.
    assert client.put("/v1/settings", json=body, headers=auth).status_code == 200
    assert config.load().refine.base_url == "https://user:pw@api.example.com/v1?token=abc"
    body["refine"]["base_url"] = "https://***@evil.example/v1"
    r = client.put("/v1/settings", json=body, headers=auth)
    assert r.status_code == 400 and r.json()["error"] == "refine_read_only"
    assert "pw" not in r.text


def test_settings_mask_the_command_arguments_and_take_them_back_unchanged(client, auth):
    _saved(command=["llm", "--key", "sk-secret"])
    body = client.get("/v1/settings", headers=auth).json()["settings"]
    assert body["refine"]["command"] == ["llm", "••••", "••••"]
    assert client.put("/v1/settings", json=body, headers=auth).status_code == 200
    assert config.load().refine.command == ["llm", "--key", "sk-secret"]


def test_put_settings_switching_provider_resets_a_foreign_model(client, auth):
    _saved(provider="claude-code", model="sonnet")
    body = client.get("/v1/settings", headers=auth).json()["settings"]
    body["refine"]["provider"] = "codex"  # the model stays "sonnet": not a Codex model
    body["refine"]["effort"] = "medium"
    assert client.put("/v1/settings", json=body, headers=auth).status_code == 200
    saved = config.load().refine
    assert (saved.provider, saved.model, saved.effort) == ("codex", None, None)
    body = client.get("/v1/settings", headers=auth).json()["settings"]
    body["refine"].update(provider="claude-code", model="opus")
    assert client.put("/v1/settings", json=body, headers=auth).status_code == 200
    assert config.load().refine.model == "opus"  # fits the new provider: kept
    body["refine"].update(provider="codex", model="gpt-6.2-sol")
    assert client.put("/v1/settings", json=body, headers=auth).status_code == 200
    assert config.load().refine.model == "gpt-6.2-sol"  # a full slug is a Codex model
    body["refine"].update(provider="openai-compatible", model="terra")
    assert client.put("/v1/settings", json=body, headers=auth).status_code == 200
    assert config.load().refine.model is None  # a CLI family is no server model
    body["refine"].update(model="gpt-4.1-mini")
    assert client.put("/v1/settings", json=body, headers=auth).status_code == 200
    assert config.load().refine.model == "gpt-4.1-mini"  # same provider as stored: untouched


# ---- logic.js: AI refine card, glossary panel, «What was corrected» (run with node) ----------------


def test_parse_glossary_text():
    result = _logic(
        r"""L.parseGlossaryText("Fast Sell: фаст сел, фастсел\n\n  Supreme Values  \n# a comment\n"""
        r""": orphan\nОк: x, , x, y\n" + "a".repeat(81))"""
    )
    assert result["entries"] == [
        {"term": "Fast Sell", "variants": ["фаст сел", "фастсел"]},
        {"term": "Supreme Values", "variants": []},
        {"term": "Ок", "variants": ["x", "y"]},  # blanks and repeats dropped, like the daemon does
    ]
    assert result["problems"] == [{"line": 5, "code": "empty_term"}, {"line": 7, "code": "too_long"}]


def test_glossary_duplicate_problem():
    result = _logic(
        """L.glossaryProblems([
          {term: "Fast Sell", variants: []}, {term: " fast sell ", variants: ["x"]},
          {term: "  ", variants: []}, {term: "Ok", variants: ["v".repeat(81)]},
          {term: "Many", variants: Array.from({length: 21}, (_, i) => `v${i}`)},
        ])"""
    )
    assert result == [
        {"row": 1, "code": "duplicate", "first": 0},
        {"row": 2, "code": "empty_term"},
        {"row": 3, "code": "too_long"},
        {"row": 4, "code": "too_many"},
    ]


def test_pasted_glossary_merges_into_the_draft_ignoring_case():
    result = _logic(
        """L.mergeGlossary(
          [{term: "Fast Sell", variants: ["фаст сел"]}],
          [{term: "fast sell", variants: ["фаст сел", "фастсел"]}, {term: "Дозорный", variants: []}],
        )"""
    )
    assert result == {
        "entries": [
            {"term": "Fast Sell", "variants": ["фаст сел", "фастсел"]},
            {"term": "Дозорный", "variants": []},
        ],
        "added": 1,
        "updated": 1,
    }
    assert _logic('L.splitVariants(" a, b ,, a,c ")') == ["a", "b", "c"]


def test_word_diff_marks_changed_words():
    diff = _logic('L.wordDiff("фаст сел работает", "Fast Sell работает.")')
    assert [(d["text"], d["kind"]) for d in diff] == [
        ("фаст", "del"),
        ("сел", "del"),
        ("Fast", "ins"),
        ("Sell", "ins"),
        ("работает", "same"),
        (".", "ins"),
    ]
    assert [d["space"] for d in diff] == [False, True, False, True, True, False]  # "работает." stays glued
    assert _logic('L.wordDiff("", "добавлено")') == [{"text": "добавлено", "kind": "ins", "space": False}]
    assert _logic('L.wordDiff("same text", "same text").every(d => d.kind === "same")') is True


def test_refine_chip_states():
    result = _logic(
        """[
          {state: "processing", phase: "refine", refine: null},
          {state: "processing", phase: "stt", refine: null},
          {state: "done", refine: null},
          {state: "done", refinable: true, refine: {status: "refined", edits: 14, chunks: 3, chunks_done: 3}},
          {state: "done", refinable: true,
           refine: {status: "partial", edits: 5, chunks: 9, chunks_done: 6, reason: "лимит времени"}},
          {state: "done", refinable: true, refine: {status: "fallback", edits: 0, reason: "ключ отклонён"}},
          {state: "done", refinable: true, refine: {status: "reverted", edits: 14}},
          {state: "done", refinable: false, refine: {status: "partial", edits: 5, chunks: 9, chunks_done: 6}},
          {state: "done", excluded: true, refine: {status: "refined", edits: 1}},
        ].map((s) => L.refineChip(s, true))"""
    )
    running, stt, never, refined, partial, fallback, reverted, not_refinable, excluded = result
    assert running["key"] == "ses.refine_running" and running["actions"] == []
    assert stt is None and excluded is None
    assert never["key"] == "ses.refine_offer" and never["actions"] == ["refine"]  # done before the switch
    assert (
        refined["key"] == "ses.refine_done"
        and refined["args"]["edits"] == 14
        and refined["args"]["count"] == 14
    )
    assert refined["actions"] == ["edits"]
    # the reason is in the chip's own text: a tooltip never shows on touch or keyboard
    assert partial["key"] == "ses.refine_partial_reason"
    assert partial["args"] == {"left": 3, "total": 9, "reason": "лимит времени"}
    assert partial["actions"] == ["edits", "refine"]
    assert fallback["key"] == "ses.refine_fallback" and fallback["args"] == {"reason": "ключ отклонён"}
    assert fallback["actions"] == ["refine"]
    assert reverted["key"] == "ses.refine_reverted" and reverted["actions"] == ["refine_again"]
    assert not_refinable["actions"] == ["edits"]  # the daemon would refuse a new pass: no button


def test_privacy_line_local_and_audio():
    anthropic = {"label": "Anthropic", "local": False, "kind": "service"}
    local = {"label": "localhost:11434", "local": True, "kind": "api"}
    command = {"label": "llm", "local": False, "kind": "command"}
    deepgram = {"name": "deepgram", "kind": "cloud", "provider": "Deepgram"}
    gigaam = {"name": "gigaam", "kind": "local"}
    cases = json.dumps(
        [
            [anthropic, None],
            [anthropic, gigaam],
            [anthropic, deepgram],
            [local, None],
            [local, deepgram],
            [command, None],
            [command, deepgram],
            [None, None],
        ]  # fmt: skip
    )
    result = _logic(f"{cases}.map(([d, e]) => L.privacyLine(d, e))")
    assert result[0] == {"key": "tr.refine_privacy_remote", "args": {"dest": "Anthropic"}, "kind": "warn"}
    assert result[1] == result[0]  # a local second engine sends nothing
    assert result[2] == {
        "key": "tr.refine_privacy_audio",
        "args": {"audio": "Deepgram", "dest": "Anthropic"},
        "kind": "warn",
    }
    assert result[3] == {"key": "tr.refine_privacy_local", "args": {}, "kind": "good"}
    assert result[4] == {
        "key": "tr.refine_privacy_audio_local",
        "args": {"audio": "Deepgram"},
        "kind": "warn",
    }
    assert result[5] == {"key": "tr.refine_privacy_command", "args": {"name": "llm"}, "kind": "warn"}
    assert result[6] == {
        "key": "tr.refine_privacy_audio_command",
        "args": {"audio": "Deepgram", "name": "llm"},
        "kind": "warn",
    }
    assert result[7] is None


def test_refine_destination_follows_the_draft_not_the_saved_provider():
    info = {
        "presets": [
            {"id": "openai", "label": "OpenAI", "url": "https://api.openai.com/v1", "local": False},
            {"id": "ollama", "label": "Ollama", "url": "http://localhost:11434/v1", "local": True},
        ],
        "command": ["llm", "••••"],
        "base_url": None,
    }
    drafts = json.dumps(
        [
            {"provider": "claude-code"},
            {"provider": "codex"},
            {"provider": "openai-compatible", "preset": "openai"},
            {"provider": "openai-compatible", "preset": "ollama"},
            {"provider": "openai-compatible", "preset": None},
            {"provider": "command"},
        ]  # fmt: skip
    )
    result = _logic(f"{drafts}.map(d => L.refineDestination(d, {json.dumps(info)}))")
    assert result[0] == {"label": "Anthropic", "local": False, "kind": "service"}
    assert result[1] == {"label": "OpenAI", "local": False, "kind": "service"}
    assert result[2] == {"label": "OpenAI (api.openai.com)", "local": False, "kind": "api"}
    assert result[3] == {"label": "Ollama (localhost:11434)", "local": True, "kind": "api"}
    assert result[4] is None  # nothing picked yet: nothing to name
    assert result[5] == {"label": "llm", "local": False, "kind": "command"}
    # An address set with `pleed refine set --base-url` wins over any preset, as in the daemon.
    custom = {**info, "base_url": "http://***@127.0.0.1:8080/v1?***"}
    draft = "{provider: 'openai-compatible', preset: 'openai'}"
    assert _logic(f"L.refineDestination({draft}, {json.dumps(custom)})") == {
        "label": "127.0.0.1:8080", "local": True, "kind": "api",
    }  # fmt: skip
    no_command = {**info, "command": None}
    assert _logic(f"L.refineDestination({{provider: 'command'}}, {json.dumps(no_command)})") is None


def test_second_engine_choices_skip_the_main_engine_and_put_installed_first():
    engines = json.dumps(
        [
            {"name": "deepgram", "kind": "cloud", "available": True, "provider": "Deepgram"},
            {"name": "faster-whisper", "kind": "local", "available": True},
            {"name": "gigaam", "kind": "local", "available": False},
            {"name": "mlx-whisper", "kind": "local", "available": True},
        ]  # fmt: skip
    )
    result = _logic(
        f"[L.secondEngines({engines}, 'mlx-whisper', 'ru'), L.secondEngines({engines}, 'gigaam', 'en')]"
    )
    assert result[0]["choices"] == [
        "faster-whisper",
        "deepgram",
        "gigaam",
    ]  # installed local, cloud, then the rest
    assert result[0]["suggested"] == "faster-whisper"  # GigaAM is not installed: the first installed one
    assert result[1]["choices"] == ["faster-whisper", "mlx-whisper", "deepgram"]
    assert result[1]["suggested"] == "faster-whisper"
    # Russian with both installed: the Whisper + GigaAM pair the bench measured, whichever is not the main.
    installed = engines.replace('"available": false', '"available": true')
    pair = _logic(
        f"[L.secondEngines({installed}, 'mlx-whisper', 'ru'), L.secondEngines({installed}, 'gigaam', 'ru')]"
    )
    assert [p["suggested"] for p in pair] == ["gigaam", "mlx-whisper"]  # as recommendedSecondEngine ticks
    assert _logic(f"L.secondEngines({installed}, 'gigaam', 'en').suggested") == "faster-whisper"


def test_turning_refine_on_ticks_the_measured_second_engine_only_when_it_is_installed():
    """Second opinion is «recommended on» for Russian (or detected) calls: the Whisper + GigaAM pair,
    whichever is not the main engine, and only an installed one; anything else leaves it off."""
    rows = [
        {"name": "deepgram", "kind": "cloud", "available": True},
        {"name": "faster-whisper", "kind": "local", "available": True},
        {"name": "gigaam", "kind": "local", "available": True},
        {"name": "mlx-whisper", "kind": "local", "available": True},
    ]
    no_mlx = [{**r, "available": r["name"] != "mlx-whisper"} for r in rows]
    no_gigaam = [{**r, "available": r["name"] != "gigaam"} for r in rows]
    cases = [
        (rows, "mlx-whisper", "ru", "gigaam"),
        (rows, "faster-whisper", "auto", "gigaam"),
        (rows, "faster-whisper", None, "gigaam"),  # no language saved = detect
        (rows, "gigaam", "ru", "mlx-whisper"),  # Apple silicon: MLX is installed
        (no_mlx, "gigaam", "ru", "faster-whisper"),  # elsewhere
        (no_gigaam, "mlx-whisper", "ru", None),  # the partner is not installed: off
        (rows, "mlx-whisper", "en", None),  # not measured on other languages: off
        (rows, "deepgram", "ru", None),  # a cloud main engine has no measured partner
        (None, "mlx-whisper", "ru", None),  # engines not loaded yet
    ]
    args = [", ".join(json.dumps(x) for x in case[:3]) for case in cases]
    calls = [f"L.recommendedSecondEngine({a})" for a in args]
    got = _logic("[" + ",".join(calls) + "]")
    assert got == [want for *_, want in cases]


def test_suggestion_list_puts_a_restored_term_back_at_once():
    """The draft decides: a term restored from the fold (dismissed in an earlier save) is listed again
    with its count; one accepted or dismissed in the draft is not."""
    loaded = {
        "pending": [{"term": "Grafana", "calls": 2}, {"term": "Fastsell", "calls": 3}],
        "dismissed": [{"term": "Дозорный", "calls": 4}, {"term": "PostHog", "calls": 2}],
    }
    got = _logic(f"L.suggestionList({json.dumps(loaded)}, [{{term: 'fastsell', variants: []}}], ['PostHog'])")
    assert got == [{"term": "Дозорный", "calls": 4}, {"term": "Grafana", "calls": 2}]
    assert _logic("L.suggestionList(null, [], [])") == []


def test_glossary_section_sits_between_names_and_hooks():
    app = (WEB / "app.js").read_text(encoding="utf-8")
    order = re.findall(r'\{ id: "(\w+)", key:', app)
    assert order[order.index("names") + 1] == "glossary" and order[order.index("glossary") + 1] == "hooks"
    html = (WEB / "index.html").read_text(encoding="utf-8")
    panels = re.findall(r'data-panel="(\w+)"', html)
    assert panels == order
    assert re.search(r'<dialog id="edits" class="dialog dialog-wide"', html)


def test_refine_card_never_offers_to_type_a_model_or_a_program():
    """The model is always picked from a list (the owner: nobody types it), and the command and address
    are shown read-only with the terminal command that sets them."""
    forms = (WEB / "forms.js").read_text(encoding="utf-8")
    card = forms.split("// ---- Transcription › AI refine", 1)[1].split("// ---- Outputs", 1)[0]
    assert "function refineCard" in card
    assert "textInput(" not in card and '<input type="text"' not in card
    assert "pleed refine set --command" in card and "pleed refine set --base-url" in (
        WEB / "i18n.js"
    ).read_text("utf-8")


def test_texts_named_by_the_refine_helpers_exist_in_both_languages():
    """``refineChip`` and ``privacyLine`` return keys the page passes to t() as values: the static key
    check cannot see them."""
    logic = (WEB / "logic.js").read_text(encoding="utf-8")
    named = set(re.findall(r'key: (?:refine\.reason \? )?"((?:ses|tr)\.refine_[\w]+)"', logic))
    for pair in re.findall(r'\? "((?:ses|tr)\.refine_\w+)" : "((?:ses|tr)\.refine_\w+)"', logic):
        named |= set(pair)
    expected = {
        "ses.refine_running", "ses.refine_done", "ses.refine_partial", "ses.refine_fallback",
        "ses.refine_off", "ses.refine_reverted", "tr.refine_privacy_local", "tr.refine_privacy_audio_command",
    }  # fmt: skip
    assert expected <= named
    keys = _i18n_keys()
    assert named <= keys["en"] and named <= keys["ru"], named - keys["en"]


def test_page_only_icons_stay_out_of_the_icons_the_extension_bundles():
    """The extension bundles icons.js: an icon only the page needs goes to page-icons.js, so the
    extension's build id (and `pleed doctor`'s reload warning) does not change with the page."""
    shared = (WEB / "icons.js").read_text(encoding="utf-8")
    page = (WEB / "page-icons.js").read_text(encoding="utf-8")
    for name in re.findall(r"^  (\w+): \[", page, re.M):
        assert f"\n  {name}: [" not in shared, name
    for module in PAGE_SCRIPTS:
        if module not in ("icons.js", "page-icons.js"):
            assert 'from "./icons.js"' not in (WEB / module).read_text(encoding="utf-8"), module


# ---- fix wave: refine offer, toggle-off, «Check» blockers, second-engine labels ------------------------


def test_refine_chip_offers_improve_on_a_call_done_without_ai_only_while_refine_is_on():
    result = _logic(
        """[
          [{state: "done", refinable: true, refine: null}, true],
          [{state: "done", refinable: true, refine: null}, false],
          [{state: "done", refinable: false, refine: null}, true],
          [{state: "done", excluded: true, refinable: true, refine: null}, true],
          [{state: "failed", refinable: true, refine: null}, true],
        ].map(([s, on]) => L.refineChip(s, on))"""
    )
    offer, off, not_refinable, excluded, failed = result
    assert offer["key"] == "ses.refine_offer" and offer["actions"] == ["refine"]
    assert off is None and not_refinable is None and excluded is None and failed is None


def test_refine_chip_hides_the_refine_actions_while_refine_is_off():
    result = _logic(
        """[
          {state: "done", refinable: true, refine: {status: "refined", edits: 2}},
          {state: "done", refinable: true, refine: {status: "partial", edits: 5, chunks: 9, chunks_done: 6}},
          {state: "done", refinable: true, refine: {status: "fallback", edits: 0, reason: "x"}},
          {state: "done", refinable: true, refine: {status: "reverted", edits: 14}},
        ].map((s) => L.refineChip(s, false).actions)"""
    )
    assert result == [["edits"], ["edits"], [], []]  # «What was corrected» (and its «Undo AI») stays


def test_edits_dialog_offers_improve_again_only_while_refine_is_on():
    result = _logic(
        """[
          L.editsActions("refined", true, true), L.editsActions("partial", true, false),
          L.editsActions("reverted", true, true), L.editsActions("reverted", true, false),
          L.editsActions("refined", false, true), L.editsActions("fallback", true, true),
        ]"""
    )
    assert result == [["revert"], ["revert"], ["refine_again"], [], [], []]


def test_turning_refine_off_drops_the_second_engine_and_on_suggests_it_again():
    engines = json.dumps([{"name": "mlx-whisper", "available": True}, {"name": "gigaam", "available": True}])
    result = _logic(
        f"""(() => {{
          const ctx = {{engines: {engines}, primary: "mlx-whisper", language: "ru"}};
          const refine = {{enabled: true, second_engine: "deepgram"}};
          const off = {{...L.refineToggled(refine, false, ctx)}};
          const on = {{...L.refineToggled(refine, true, ctx)}};
          const kept = L.refineToggled({{enabled: false, second_engine: "faster-whisper"}}, true, ctx);
          return [off, on, kept];
        }})()"""
    )
    off, on, kept = result
    assert off == {"enabled": False, "second_engine": None}  # a cloud one must not keep getting audio
    assert on == {"enabled": True, "second_engine": "gigaam"}
    assert kept["second_engine"] == "faster-whisper"  # a choice already made is kept when turning on


def test_check_says_why_it_cannot_run_instead_of_where_the_sample_would_go():
    api = {"label": "OpenAI (api.openai.com)", "local": False, "kind": "api"}
    local = {"label": "Ollama (localhost:11434)", "local": True, "kind": "api"}
    service = {"label": "Anthropic", "local": False, "kind": "service"}
    cases = json.dumps(
        [
            [{"provider": "claude-code"}, {"claude_path": "/bin/claude"}, service],
            [{"provider": "claude-code"}, {"claude_path": None}, service],
            [{"provider": "codex"}, {"codex_path": None}, service],
            [{"provider": "openai-compatible"}, {}, None],
            [{"provider": "openai-compatible", "preset": "openai"}, {"key_set": True}, api],
            [{"provider": "openai-compatible", "preset": "openai"}, {"key_set": False}, api],
            [{"provider": "openai-compatible", "preset": "openai", "model": "m"}, {"key_set": False}, api],
            [{"provider": "openai-compatible", "preset": "openai", "model": "m"}, {"key_set": True}, api],
            [{"provider": "openai-compatible", "preset": "ollama", "model": "m"}, {"key_set": False}, local],
            [{"provider": "command"}, {"command": None}, None],
        ]
    )
    result = _logic(f"{cases}.map(([r, d, dest]) => L.refineTestBlocker(r, d, dest))")
    assert result == [
        None,
        {"key": "tr.refine_test_need_program", "args": {"program": "claude"}},
        {"key": "tr.refine_test_need_program", "args": {"program": "codex"}},
        {"key": "tr.refine_test_pick", "args": {}},
        {"key": "tr.refine_test_need_model", "args": {}},
        {"key": "tr.refine_test_need_key", "args": {}},  # the key first: without it no model is listed
        {"key": "tr.refine_test_need_key", "args": {}},
        None,
        None,  # a local server needs no key
        {"key": "tr.refine_test_need_command", "args": {}},
    ]


def test_check_time_under_a_second_reads_less_than_one():
    assert _logic("[0, 0.4, 0.96, 1.2, 12.6].map(L.testSeconds)") == ["<1", "<1", "1", "1", "13"]


def test_second_engine_options_use_names_people_know():
    rows = json.dumps(
        [
            {"name": "gigaam", "kind": "local", "available": True},
            {"name": "mlx-whisper", "kind": "local", "available": False},
            {
                "name": "deepgram",
                "kind": "cloud",
                "provider": "Deepgram",
                "available": False,
                "key_set": False,
            },
            {"name": "groq", "kind": "cloud", "provider": "Groq", "available": True, "key_set": True},
            {"name": "openai", "kind": "cloud", "provider": "OpenAI", "available": False, "key_set": True},
            {"name": "custom", "kind": "local", "available": True},
        ]
    )
    result = _logic(f"{rows}.map(L.secondEngineOption)")
    assert result == [
        {"label": "GigaAM v4", "tags": []},
        {"label": "Whisper (MLX)", "tags": ["tr.not_installed"]},
        # a cloud engine without its key: "no key", not "not installed"
        {"label": "Deepgram", "tags": ["tr.refine_second_cloud", "tr.refine_second_no_key"]},
        {"label": "Groq", "tags": ["tr.refine_second_cloud"]},
        {"label": "OpenAI", "tags": ["tr.refine_second_cloud", "tr.unavailable"]},
        {"label": "custom", "tags": []},
    ]
    hints = _logic(
        "[{name: 'gigaam', kind: 'local'}, {name: 'groq', kind: 'cloud', provider: 'Groq'}, null]"
        ".map(L.secondEngineHint)"
    )
    assert hints == [
        {"key": "tr.refine_second_hint", "args": {}},
        {"key": "tr.refine_second_hint_cloud", "args": {"provider": "Groq"}},
        {"key": "tr.refine_second_hint", "args": {}},
    ]


def test_a_call_title_falls_back_to_its_meeting_code_as_in_the_files():
    result = _logic(
        """[{title: "Weekly", meeting_code: "abc"}, {title: "  ", meeting_code: "abc-defg-hij"},
            {title: "", meeting_code: ""}].map(L.sessionTitle)"""
    )
    assert result == ["Weekly", "abc-defg-hij", None]


def test_fix_wave_texts_exist_in_both_languages():
    keys = _i18n_keys()
    wanted = {
        "ses.refine_offer", "ses.refine_partial_reason", "tr.refine_test_need_program",
        "tr.refine_test_need_model", "tr.refine_test_need_key", "tr.refine_test_need_command",
        "tr.refine_second_cloud", "tr.refine_second_no_key", "tr.refine_second_hint_cloud",
        "tr.unavailable", "gl.suggestions_done",
    }  # fmt: skip
    assert wanted <= keys["en"] and wanted <= keys["ru"], wanted - (keys["en"] & keys["ru"])


def test_check_shows_the_providers_own_words_only_for_errors_without_a_plain_fix():
    from pleed.refine.reasons import FIXES

    forms = (WEB / "forms.js").read_text(encoding="utf-8")
    known = re.search(r"const KNOWN_TEST_ERRORS = new Set\(\[([^\]]*)\]\)", forms)
    assert known, "KNOWN_TEST_ERRORS moved? update this test"
    assert set(re.findall(r'"(\w+)"', known.group(1))) == set(FIXES)
    assert "result.detail" in forms
