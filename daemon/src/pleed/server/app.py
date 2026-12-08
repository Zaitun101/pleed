"""Starlette app: routes and error mapping for protocol v1.

Auth, pairing and the origin policy live in ``server.auth``; this module only wires them in a
middleware (host and origin check, CORS headers, bearer token) and maps store/protocol errors
to the JSON error bodies of the protocol.
"""

from __future__ import annotations

import hashlib
import json
import logging
import mimetypes
import re
import threading
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

import pleed
from pleed import calendar, config, engine_sample, engines, extension_builds, hooks, reveal
from pleed.protocol import ProtocolMismatch
from pleed.queue import NotRetryable, refine_problem, retry_problem
from pleed.refine import suggestions
from pleed.server import auth, refine_api, summary
from pleed.store import CorruptSession, SessionStore, UnknownSession

log = logging.getLogger("pleed.server")

EVENTS_LIMIT = 5 * 1024 * 1024
CHUNK_LIMIT = 2 * 1024 * 1024
SETTINGS_LIMIT = 1024 * 1024
DEFAULT_SESSIONS_LIMIT = 20
MAX_SESSIONS_LIMIT = 200

CORS_METHODS = "GET, POST, PUT, DELETE"
CORS_HEADERS = "Authorization, Content-Type, If-Match"
OPEN_PATHS = frozenset({"/v1/health", "/v1/pair"})
OPEN_PREFIXES = ("/ui",)  # the static settings page; it reads its token from the URL fragment
WEB_DIR = Path(__file__).resolve().parent.parent / "web"
UI_HEADERS = {
    # No inline script or style, nothing from other origins, no framing.
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff",
    # Revalidate on every load (an ETag check, free on localhost): after an upgrade the browser
    # must not keep running last version's modules against the new API.
    "Cache-Control": "no-cache",
}
HEADER_MASK = "••••"
DOCTOR_LANGUAGES = ("en", "ru")
READONLY_SETTINGS = ["hooks"]  # shown by the settings page but not changeable over the API


class SettingsProvider(Protocol):
    """``load`` and ``save``; an optional ``path()`` names the file (default ``config.path``)."""

    def load(self) -> config.Settings: ...
    def save(self, settings: config.Settings) -> None: ...


class JobQueue(Protocol):
    def retry(self, sid: str) -> Any: ...
    def refine_again(self, sid: str, mode: str) -> Any: ...


# The settings page's own file types. On Windows `mimetypes` reads the registry, where `.js` is
# sometimes `text/plain`; Chrome then refuses the page's module scripts and the page stays blank.
_PAGE_TYPES = ((".js", "text/javascript"), (".css", "text/css"), (".svg", "image/svg+xml"))


def pin_page_types() -> None:
    """Make the page's file types independent of the OS registry (called by `create_app`)."""
    mimetypes.init()  # read the system tables first, so a later lazy init cannot undo the pins
    for ext, kind in _PAGE_TYPES:
        mimetypes.add_type(kind, ext)


def mask_url(url: str | None) -> str | None:
    """``scheme://host[:port]/...``: the path, query and credentials of a webhook address often carry
    its secret token. None for no address; an address without a host is masked whole."""
    if not url:
        return url
    try:
        parts = urlsplit(url)
    except ValueError:  # e.g. an unclosed IPv6 bracket: still not a reason to fail the whole page
        return HEADER_MASK
    host = parts.netloc.rpartition("@")[2]
    return f"{parts.scheme}://{host}/..." if parts.scheme and host else HEADER_MASK


def settings_revision(settings: config.Settings) -> str:
    """A short fingerprint of the stored settings: a save names the revision it was edited from
    (``If-Match``), so a change made elsewhere since then is not reverted silently. Calendars are left
    out: a save merges them instead of replacing them (``_calendar_edits``), and they are added and
    removed through ``/v1/calendars``, which must not make the page's next save look stale."""
    data = settings.model_dump(mode="json", exclude={"calendars"})
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:16]


def _if_match(request: Request) -> str | None:
    """The revision a ``PUT /v1/settings`` was based on (``If-Match: "<revision>"``), if it names one."""
    raw = request.headers.get("if-match")
    if raw is None or raw.strip() == "*":
        return None
    return raw.strip().removeprefix("W/").strip('"')


def display_path(path: Path) -> str:
    """``path`` with the home folder written as ``~`` (for showing only)."""
    try:
        return str(Path("~") / Path(path).relative_to(Path.home()))
    except ValueError:
        return str(path)


def public_settings(settings: config.Settings) -> dict[str, Any]:
    """The settings as the API shows them: a webhook header value is shown only when it is a
    ``keychain:<name>`` reference (as written); any other value may be a secret and is masked. The
    webhook address is shown as its scheme and host (``mask_url``), the run-command as its program
    with every argument masked (an argument such as ``Authorization: Bearer …`` may be a token)."""
    data = settings.model_dump(mode="json")
    data["hooks"]["webhook_url"] = mask_url(data["hooks"]["webhook_url"])
    command = data["hooks"]["run_command"]
    if command:
        data["hooks"]["run_command"] = [command[0], *(HEADER_MASK for _ in command[1:])]
    # The same for the AI server's address (its credentials) and a refine command's arguments.
    data["refine"]["base_url"] = refine_api.mask_userinfo(data["refine"]["base_url"])
    data["refine"]["command"] = refine_api.masked_command(data["refine"]["command"])
    headers = data["hooks"]["webhook_headers"]
    data["hooks"]["webhook_headers"] = {
        name: value if value.startswith(hooks.KEYCHAIN_PREFIX) else HEADER_MASK
        for name, value in headers.items()
    }
    return data


def _page_language(request: Request) -> str:
    """``?lang=`` (en, ru) of a request whose answer words things for the page; English by default."""
    lang = request.query_params.get("lang", "en")
    if lang not in DOCTOR_LANGUAGES:
        raise ApiError(400, "bad_parameter", f"lang must be one of {', '.join(DOCTOR_LANGUAGES)}")
    return lang


def _run_doctor(lang: str) -> list[dict[str, Any]]:
    from pleed import doctor  # imports the service and client modules: only when asked

    return [check.to_dict() for check in doctor.run(lang)]


class ApiError(Exception):
    def __init__(self, status: int, code: str, detail: Any = None, **extra: Any) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.detail = detail
        self.extra = extra


def _error(status: int, code: str, detail: Any = None, **extra: Any) -> JSONResponse:
    body: dict[str, Any] = {"error": code, **extra}
    if detail is not None:
        body["detail"] = detail
    return JSONResponse(body, status_code=status)


# ---- middleware ------------------------------------------------------------------------


class GuardMiddleware(BaseHTTPMiddleware):
    """Host and origin checks, CORS headers, preflight, bearer-token check."""

    def __init__(
        self, app: Any, *, pairing: auth.PairingManager, chrome_extension_ids: tuple[str, ...]
    ) -> None:
        super().__init__(app)
        self.pairing = pairing
        self.chrome_extension_ids = chrome_extension_ids

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        host = request.headers.get("host")
        origin = request.headers.get("origin")
        if not auth.host_allowed(host):
            return _error(403, "forbidden_host")
        if not auth.origin_allowed(origin, host, self.chrome_extension_ids):
            return _error(403, "forbidden_origin")

        if request.method == "OPTIONS" and origin is not None:
            response: Response = Response(status_code=204)
            response.headers["Access-Control-Allow-Methods"] = CORS_METHODS
            response.headers["Access-Control-Allow-Headers"] = CORS_HEADERS
            response.headers["Access-Control-Max-Age"] = "600"
        elif not self._is_open(request.url.path) and not self.pairing.valid(
            auth.bearer_token(request.headers.get("authorization")) or ""
        ):
            response = _error(401, "unauthorized")
        else:
            try:
                response = await call_next(request)
            except Exception:
                # Unmapped error: answer here so the extension still gets CORS headers and can
                # read the 500 (outside this middleware the browser would see an opaque failure).
                log.exception("unhandled error on %s %s", request.method, request.url.path)
                response = _error(500, "internal")

        if self._is_ui(request.url.path):
            response.headers.update(UI_HEADERS)
        if origin is not None:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers.append("Vary", "Origin")
        return response

    @staticmethod
    def _is_ui(path: str) -> bool:
        return any(path == p or path.startswith(p + "/") for p in OPEN_PREFIXES)

    @classmethod
    def _is_open(cls, path: str) -> bool:
        return path in OPEN_PATHS or cls._is_ui(path)


# ---- helpers ---------------------------------------------------------------------------


async def read_body(request: Request, limit: int) -> bytes:
    """The request body, refused with 413 as soon as it is known to exceed ``limit``."""
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > limit:
        raise ApiError(413, "too_large", {"limit": limit})
    chunks: list[bytes] = []
    size = 0
    async for part in request.stream():
        size += len(part)
        if size > limit:
            raise ApiError(413, "too_large", {"limit": limit})
        chunks.append(part)
    return b"".join(chunks)


async def read_json(request: Request, limit: int) -> Any:
    body = await read_body(request, limit)
    try:
        return json.loads(body)
    except ValueError as exc:  # includes UnicodeDecodeError
        raise ApiError(400, "bad_json", str(exc)) from None


async def read_optional_json(request: Request, limit: int, empty: Any = None) -> Any:
    """Like ``read_json`` (through the same size limit, never buffering more), but an empty body is
    ``empty``."""
    body = await read_body(request, limit)
    if not body.strip():
        return empty
    try:
        return json.loads(body)
    except ValueError as exc:  # includes UnicodeDecodeError
        raise ApiError(400, "bad_json", str(exc)) from None


def _int_param(raw: str | None, name: str, *, minimum: int = 0) -> int:
    if raw is None or not raw.isascii() or not raw.lstrip("-").isdigit() or int(raw) < minimum:
        raise ApiError(400, "bad_parameter", f"{name} must be an integer >= {minimum}")
    return int(raw)


def _settings_update(current: config.Settings, body: dict[str, Any]) -> config.Settings:
    """The settings a ``PUT /v1/settings`` body asks for, on top of ``current``."""
    if "hooks" in body:
        # Run command and webhook are editable only in TOML or the CLI: a web page (or any token
        # holder) must not be able to make the daemon execute or call anything.
        try:
            proposed = config.Hooks.model_validate(body["hooks"])
        except ValidationError:
            raise ApiError(400, "hooks_read_only", "hooks cannot be changed over the API") from None
        # A client may echo back what it read: the masked form counts as unchanged.
        unchanged = (
            current.hooks.model_dump(),
            config.Hooks.model_validate(public_settings(current)["hooks"]).model_dump(),
        )
        if proposed.model_dump() not in unchanged:
            raise ApiError(400, "hooks_read_only", "hooks cannot be changed over the API")
    body = {
        **body,
        "hooks": current.hooks.model_dump(mode="json"),
        "refine": _refine_edits(current, body.get("refine")),
        "calendars": _calendar_edits(current, body.get("calendars")),
    }
    return config.Settings.model_validate(body)  # ValidationError -> 400


# Refine fields that make the daemon run a program or call an address: like ``hooks``, never set here.
REFINE_EXEC_FIELDS = ("command", "base_url", "claude_path", "codex_path")


def _refine_edits(current: config.Settings, proposed: Any) -> dict[str, Any]:
    """``refine`` for a settings save: the page's fields on top of the stored ones, the program and
    address fields always the stored ones. A client may echo them back unchanged (or leave them out);
    a different value is refused, and the error never repeats it."""
    kept = current.refine.model_dump(mode="json")
    if proposed is None:
        return kept
    if not isinstance(proposed, dict):
        raise ApiError(400, "bad_request", "refine must be an object")
    for name in REFINE_EXEC_FIELDS:
        if name not in proposed:
            continue
        try:
            value = config.Refine.model_validate({name: proposed[name]}).model_dump(mode="json")[name]
        except ValidationError:
            value = object()  # not even a valid value: certainly not the stored one
        if value != kept[name] and not refine_api.echoes_masked(name, proposed[name], current.refine):
            raise ApiError(400, "refine_read_only", f"refine.{name} cannot be changed over the API")
    merged = {**proposed, **{name: kept[name] for name in REFINE_EXEC_FIELDS}}
    return refine_api.reset_foreign_model(current.refine.provider, merged)


CALENDAR_EDITABLE = ("label", "self_emails", "enabled")
CALENDAR_LABEL_MAX = 200


def _calendar_edits(current: config.Settings, proposed: Any) -> list[dict[str, Any]]:
    """``calendars`` for a settings save: only ``label``, ``self_emails`` and ``enabled`` of existing
    calendars may change. Which calendars exist (and their ids, which name their keychain entries)
    changes only through ``/v1/calendars``: one missing from the body is kept (a page loaded before it
    was added), an unknown id is refused, and so is any other key (a ``url`` would put the secret link
    in the settings file). Errors never repeat a value."""
    kept = [c.model_dump(mode="json") for c in current.calendars]
    if proposed is None:
        return kept
    if not isinstance(proposed, list) or not all(isinstance(c, dict) for c in proposed):
        raise ApiError(400, "bad_request", "calendars must be a list of objects")
    for entry in proposed:
        extra = sorted(str(k) for k in entry if k not in ("id", *CALENDAR_EDITABLE))
        if extra:
            raise ApiError(
                400,
                "calendar_field_read_only",
                f"only {', '.join(CALENDAR_EDITABLE)} of a calendar can be changed here (not: "
                f"{', '.join(extra)}); a secret link is stored with `pleed calendar add` or "
                "POST /v1/calendars",
            )
    if any(isinstance(c.get("label"), str) and len(c["label"]) > CALENDAR_LABEL_MAX for c in proposed):
        raise ApiError(400, "bad_request", f"a calendar label is at most {CALENDAR_LABEL_MAX} characters")
    edits = {c.get("id"): c for c in proposed}
    unknown = sorted(str(i) for i in edits if i not in {c["id"] for c in kept})
    if unknown:
        raise ApiError(
            400, "calendars_managed", f"add calendars through /v1/calendars (unknown: {', '.join(unknown)})"
        )
    return [
        {**c, **{k: v for k, v in edits.get(c["id"], {}).items() if k in CALENDAR_EDITABLE}} for c in kept
    ]


# ---- app -------------------------------------------------------------------------------


def create_app(
    store: SessionStore,
    settings_provider: SettingsProvider | Any = config,
    queue: JobQueue | None = None,
    *,
    clock: Callable[[], int] = lambda: int(time.time() * 1000),
    pairing: auth.PairingManager | None = None,
    engines_provider: Callable[[], list[Any]] = lambda: [],
    chrome_extension_id: str | None = None,
    calendar_transport: Any = None,
    engine_tester: Callable[[str], dict[str, Any]] = engine_sample.run_in_child,
    revealer: Callable[[Path], None] = reveal.reveal,
    doctor_provider: Callable[[str], list[dict[str, Any]]] = _run_doctor,
    refine_provider: Callable[[config.Refine], Any] | None = None,
    build_log: extension_builds.BuildLog | None = None,
    extension_bundle: Path | None = None,
) -> Starlette:
    """``clock`` is the server clock in epoch ms (stamps every store write); ``pairing`` shares
    its state with the CLI through files under the config directory; ``calendar_transport`` is an
    ``httpx`` transport for calendar feeds (tests). ``engine_tester`` runs the speech sample through an
    engine (default: in a child process), ``revealer`` shows a file in the file manager,
    ``doctor_provider`` answers the doctor checks in a language, ``refine_provider`` makes the AI provider
    «Check» runs its sample through (tests replace all four). ``build_log``
    remembers the extension build each paired browser reports, ``extension_bundle`` is the bundled extension
    whose build ids the config reply carries (defaults: next to the pairing files, the package's own)."""
    pin_page_types()
    pairing = pairing or auth.PairingManager(clock=lambda: clock() / 1000)
    build_log = build_log or extension_builds.BuildLog(pairing.dir)
    engine_test_lock = threading.Lock()
    refine_tester = refine_api.RefineTester(refine_provider)
    # None: the known ids (unpacked and store); a string (tests): only that one, "" for none.
    chrome_ids = pleed.CHROME_EXTENSION_IDS if chrome_extension_id is None else (chrome_extension_id,)

    async def health(request: Request) -> Response:
        return JSONResponse({"ok": True, "version": pleed.__version__, "protocol": pleed.PROTOCOL_VERSION})

    async def pair(request: Request) -> Response:
        body = await read_json(request, SETTINGS_LIMIT)
        code = body.get("code") if isinstance(body, dict) else None
        if not isinstance(code, str):
            raise ApiError(400, "bad_request", 'body must be {"code": "<6 digits>"}')
        if pairing.locked():
            raise ApiError(429, "too_many_attempts")
        token = await run_in_threadpool(pairing.redeem, code)
        if token is None:
            if pairing.locked():
                raise ApiError(429, "too_many_attempts")
            raise ApiError(400, "invalid_code")
        return JSONResponse({"token": token})

    async def new_ui_token(request: Request) -> Response:
        """A settings-page token (1 hour) for the extension: the popup opens the page with it, so the
        extension's permanent token never lands in a URL (browser history, sync)."""
        presented = auth.bearer_token(request.headers.get("authorization")) or ""
        if pairing.token_kind(presented) != "extension":
            raise ApiError(403, "extension_token_required")
        token = await run_in_threadpool(pairing.new_ui_token)
        return JSONResponse({"token": token, "expires_in": auth.UI_TOKEN_TTL_S})

    def remember_build(request: Request) -> None:
        """The extension names its build (``?build=…&browser=…``, additive): remembered per paired browser
        for ``pleed doctor``. Missing or malformed: unknown, never an error."""
        build = request.query_params.get("build")
        if build is None:
            return
        presented = auth.bearer_token(request.headers.get("authorization")) or ""
        if pairing.token_kind(presented) != "extension":
            return
        try:
            build_log.record(
                extension_builds.token_key(presented), build, request.query_params.get("browser"), clock()
            )
        except OSError as exc:  # a config reply must not fail over a diagnostic
            log.warning("could not remember the extension build: %s", exc)

    async def extension_config(request: Request) -> Response:
        settings = await run_in_threadpool(settings_provider.load)
        await run_in_threadpool(remember_build, request)
        bundled = await run_in_threadpool(extension_builds.bundled, extension_bundle)
        platforms = {name: {"enabled": p.enabled, "start": p.start} for name, p in settings.platforms.items()}
        return JSONResponse(
            {
                "protocol": pleed.PROTOCOL_VERSION,
                "platforms": platforms,
                # The page core refuses to record a meeting whose title or code contains one of these.
                "exclude": list(settings.recording.exclude),
                # The extension build carried per target: the popup warns when its own differs.
                "bundled_builds": bundled,
            }
        )

    async def post_events(request: Request) -> Response:
        sid = request.path_params["sid"]
        events = await read_json(request, EVENTS_LIMIT)
        if not isinstance(events, list):
            raise ApiError(400, "bad_request", "body must be a JSON array of events")
        batch_id = request.query_params.get("batch")
        await run_in_threadpool(lambda: store.append_events(sid, events, now_ms=clock(), batch_id=batch_id))
        return JSONResponse({"ok": True, "accepted": len(events)})

    async def put_chunk(request: Request) -> Response:
        sid, stream = request.path_params["sid"], request.path_params["stream"]
        seq = _int_param(request.path_params["seq"], "seq")
        t = _int_param(request.query_params.get("t"), "t")
        data = await read_body(request, CHUNK_LIMIT)
        stored = await run_in_threadpool(lambda: store.put_chunk(sid, stream, seq, t, data, now_ms=clock()))
        return JSONResponse({"duplicate": not stored})

    async def list_sessions(request: Request) -> Response:
        raw = request.query_params.get("limit")
        limit = DEFAULT_SESSIONS_LIMIT if raw is None else _int_param(raw, "limit", minimum=1)

        def rows() -> list[dict[str, Any]]:
            # ``speakers``, ``coverage`` and ``attribution`` come from the transcript (None without one).
            found = []
            for info in store.list(min(limit, MAX_SESSIONS_LIMIT)):
                session_dir = store.root / info.id
                extra = summary.EMPTY if info.excluded else summary.summary(session_dir)
                # ``retryable``: «Process again» would be accepted (``queue.retry`` refuses otherwise).
                retryable = retry_problem(info, session_dir) is None
                # ``refinable``: «Improve again» and «Revert» would be accepted (``queue.refine_again``).
                refinable = refine_problem(info, session_dir) is None
                found.append(
                    {**info.model_dump(mode="json"), **extra, "retryable": retryable, "refinable": refinable}
                )
            return found

        return JSONResponse(await run_in_threadpool(rows))

    async def retry(request: Request) -> Response:
        if queue is None:
            raise ApiError(503, "no_queue")
        await run_in_threadpool(queue.retry, request.path_params["sid"])
        return JSONResponse({"ok": True})

    async def status(request: Request) -> Response:
        sessions = await run_in_threadpool(store.list, 10**9)
        counts = Counter("excluded" if s.excluded else s.state for s in sessions)
        return JSONResponse(
            {
                "version": pleed.__version__,
                "protocol": pleed.PROTOCOL_VERSION,
                "sessions": dict(counts),
                "hook_failures": sum(1 for s in sessions if s.hook_errors),
                "paired_browsers": await run_in_threadpool(pairing.extension_token_count),
            }
        )

    async def reveal_output(request: Request) -> Response:
        """Body ``{path?}``: show one of the session's output files in the file manager (default: the
        first). Only a path listed in the session's ``outputs`` is accepted (403 ``not_an_output``)."""
        sid = request.path_params["sid"]
        body = await read_optional_json(request, SETTINGS_LIMIT, {})
        wanted = body.get("path") if isinstance(body, dict) else None
        if wanted is not None and not isinstance(wanted, str):
            raise ApiError(400, "bad_request", 'body must be {"path": "<one of the session outputs>"}')
        info = await run_in_threadpool(store.get, sid)
        if wanted is None:
            if not info.outputs:
                raise ApiError(404, "no_outputs")
            wanted = info.outputs[0]
        if wanted not in info.outputs:  # exact match: no normalising a path into a list entry
            raise ApiError(403, "not_an_output")
        target = Path(wanted)
        if not await run_in_threadpool(target.is_file):
            raise ApiError(404, "missing_file")
        try:
            await run_in_threadpool(revealer, target)
        except reveal.RevealError as exc:
            raise ApiError(500, "reveal_failed", str(exc)) from None
        return JSONResponse({"ok": True})

    async def test_engine(request: Request) -> Response:
        """Runs the bundled speech sample through one engine: ``{engine, kind, ok, text?, seconds?,
        audio_seconds?, error_code?, error?, fix?}``. A cloud engine needs ``{"confirm": "<engine>"}``
        (409 ``confirm_required`` with the provider's name otherwise): a click must name who gets the
        audio. One test at a time (409 ``busy``)."""
        name = request.path_params["name"]
        resolved = engines.auto_engine() if name == "auto" else name
        cls = engines.registry.get(resolved)
        if cls is None:
            raise ApiError(404, "unknown_engine")
        info = cls.info
        if info.kind != "local":
            body = await read_optional_json(request, SETTINGS_LIMIT)
            if not isinstance(body, dict) or body.get("confirm") != resolved:
                raise ApiError(
                    409, "confirm_required", {"provider": info.provider or resolved, "engine": resolved}
                )

        def run() -> dict[str, Any] | None:
            # Taken and released by the thread that runs the test: the lock is held until the child
            # process has ended, even if the request is cancelled meanwhile.
            if not engine_test_lock.acquire(blocking=False):
                return None
            try:
                return engine_tester(resolved)
            finally:
                engine_test_lock.release()

        result = await run_in_threadpool(run)
        if result is None:
            raise ApiError(409, "busy")
        return JSONResponse({"engine": resolved, "kind": info.kind, **result})

    async def run_doctor(request: Request) -> Response:
        """The ``pleed doctor`` checks, worded in ``?lang=`` (en, ru): ``[{id, ok, warn, message,
        fix}]``. The daemon words them (``doctor_text``) so the page and the CLI never disagree."""
        return JSONResponse(await run_in_threadpool(doctor_provider, _page_language(request)))

    async def get_refine(request: Request) -> Response:
        """The AI-refine panel's data for the saved settings: ``{claude_path, codex_path, default_provider,
        models: {<provider>: {items: [{id, label, detail}], error}}, key_set, presets: [{id, label, url,
        local}], command, base_url, destination, audio_destination}``. ``destination`` (``{label, local,
        kind}``) is who receives a call's text, null when refine cannot run as saved;
        ``audio_destination`` (``{label}``) who receives the audio when the second engine is a cloud one.
        ``command`` and ``base_url`` are masked, the key is never read out (``key_set`` only). ``?lang=``
        (en, ru) words ``models.*.error``; ``?preset=`` also lists that server's models."""
        lang = _page_language(request)
        preset = request.query_params.get("preset")
        if preset is not None and preset not in config.REFINE_PRESETS:
            raise ApiError(400, "bad_parameter", f"preset must be one of {', '.join(config.REFINE_PRESETS)}")
        settings = await run_in_threadpool(settings_provider.load)
        return JSONResponse(await run_in_threadpool(refine_api.info, settings, lang, preset))

    async def test_refine(request: Request) -> Response:
        """«Check»: the built-in sample through the provider the page picked. Body ``{provider?, preset?,
        model?, effort?}`` on top of the saved settings; the command, address and program paths are always
        the saved ones (400 ``refine_read_only`` when the body names one). Answers ``{ok, seconds, lines:
        [{before, after}]}`` or ``{ok: false, error_code, error, fix, detail}`` (``?lang=`` words ``error``
        and ``fix``). One test at a time (409 ``busy``)."""
        lang = _page_language(request)
        body = await read_optional_json(request, SETTINGS_LIMIT, {})
        if not isinstance(body, dict):
            raise ApiError(400, "bad_request", "body must be a JSON object")
        for name in REFINE_EXEC_FIELDS:
            if name in body:
                raise ApiError(400, "refine_read_only", f"refine.{name} cannot be set here")
        unknown = sorted(str(k) for k in body if k not in refine_api.PAGE_TEST_FIELDS)
        if unknown:
            raise ApiError(400, "bad_request", f"only {', '.join(refine_api.PAGE_TEST_FIELDS)} can be given")
        saved = await run_in_threadpool(settings_provider.load)
        refine = refine_api.merge_page_fields(saved.refine, body)  # ValidationError -> 400
        result = await run_in_threadpool(refine_tester.run, refine, lang)
        if result is None:
            raise ApiError(409, "busy")
        return JSONResponse(result)

    async def glossary_suggestions(request: Request) -> Response:
        """``{pending, dismissed}``, each ``[{term, calls}]``: words the AI restored in two or more calls
        that are not in the glossary, split by whether ``glossary_dismissed`` holds them (the page
        accepts, dismisses or restores one in the draft and saves it with the settings)."""
        settings = await run_in_threadpool(settings_provider.load)

        def both() -> dict[str, list[dict[str, Any]]]:
            return {"pending": suggestions.pending(settings), "dismissed": suggestions.dismissed(settings)}

        return JSONResponse(await run_in_threadpool(both))

    async def session_edits(request: Request) -> Response:
        """``{status, provider, model, reason, items: [{speaker, start_ms, before, after, kind, terms}]}``:
        what the AI changed in the call. ``kind`` is ``changed``, ``added`` (nothing was heard before) or
        ``removed`` (nothing is left); ``terms`` the glossary terms in ``after`` that ``before`` lacks.
        404 ``no_transcript`` when the session has no readable transcript."""
        sid = request.path_params["sid"]
        await run_in_threadpool(store.get, sid)  # UnknownSession for a missing id
        settings = await run_in_threadpool(settings_provider.load)
        transcript = await run_in_threadpool(refine_api.read_transcript, store.session_dir(sid))
        if transcript is None:
            raise ApiError(404, "no_transcript")
        return JSONResponse(await run_in_threadpool(refine_api.edits, transcript, settings))

    async def refine_again(request: Request) -> Response:
        """Body ``{mode: "refine" | "revert"}``: improve the call again (answered parts are reused) or
        take the AI's changes back; the outputs and hooks are written again. 202 when queued, 409
        ``not_refinable`` (with the reason) when the session cannot be, 400 for any other mode."""
        body = await read_optional_json(request, SETTINGS_LIMIT)
        mode = body.get("mode") if isinstance(body, dict) else None
        if mode not in ("refine", "revert"):
            raise ApiError(400, "bad_request", 'body must be {"mode": "refine" | "revert"}')
        if queue is None:
            raise ApiError(503, "no_queue")
        try:
            await run_in_threadpool(queue.refine_again, request.path_params["sid"], mode)
        except NotRetryable as exc:
            raise ApiError(409, "not_refinable", str(exc)) from None
        return JSONResponse({"ok": True}, status_code=202)

    async def list_engines(request: Request) -> Response:
        return JSONResponse(await run_in_threadpool(engines_provider))

    async def get_settings(request: Request) -> Response:
        """``{settings, schema, readonly, config_path, revision}``; ``revision`` (also the ``ETag``) goes
        back as ``If-Match`` with a save."""
        settings = await run_in_threadpool(settings_provider.load)
        revision = settings_revision(settings)
        return JSONResponse(
            {
                "settings": public_settings(settings),
                "schema": config.Settings.model_json_schema(),
                "readonly": READONLY_SETTINGS,
                # Shown on the page (hooks are edited there), with the home folder as ``~``.
                "config_path": display_path(getattr(settings_provider, "path", config.path)()),
                "revision": revision,
            },
            headers={"ETag": f'"{revision}"'},
        )

    async def put_settings(request: Request) -> Response:
        """Saves the settings; answers them as saved, the new revision in ``ETag``. With ``If-Match``
        naming a revision that is no longer the stored one: 409 ``settings_changed``, nothing saved
        (they were changed elsewhere since the client read them). Without it the save overwrites."""
        body = await read_json(request, SETTINGS_LIMIT)
        if not isinstance(body, dict):
            raise ApiError(400, "bad_request", "body must be a JSON object")
        expected = _if_match(request)

        def save() -> config.Settings:
            # Load to save under the one settings write lock, shared with calendar add and remove:
            # a Save racing a Connect cannot drop the new calendar (or the Save).
            with config.WRITE_LOCK:
                current = settings_provider.load()
                if expected is not None and expected != settings_revision(current):
                    raise ApiError(
                        409, "settings_changed", "the settings were changed elsewhere since they were read"
                    )
                settings_provider.save(_settings_update(current, body))
                return settings_provider.load()  # as stored: the revision of what the next read sees

        updated = await run_in_threadpool(save)
        return JSONResponse(public_settings(updated), headers={"ETag": f'"{settings_revision(updated)}"'})

    async def list_calendars(request: Request) -> Response:
        """``[{id, label, self_emails, enabled, url_hint, last_sync}]``; ``url_hint`` is
        ``https://host/…`` (the secret address is never returned); ``last_sync`` is ``{at (epoch ms),
        ok, error, error_code, fix, event_count}`` or null before the first sync; ``error_code`` is
        stable (``FeedError.code``) for the page to translate, ``fix`` the English repair hint."""
        settings = await run_in_threadpool(settings_provider.load)
        return JSONResponse(
            await run_in_threadpool(lambda: [calendar.describe(c) for c in settings.calendars])
        )

    async def add_calendar(request: Request) -> Response:
        """Body ``{url, label?, self_emails?: [..], id?}``. The address is checked with one fetch (it
        must parse as iCalendar) and stored in the keychain; answers 201 with the calendar as listed.
        ``id`` of an existing calendar replaces its address. A feed that fails the check: 400
        ``{error: "bad_feed", detail, feed_error}`` (``feed_error``: the stable ``FeedError.code``, for the
        settings page to translate) and nothing is stored."""
        body = await read_json(request, SETTINGS_LIMIT)
        url = body.get("url") if isinstance(body, dict) else None
        if not isinstance(url, str) or not url.strip():
            raise ApiError(400, "bad_request", 'body must be {"url": "<secret iCal address>", ...}')
        label, emails, cid = body.get("label"), body.get("self_emails"), body.get("id")
        if label is not None and not isinstance(label, str):
            raise ApiError(400, "bad_request", "label must be a string")
        if emails is not None and not (isinstance(emails, list) and all(isinstance(e, str) for e in emails)):
            raise ApiError(400, "bad_request", "self_emails must be a list of strings")
        if cid is not None and not (isinstance(cid, str) and re.fullmatch(config.CALENDAR_ID_PATTERN, cid)):
            raise ApiError(400, "bad_request", "id must be 1-32 lowercase letters, digits or dashes")
        if label is not None and len(label) > CALENDAR_LABEL_MAX:
            raise ApiError(400, "bad_request", f"label is at most {CALENDAR_LABEL_MAX} characters")

        def run() -> dict[str, Any]:
            cal = calendar.add(
                settings_provider.load,
                settings_provider.save,
                url,
                label=label,
                self_emails=emails,
                calendar_id=cid,
                transport=calendar_transport,
            )
            return calendar.describe(cal)

        try:
            added = await run_in_threadpool(run)
        except calendar.FeedError as exc:
            raise ApiError(400, "bad_feed", str(exc), feed_error=exc.code) from None
        except calendar.CalendarError as exc:
            raise ApiError(409, "calendar_conflict", str(exc)) from None
        return JSONResponse(added, status_code=201)

    async def delete_calendar(request: Request) -> Response:
        """Removes the calendar, its keychain entry and its cache: ``{ok: true}``; 404 when unknown."""
        cid = request.path_params["cid"]

        def run() -> None:
            calendar.remove(settings_provider.load, settings_provider.save, cid)

        try:
            await run_in_threadpool(run)
        except calendar.CalendarError:
            raise ApiError(404, "unknown_calendar") from None
        return JSONResponse({"ok": True})

    async def test_calendar(request: Request) -> Response:
        """Syncs the calendar now: ``{ok, error, error_code, fix, at, event_count, next: [{title, start,
        end, has_call_link}]}`` (the next three timed events, ISO 8601 UTC); 404 when unknown. A failed
        fetch keeps the last good events: ``ok`` false, ``error`` says why, ``next`` from the cache."""
        cid = request.path_params["cid"]
        settings = await run_in_threadpool(settings_provider.load)
        try:
            cal = calendar.find(settings, cid)
        except calendar.CalendarError:
            raise ApiError(404, "unknown_calendar") from None
        cached = await run_in_threadpool(lambda: calendar.sync(cal, transport=calendar_transport))
        return JSONResponse(calendar.report(cal, cached))

    sessions = "/v1/sessions/{sid}"
    routes = [
        Route("/v1/health", health, methods=["GET"]),
        Route("/v1/pair", pair, methods=["POST"]),
        Route("/v1/extension-config", extension_config, methods=["GET"]),
        Route("/v1/ui-token", new_ui_token, methods=["POST"]),
        Route(f"{sessions}/events", post_events, methods=["POST"]),
        Route(f"{sessions}/streams/{{stream}}/chunks/{{seq}}", put_chunk, methods=["PUT"]),
        Route("/v1/sessions", list_sessions, methods=["GET"]),
        Route(f"{sessions}/retry", retry, methods=["POST"]),
        Route(f"{sessions}/reveal", reveal_output, methods=["POST"]),
        Route(f"{sessions}/edits", session_edits, methods=["GET"]),
        Route(f"{sessions}/refine", refine_again, methods=["POST"]),
        Route("/v1/status", status, methods=["GET"]),
        Route("/v1/engines", list_engines, methods=["GET"]),
        Route("/v1/engines/{name}/test", test_engine, methods=["POST"]),
        Route("/v1/doctor", run_doctor, methods=["GET"]),
        Route("/v1/refine", get_refine, methods=["GET"]),
        Route("/v1/refine/test", test_refine, methods=["POST"]),
        Route("/v1/glossary/suggestions", glossary_suggestions, methods=["GET"]),
        Route("/v1/settings", get_settings, methods=["GET"]),
        Route("/v1/settings", put_settings, methods=["PUT"]),
        Route("/v1/calendars", list_calendars, methods=["GET"]),
        Route("/v1/calendars", add_calendar, methods=["POST"]),
        Route("/v1/calendars/{cid}", delete_calendar, methods=["DELETE"]),
        Route("/v1/calendars/{cid}/test", test_calendar, methods=["POST"]),
        Mount("/ui", app=StaticFiles(directory=WEB_DIR, html=True), name="ui"),
    ]

    def on_api_error(request: Request, exc: ApiError) -> Response:
        return _error(exc.status, exc.code, exc.detail, **exc.extra)

    def on_protocol(request: Request, exc: ProtocolMismatch) -> Response:
        update = "daemon" if exc.got > exc.expected else "extension"
        return JSONResponse({"error": "protocol", "daemon": exc.expected, "update": update}, status_code=426)

    def on_validation(request: Request, exc: ValidationError) -> Response:
        detail = json.loads(exc.json(include_url=False, include_input=False, include_context=False))
        return _error(400, "invalid", detail)

    def on_value_error(request: Request, exc: ValueError) -> Response:
        return _error(400, "invalid", str(exc))

    def on_unknown_session(request: Request, exc: UnknownSession) -> Response:
        return _error(409, "unknown_session")

    def on_corrupt(request: Request, exc: CorruptSession) -> Response:
        return _error(500, "corrupt_session")

    return Starlette(
        routes=routes,
        middleware=[
            Middleware(GuardMiddleware, pairing=pairing, chrome_extension_ids=chrome_ids),
        ],
        exception_handlers={
            ApiError: on_api_error,
            ProtocolMismatch: on_protocol,
            ValidationError: on_validation,
            ValueError: on_value_error,
            UnknownSession: on_unknown_session,
            CorruptSession: on_corrupt,
        },
    )
