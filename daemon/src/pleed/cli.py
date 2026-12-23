"""The ``pleed`` command line: run the daemon, set it up, and look after it."""

from __future__ import annotations

# First, before any third-party import: an install that lacks a package pleed now needs prints one
# line with its reinstall command instead of a traceback (see ``pleed.deps``).
from pleed import deps

deps.install_startup_hook()

import contextlib
import getpass
import logging
import os
import shutil
import sys
import threading
import time
import webbrowser
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Annotated, Any

import numpy as np
import typer
import uvicorn
from rich.console import Console

import pleed
from pleed import (
    calendar,
    client,
    config,
    doctor,
    engines,
    hooks,
    paths,
    retention,
    secrets,
    service,
    watchdog,
    wizard,
)
from pleed.cli_calendar import calendar_app
from pleed.cli_common import JsonOpt, YesOpt, _emit, _fail, _load_settings, _prompt_key, _when
from pleed.cli_extension import extension_app
from pleed.cli_i18n import LANGUAGES, pick_language
from pleed.cli_refine import glossary_app, refine_app
from pleed.model import Transcript
from pleed.queue import (
    REFINE_GRACE_S,
    JobQueue,
    NotRetryable,
    RunResult,
    finish_refine,
    has_audio,
    pending_mode,
    refine_runner,
    subprocess_runner,
)
from pleed.refine.providers import KEY_PREFIX, known_key_hosts
from pleed.server import auth
from pleed.server.app import create_app
from pleed.service.windows import record_daemon, watch_stop_event
from pleed.store import REFINE_PARTIAL, REFINE_PENDING, SessionStore, UnknownSession
from pleed.wizard_system import RealSystem
from pleed.wizard_text import Texts
from pleed.wizard_ui import RichUI

log = logging.getLogger("pleed")


def _utf8_output() -> None:
    """Windows: output that goes to a pipe or a file (``pleed doctor > out.txt``, a script, a scheduled
    task) is in the ANSI code page, which has no ✓ or Cyrillic outside a Russian system, and the first
    such character ended the command with a traceback. Write UTF-8 there instead; a real console is
    already Unicode (Python writes it through the wide-character console API)."""
    if sys.platform != "win32":
        return
    for stream in (sys.stdout, sys.stderr):
        encoding = (getattr(stream, "encoding", None) or "").lower().replace("-", "")
        if stream is not None and encoding != "utf8" and hasattr(stream, "reconfigure"):
            with contextlib.suppress(Exception):
                stream.reconfigure(encoding="utf-8", errors="replace")


class _App(typer.Typer):
    """The root command. A package missing inside a command (a lazy import, such as the calendar
    libraries) prints the same one line as at startup: typer's own exception display would otherwise show
    its traceback before ``deps``' hook is reached."""

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        _utf8_output()
        try:
            return super().__call__(*args, **kwargs)
        except ImportError as error:
            message = deps.startup_message(error)
            if message is None:
                raise
            print(message, file=sys.stderr)
            raise SystemExit(1) from None


app = _App(
    name="pleed",
    help="Per-participant call transcription: a local daemon fed by a browser extension.",
    no_args_is_help=True,
    add_completion=False,
)
engines_app = typer.Typer(name="engines", help="Speech-to-text engines.", no_args_is_help=True)
app.add_typer(engines_app)
hooks_app = typer.Typer(
    name="hooks", help="Webhook and run-command after a transcript.", no_args_is_help=True
)
app.add_typer(hooks_app)
app.add_typer(calendar_app)
app.add_typer(refine_app)
app.add_typer(glossary_app)
app.add_typer(extension_app)


SWEEP_INTERVAL_S = 3600.0
HOST = "127.0.0.1"


# ---- output helpers --------------------------------------------------------------------


def _store() -> SessionStore:
    return SessionStore()


class _Progress:
    """Prints ``Engine.prepare`` progress: a live percentage on a terminal, a line per 10 % otherwise."""

    def __init__(self) -> None:
        self._tty = sys.stdout.isatty()
        self._last = -1
        self._open = False

    def __call__(self, done: int | None, total: int | None, message: str) -> None:
        if not total:
            self._finish()
            typer.echo(message)
            return
        percent = min(100, (done or 0) * 100 // total)
        if percent == self._last or (not self._tty and percent % 10 and percent != 100):
            return
        self._last = percent
        line = f"{message}: {percent:3d}%  ({(done or 0) / 1e6:.0f} of {total / 1e6:.0f} MB)"
        if self._tty:
            typer.echo(f"\r{line}", nl=False)
            self._open = True
        else:
            typer.echo(line)

    def _finish(self) -> None:
        if self._open:
            typer.echo("")
            self._open = False

    def done(self) -> None:
        self._finish()


# ---- serve -----------------------------------------------------------------------------


def _start_sweeper(store: SessionStore, interval_s: float = SWEEP_INTERVAL_S) -> Callable[[], None]:
    """Run the retention sweep now and then every ``interval_s``; returns a function that stops it."""
    stop = threading.Event()

    def loop() -> None:
        while True:
            try:
                swept = retention.sweep(store, config.load(), int(time.time() * 1000))
                if swept:
                    log.info("retention: removed the audio of %d session(s)", len(swept))
            except Exception:
                log.exception("retention sweep failed")
            if stop.wait(interval_s):
                return

    thread = threading.Thread(target=loop, name="pleed-retention", daemon=True)
    thread.start()

    def stop_sweeper() -> None:
        stop.set()
        thread.join(timeout=2)  # a daemon thread: a sweep still running must not hold up shutdown

    return stop_sweeper


def _engines_provider(initial: config.Settings) -> Callable[[], list[dict[str, Any]]]:
    """``/v1/engines`` data from the current settings; while the file is unreadable (mid-edit), from
    the last settings that loaded, instead of failing the request."""
    last_good = initial

    def provider() -> list[dict[str, Any]]:
        nonlocal last_good
        try:
            last_good = config.load()
        except Exception as exc:
            log.warning("settings unreadable, listing engines from the last good ones: %s", exc)
        return engines.describe_all(last_good)

    return provider


class _Server(uvicorn.Server):
    """uvicorn re-raises the signal that stopped it once it has shut down, which kills the process
    before any code after ``run()``; so cleanup runs inside the signal capture instead."""

    def __init__(
        self,
        server_config: uvicorn.Config,
        on_exit: Callable[[], None],
        on_started: Callable[[], None] = lambda: None,
    ) -> None:
        super().__init__(server_config)
        self._on_exit = on_exit
        self._on_started = on_started

    async def startup(self, sockets: list | None = None) -> None:
        await super().startup(sockets)
        if self.started:  # listening: this is the one daemon of the port (a failed bind exits)
            self._on_started()

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        with super().capture_signals():
            try:
                yield
            finally:
                self._on_exit()


def _log_to_file(log_file: Path) -> None:
    """Send stdout and stderr (the logs, uvicorn's and tracebacks) to ``log_file``, appended: the
    Windows service runs without a console, where both are None."""
    log_file.parent.mkdir(parents=True, exist_ok=True)
    stream = log_file.open("a", encoding="utf-8", errors="replace", buffering=1)
    sys.stdout = stream
    sys.stderr = stream


@app.command()
def serve(
    log_file: Annotated[
        Path | None, typer.Option("--log-file", hidden=True, help="Append all output to this file.")
    ] = None,
    home: Annotated[str | None, typer.Option("--home", hidden=True, help="Use this PLEED_HOME.")] = None,
) -> None:
    """Run the daemon in the foreground: HTTP server, processing queue, hourly retention sweep,
    calendar sync every 10 minutes, and a watch for recordings whose audio stops arriving."""
    # Both are for the Windows service, which has no environment of its own to carry them.
    if home:
        os.environ["PLEED_HOME"] = home
    if log_file is not None:
        _log_to_file(log_file)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        settings = config.load()
    except Exception as exc:
        log.error("invalid settings in %s: %s", config.path(), exc)
        raise typer.Exit(1) from None
    store = _store()
    queue = JobQueue(store)
    web = create_app(store, config, queue, engines_provider=_engines_provider(settings))
    server_config = uvicorn.Config(
        web,
        host=HOST,
        port=settings.server.port,
        log_level="info",
        access_log=False,
        lifespan="off",
        server_header=False,
        use_colors=False,
    )
    stopped = threading.Lock()
    forget_pid: list[Callable[[], None]] = []
    stop_sweeper: Callable[[], None] = lambda: None  # noqa: E731 - replaced once the sweeper runs
    stop_calendars: Callable[[], None] = lambda: None  # noqa: E731 - replaced once the refresher runs
    stop_watchdog: Callable[[], None] = lambda: None  # noqa: E731 - replaced once the watchdog runs

    def shutdown() -> None:
        if not stopped.acquire(blocking=False):  # runs once: signal path and the finally below
            return
        stop_sweeper()
        stop_calendars()
        stop_watchdog()
        queue.stop()
        log.info("queue stopped")
        for forget in forget_pid:
            forget()

    def started() -> None:
        # Windows: the service manager ends this very process when a stop request is not answered.
        # Written once the port is ours, so a second daemon of the same home never takes the place
        # of the first in the file, and a daemon whose stop event was taken is still found.
        forget_pid.append(record_daemon())

    server = _Server(server_config, shutdown, started)
    queue.start()
    stop_sweeper = _start_sweeper(store)
    stop_calendars = calendar.start_refresher(config.load).stop
    stop_watchdog = watchdog.start(store, _alert_language)

    def stop_requested() -> None:  # Windows: the service manager's stop event (there is no SIGTERM)
        log.info("stop requested")
        server.should_exit = True

    stop_watch = watch_stop_event(stop_requested)
    log.info("pleed %s serving on http://%s:%d", pleed.__version__, HOST, settings.server.port)
    try:
        server.run()
    finally:
        shutdown()
        stop_watch()


# ---- setup and pairing -----------------------------------------------------------------


def _engine_rows() -> list[dict[str, Any]]:
    return engines.describe_all(_load_settings())


def _wizard_system() -> wizard.System:
    """The machine as the wizard sees it (replaced in tests)."""
    return RealSystem()


def _formats(given: str | None) -> list[str] | None:
    if given is None:
        return None
    wanted = [part.strip().lower() for part in given.split(",") if part.strip()]
    unknown = [w for w in wanted if w not in config.OUTPUT_TYPES]
    if unknown or not wanted:
        raise _fail(
            f"unknown format {', '.join(unknown) or '(none given)'}; use: {', '.join(config.OUTPUT_TYPES)}"
        )
    return list(dict.fromkeys(wanted))


def _output_dir(given: str | None) -> str | None:
    if given is None:
        return None
    if not given.strip():
        raise _fail("--output-dir is empty")
    given = given.strip()
    return given if given.startswith("~") or Path(given).is_absolute() else str(Path(given).resolve())


@app.command()
def setup(
    custom: Annotated[
        bool,
        typer.Option(
            "--custom",
            help="Ask every question: the full ten-step wizard (engine and model, language and your "
            "name, folder, file names and formats, recording per platform, calendar, service, "
            "browsers). For when you want to choose here rather than on the settings page.",
        ),
    ] = False,
    non_interactive: Annotated[
        bool,
        typer.Option(
            "--non-interactive",
            help="Ask nothing: use the flags below, else the current settings, else the recommendation "
            "for this machine. Never sends a test request to a cloud engine; without --no-extension it "
            "waits up to 10 minutes for the extension to pair. Exit code 1 when a step failed.",
        ),
    ] = False,
    yes: Annotated[
        bool,
        typer.Option(
            "--yes",
            "-y",
            help="With --custom: download the model and install the service without asking (the "
            "choices are still asked). A plain `pleed setup` never asks these.",
        ),
    ] = False,
    lang: Annotated[
        str | None,
        typer.Option(
            "--lang", help="Language of the wizard: en or ru (default: settings, then system locale)."
        ),
    ] = None,
    engine: Annotated[
        str | None,
        typer.Option(
            help="Engine: auto, "
            + ", ".join(n for n in engines.registry if n != "fake")
            + "; skips the question."
        ),
    ] = None,
    model: Annotated[
        str | None,
        typer.Option(
            help="Model of the engine: a size (small, medium, large-v3-turbo), a repo id or a folder."
        ),
    ] = None,
    output_dir: Annotated[
        str | None, typer.Option("--output-dir", help="Folder for transcripts; skips the question.")
    ] = None,
    formats: Annotated[
        str | None,
        typer.Option(help="Comma-separated output formats: " + ",".join(config.OUTPUT_TYPES) + "."),
    ] = None,
    no_service: Annotated[
        bool, typer.Option("--no-service", help="Do not install the background service.")
    ] = False,
    no_extension: Annotated[
        bool, typer.Option("--no-extension", help="Do not install the browser extension or pair it.")
    ] = False,
    calendar_url_stdin: Annotated[
        bool,
        typer.Option(
            "--calendar-url-stdin",
            help="Read a calendar's secret iCal address from standard input (it is a secret: never "
            "an argument). From a terminal it is asked without echo; piped in, it implies "
            "--non-interactive (the pipe is used up).",
        ),
    ] = False,
) -> None:
    """Set pleed up: the recommended engine and model, the background service, the browser extension.

    Asks nothing: you only type the pairing code it shows into the extension. It takes the
    recommendation for this machine (language auto, transcripts in ~/pleed/transcripts as
    Markdown and JSON, «ask» before recording, no calendar), downloads the model, installs the
    service, and at the end opens the settings page, where all of these are changed.
    --custom asks every question instead. Needs a terminal; scripts use --non-interactive.

    Run it again any time: it keeps your settings, keys and sessions, fills in only what is
    missing, and repairs the rest.
    """
    if custom and non_interactive:
        raise _fail("--custom asks every question: leave out --non-interactive")
    if lang is not None and lang not in LANGUAGES:
        raise _fail(f"--lang must be one of: {', '.join(LANGUAGES)}")
    if engine is not None and engine != "auto" and (engine not in engines.registry or engine == "fake"):
        names = ["auto", *(n for n in engines.registry if n != "fake")]
        raise _fail(f"unknown engine {engine!r}; choose one of: {', '.join(names)}")
    options = wizard.Options(
        interactive=not non_interactive,
        yes=yes,
        lang=lang,
        engine=engine,
        model=model,
        output_dir=_output_dir(output_dir),
        formats=_formats(formats),
        service=not no_service,
        extension=not no_extension,
    )
    if calendar_url_stdin:
        if _stdin_is_tty():  # typed: never echoed
            texts = Texts(lang or pick_language(_ui_language_setting()))
            options.calendar_url = getpass.getpass(f"{texts('calendar.url_q')}: ").strip()
        else:  # piped: nothing is left to answer questions with
            options.calendar_url = sys.stdin.readline().strip()
            options.interactive = False
        if not options.calendar_url:
            raise _fail("no calendar address on standard input; nothing was changed")
    options.express = options.interactive and not custom
    if options.express and not _is_terminal():
        # Express asks nothing, so without this check a script or an agent would download a model,
        # install a login agent, open a browser tab on someone's screen and wait 10 minutes.
        typer.echo(
            "pleed: `pleed setup` runs in a terminal; for scripts use `pleed setup --non-interactive` "
            "(see --help). Nothing was changed.",
            err=True,
        )
        raise typer.Exit(wizard.EXIT_USAGE)
    code = wizard.run(_wizard_system(), RichUI(Console(highlight=False)), options)
    if code == wizard.EXIT_INTERRUPTED and _threads_left():
        # Ctrl-C during a download: huggingface_hub's worker pool would hold the process until the
        # file is done (concurrent.futures joins it at exit). Settings and progress are saved, the
        # partial files stay in the cache, so the next run resumes.
        sys.stdout.flush()
        sys.stderr.flush()
        _hard_exit(code)
    raise typer.Exit(code)


def _threads_left() -> bool:
    """Work still running in other threads after setup stopped. Daemon threads count too: the pool
    huggingface_hub downloads with is joined at interpreter exit whatever its daemon flag."""
    current = threading.current_thread()
    return any(t is not current and t.is_alive() for t in threading.enumerate())


_hard_exit = os._exit


def _is_terminal() -> bool:
    """Both standard input and output are a terminal: a person runs this."""
    try:
        return _stdin_is_tty() and sys.stdout.isatty()
    except (AttributeError, ValueError):  # replaced or closed
        return False


def _stdin_is_tty() -> bool:
    try:
        return sys.stdin.isatty()
    except (AttributeError, ValueError):  # replaced or closed
        return False


@app.command()
def pair(as_json: JsonOpt = False) -> None:
    """Print a one-time code (valid 10 minutes) to pair a browser extension."""
    code = auth.PairingManager().new_code()
    if as_json:
        _emit({"code": code, "expires_in": auth.CODE_TTL_S})
    else:
        typer.echo(code)
        typer.echo("Enter it in the extension popup within 10 minutes.", err=True)


# ---- status, sessions, settings ---------------------------------------------------------


def _service_state() -> str:
    try:
        return service.get_manager().status()
    except NotImplementedError:
        return "unsupported"
    except Exception as exc:
        return f"error: {exc}"


@app.command()
def status(as_json: JsonOpt = False) -> None:
    """Is the daemon running, how many sessions are in which state."""
    health = client.health()
    info: dict[str, Any] = {
        "service": _service_state(),
        "daemon": health is not None,
        "paired_browsers": auth.PairingManager().extension_token_count(),
    }
    if health is not None:
        try:
            remote = client.call("GET", "/v1/status", token=auth.ui_token())
            info |= {
                "version": remote["version"],
                "protocol": remote["protocol"],
                "sessions": remote["sessions"],
                "hook_failures": remote.get("hook_failures", 0),
            }
        except (OSError, ValueError, client.DaemonError, KeyError, TypeError) as exc:
            info["error"] = str(exc)
    if as_json:
        _emit(info)
    else:
        typer.echo(f"service: {info['service']}")
        if health is None:
            typer.echo(f"daemon: not reachable on 127.0.0.1:{client.configured_port()} (run `pleed doctor`)")
        else:
            typer.echo(
                f"daemon: running, version {info.get('version', '?')}, protocol {info.get('protocol', '?')}"
            )
            counts = info.get("sessions") or {}
            typer.echo("sessions: " + (", ".join(f"{n} {s}" for s, n in sorted(counts.items())) or "none"))
            if info.get("hook_failures"):
                typer.echo(
                    f"hook failures: {info['hook_failures']} session(s); details: "
                    "`pleed sessions --json`, redo with `pleed retry <id>`"
                )
        typer.echo(f"paired browsers: {info['paired_browsers']}")
    if health is None:
        raise typer.Exit(1)


@app.command()
def sessions(
    limit: Annotated[int, typer.Option(min=1, help="How many, newest first.")] = 20,
    as_json: JsonOpt = False,
) -> None:
    """List recorded sessions, newest first."""
    found = _store().list(limit)
    if as_json:
        _emit([s.model_dump(mode="json") for s in found])
        return
    if not found:
        typer.echo("No sessions yet.")
    for s in found:
        failed = ", ".join(sorted({e.hook for e in s.hook_errors}))
        note = f"  [hook failed: {failed}]" if failed else ""
        state = "excluded" if s.excluded else s.state
        typer.echo(f"{s.id}  {state:<10} {_when(s.created_at)}  {s.platform}  {s.title}{note}")


def _lookup(store: SessionStore, sid: str) -> str:
    try:
        return store.get(sid).state
    except UnknownSession:
        raise _fail(f"no session {sid!r} (see `pleed sessions`)") from None
    except ValueError as exc:
        raise _fail(str(exc)) from None


def _requeue(store: SessionStore, sid: str) -> str:
    """Queue a failed or done session again: through the daemon when it runs (its queue owns the
    jobs), straight in the store otherwise. Returns where."""
    if client.health() is not None:
        try:
            client.call("POST", f"/v1/sessions/{sid}/retry", token=auth.ui_token())
        except client.DaemonError as exc:
            detail = exc.body.get("detail") if isinstance(exc.body, dict) else None
            raise _fail(str(detail or exc.body)) from None
        except (
            OSError,
            ValueError,
        ) as exc:  # the daemon died between the check and the call, or spoke nonsense
            raise _fail(f"the daemon stopped answering ({exc}); check `pleed doctor` and try again") from None
        return "daemon"
    try:
        JobQueue(store).retry(sid)  # no daemon: nothing else owns a processing session
    except NotRetryable as exc:
        raise _fail(str(exc)) from None
    return "store"


@app.command()
def retry(sid: str, as_json: JsonOpt = False) -> None:
    """Queue a failed (or done) session for processing again."""
    store = _store()
    _lookup(store, sid)
    where = _requeue(store, sid)
    note = "queued" if where == "daemon" else "queued; it runs when the daemon starts"
    if as_json:
        _emit({"session": sid, "state": "queued"})
    else:
        typer.echo(f"{sid}: {note}")


def _refine_inline(store: SessionStore, sid: str) -> RunResult:
    """The refine lane's work, here: the pass, or the recognised text when it fails (never ``failed``
    for refine alone). The session shows its refine phase meanwhile."""
    store.set_state(sid, "processing", expect="processing", phase="refine")
    session_dir = store.session_dir(sid)
    settings = config.load().refine
    mode, reason = pending_mode(session_dir, settings.enabled)
    return finish_refine(
        session_dir,
        mode,
        reason,
        runner=refine_runner,
        pipeline=subprocess_runner,
        timeout=settings.timeout_s + REFINE_GRACE_S,
    )


def _run_inline(store: SessionStore, sid: str, state: str) -> dict[str, Any]:
    """Process one session in this process, marking it like the queue does."""
    if not store.set_state(sid, "processing", expect=state):
        raise _fail(f"session {sid} changed state meanwhile")
    try:
        result = subprocess_runner(store.session_dir(sid))  # kills its pipeline when interrupted
        if result.ok and result.refine_pending:
            result = _refine_inline(store, sid)
    except BaseException as exc:
        # Never leave the session stuck in `processing`: it stays retryable.
        error = "interrupted" if isinstance(exc, KeyboardInterrupt) else f"{type(exc).__name__}: {exc}"
        store.set_state(sid, "failed", expect="processing", error=error)
        raise
    if result.ok:
        store.set_state(
            sid,
            "done",
            expect="processing",
            error=None,
            outputs=result.outputs,
            hook_errors=result.hook_errors,  # [] clears the errors of an earlier run
            excluded=result.excluded,
            refine=result.refine,
            done_at=int(time.time() * 1000),
        )
    else:
        store.set_state(sid, "failed", expect="processing", error=result.error)
    return {
        "session": sid,
        "state": "done" if result.ok else "failed",
        "outputs": result.outputs,
        "error": result.error,
        "hook_errors": result.hook_errors,
        "excluded": result.excluded,
    }


@app.command()
def process(sid: str, as_json: JsonOpt = False) -> None:
    """Transcribe a session again from its audio, even when it is done.

    Runs through the daemon's queue when the daemon is up, otherwise right here.
    """
    store = _store()
    state = _lookup(store, sid)
    if state in ("recording", "processing"):
        raise _fail(f"session {sid} is {state}; try again when it has finished")
    session_dir = store.session_dir(sid)
    if not has_audio(session_dir):
        raise _fail(
            f"session {sid} has no audio any more (retention removed it), so it cannot be transcribed "
            f"again. `pleed retry {sid}` only redoes the outputs of a run that failed writing them."
        )
    # A stale marker would make the pipeline reuse the old transcript instead of transcribing; the old
    # transcript's refine progress does not belong to the new one.
    for name in ("outputs.failed", hooks.HOOKS_FAILED, REFINE_PENDING, REFINE_PARTIAL):
        (session_dir / name).unlink(missing_ok=True)
    if state in ("failed", "done"):
        where = _requeue(store, sid)
        state = "queued"
    else:
        where = "daemon" if client.health() is not None else "store"
    if where == "daemon":
        outcome: dict[str, Any] = {"session": sid, "state": "queued", "outputs": [], "error": None}
    else:
        if not as_json:
            typer.echo(f"{sid}: processing here, this can take a while...", err=True)
        outcome = _run_inline(store, sid, state)
    if as_json:
        _emit(outcome)
    elif outcome["state"] == "queued":
        typer.echo(f"{sid}: queued")
    elif outcome["error"]:
        typer.echo(f"{sid}: failed: {outcome['error']}", err=True)
    elif outcome.get("excluded"):
        typer.echo(f"{sid}: excluded (on the exclude list): audio deleted, nothing written")
    else:
        typer.echo(f"{sid}: done")
        for path in outcome["outputs"]:
            typer.echo(f"  {path}")
        for failure in outcome.get("hook_errors", []):
            typer.echo(f"  hook failed: {failure['hook']}: {failure['error']}", err=True)
    if outcome["state"] == "failed":
        raise typer.Exit(1)


@app.command()
def rebuild(
    out: Annotated[Path, typer.Option("--out", help="Folder for the new transcripts.", file_okay=False)],
    sids: Annotated[list[str] | None, typer.Argument(help="Session ids (see `pleed sessions`).")] = None,
    every: Annotated[bool, typer.Option("--all", help="Every finished session that has audio.")] = False,
    as_json: JsonOpt = False,
) -> None:
    """Transcribe finished calls again with the current version, into a separate folder.

    The session, its transcript and the files it wrote stay as they are; no hook runs and AI refine is
    not applied. To replace a call's own files, use `pleed process`.
    """
    store = _store()
    if bool(sids) == every:
        raise _fail("name the sessions, or use --all")
    busy = ("recording", "processing")
    if every:
        wanted = [s.id for s in store.list(1_000_000) if s.state not in busy]
        wanted = [sid for sid in wanted if has_audio(store.session_dir(sid))]
    else:
        wanted = list(dict.fromkeys(sids or []))
        for sid in wanted:
            if (state := _lookup(store, sid)) in busy:
                raise _fail(f"session {sid} is {state}; try again when it has finished")
            if not has_audio(store.session_dir(sid)):
                raise _fail(f"session {sid} has no audio any more (retention removed it)")
    from pleed.pipeline.rebuild import rebuild as rebuild_session  # heavy: only when it is used

    settings = _load_settings()
    results: list[dict[str, Any]] = []
    for sid in wanted:
        row: dict[str, Any] = {"session": sid, "outputs": [], "coverage": None, "error": None}
        results.append(row)
        if not as_json:
            typer.echo(f"{sid}: transcribing, this can take a while...", err=True)
        try:
            transcript, written = rebuild_session(store.session_dir(sid), settings, out)
        except Exception as exc:  # one bad session must not stop the others
            row["error"] = str(exc) or type(exc).__name__
            if not as_json:
                typer.echo(f"{sid}: failed: {row['error']}", err=True)
            continue
        row["outputs"], row["coverage"] = [str(p) for p in written], transcript.coverage
        if not as_json:
            typer.echo(f"{sid}: done")
            for path in written:
                typer.echo(f"  {path}")
    if as_json:
        _emit(results)
    if any(row["error"] for row in results):
        raise typer.Exit(1)


@hooks_app.command("test")
def hooks_test(
    session: Annotated[
        str | None, typer.Option("--session", help="Session to send (default: the newest done one).")
    ] = None,
) -> None:
    """Run the webhook and the run-command against a finished session, as a real run would.

    The session itself is not changed; the webhook receives a real ``transcript.ready`` payload.
    """
    settings = _load_settings()
    cfg = settings.hooks
    if not (cfg.webhook_url or cfg.run_command):
        raise _fail(
            "no hooks configured: set hooks.webhook_url or hooks.run_command in " + str(config.path())
        )
    store = _store()
    if session is None:
        done = [s for s in store.list(10**9) if s.state == "done"]
        if not done:
            raise _fail("no finished session to test with yet")
        info = done[0]
    else:
        _lookup(store, session)
        info = store.get(session)
        if info.state != "done":
            raise _fail(f"session {info.id} is {info.state}: pick a done one")
    try:
        stored = (store.session_dir(info.id) / "transcript.json").read_text(encoding="utf-8")
        transcript = Transcript.model_validate_json(stored)
    except (OSError, ValueError) as exc:
        raise _fail(f"session {info.id} has no readable transcript.json: {exc}") from None
    typer.echo(f"session: {info.id}")
    results = hooks.run_all(transcript, [Path(p) for p in info.outputs], settings)
    for r in results:
        typer.echo(f"{r.hook}: ok ({r.detail})" if r.ok else f"{r.hook}: FAILED ({r.error})")
    if not all(r.ok for r in results):
        raise typer.Exit(1)


@app.command(name="settings")
def settings_page(
    no_open: Annotated[bool, typer.Option("--no-open", help="Only print the address.")] = False,
) -> None:
    """Open the settings page in the browser."""
    if client.health() is None:
        typer.echo(
            "The daemon is not running: the page will not load until it is (`pleed doctor`).", err=True
        )
    url = client.settings_url()
    typer.echo(url)
    if not no_open:
        webbrowser.open(url)


# ---- engines ---------------------------------------------------------------------------


@engines_app.command("list")
def engines_list(as_json: JsonOpt = False) -> None:
    """Engines, whether each can run here, and which the settings use."""
    rows = _engine_rows()
    if as_json:
        _emit(rows)
        return
    for row in rows:
        marks = [m for m, on in (("in use", row["in_chain"]), ("auto", row["auto"])) if on]
        cached = {True: ", model downloaded", False: ", model not downloaded"}.get(row["model_cached"], "")
        state = "available" if row["available"] else f"not available: {row['reason']}"
        typer.echo(
            f"{row['name']:<16} {row['kind']:<6} {state}{cached}"
            + (f"  [{', '.join(marks)}]" if marks else "")
        )


@engines_app.command("test")
def engines_test(name: str) -> None:
    """Prepare an engine (downloading its model) and run it on a second of silence."""
    settings = _load_settings()
    resolved = engines.auto_engine() if name == "auto" else name
    cls = engines.registry.get(resolved)
    if cls is None:
        raise _fail(f"unknown engine {name!r}; see `pleed engines list`")
    engine = cls(settings.transcription.options.get(resolved, {}))
    available, reason = engine.available()
    if not available:
        raise _fail(f"engine {resolved} is not available: {reason}")
    progress = _Progress()
    try:
        engine.prepare(progress)
        progress.done()
        if engine.info.kind == "local":  # a cloud engine would bill a call for silence
            started = time.monotonic()
            engine.transcribe(np.zeros(16_000, dtype=np.float32), getattr(engine, "test_language", None))
            typer.echo(f"{resolved}: ok ({time.monotonic() - started:.1f} s for one second of audio)")
        else:
            typer.echo(f"{resolved}: ok (key present; no audio sent)")
    except Exception as exc:
        progress.done()
        raise _fail(f"engine {resolved} failed: {exc}") from None


@engines_app.command("key")
def engines_key(name: str) -> None:
    """Store an engine's API key in the system keychain (asked with hidden input)."""
    resolved = engines.auto_engine() if name == "auto" else name
    cls = engines.registry.get(resolved)
    if cls is None:
        raise _fail(f"unknown engine {name!r}; see `pleed engines list`")
    key_name = cls.info.needs_key
    if key_name is None:
        raise _fail(f"engine {resolved} needs no key")
    _prompt_key(key_name, resolved)


# ---- doctor and uninstall ---------------------------------------------------------------


@app.command(name="doctor")
def doctor_command(as_json: JsonOpt = False) -> None:
    """Check the installation; each problem comes with the command that fixes it."""
    if as_json:  # JSON is for programs: English words, stable ids
        checks = doctor.run()
        _emit([c.to_dict() for c in checks])
    else:
        lang = pick_language(_ui_language_setting())
        checks = doctor.run(lang)
        for line in doctor.render(checks, lang):
            typer.echo(line)
    if not all(c.ok for c in checks):
        raise typer.Exit(1)


def _ui_language_setting() -> str:
    """``general.ui_language`` without creating or requiring a valid settings file (doctor reports that)."""
    if not config.path().exists():
        return "auto"
    try:
        return config.load().general.ui_language
    except Exception:
        return "auto"


def _alert_language() -> str:
    """The language of the daemon's own notifications. A background service often has no locale in its
    environment; then «auto» follows the language the calls are in."""
    setting = _ui_language_setting()
    if setting == "auto" and not any(os.environ.get(k) for k in ("LC_ALL", "LC_MESSAGES", "LANG")):
        with contextlib.suppress(Exception):
            if config.load().general.language.lower().startswith("ru"):
                return "ru"
    return pick_language(setting)


def _checked_for_removal(path: Path) -> Path:
    if path in (Path.home(), Path(path.anchor)):  # never a whole home or root, whatever the override says
        raise _fail(f"refusing to remove {path}")
    return path


def _remove_tree(path: Path, failures: list[str]) -> None:
    def on_error(function: Any, failed_path: str, exc_info: Any) -> None:
        failures.append(f"{failed_path}: {exc_info[1]}")

    if path.exists():
        shutil.rmtree(path, onerror=on_error)


@app.command()
def uninstall(
    keep_data: Annotated[
        bool, typer.Option("--keep-data", help="Keep settings, sessions and API keys.")
    ] = False,
    yes: YesOpt = False,
) -> None:
    """Remove the service and pairings, and (unless --keep-data) settings, sessions and API keys.

    Transcripts already written to your output folders are never touched.
    """
    doomed = (
        []
        if keep_data
        else [_checked_for_removal(paths.data_dir()), _checked_for_removal(paths.config_dir())]
    )
    if not yes:
        what = (
            "the service and all pairings"
            if keep_data
            else "the service, pairings, settings, sessions and keys"
        )
        typer.confirm(f"Remove {what}? Written transcripts are kept.", abort=True)
    try:
        service.get_manager().uninstall()
    except NotImplementedError:
        pass
    except service.ServiceError as exc:
        # The daemon may still be running on this data: delete nothing until the service is gone.
        raise _fail(
            f"could not remove the service ({exc}); nothing was deleted. Fix that and run it again."
        ) from None
    auth.PairingManager().revoke_all()
    if keep_data:
        typer.echo("Service and pairings removed; settings, sessions and keys kept.")
    else:
        failures: list[str] = []
        try:
            stored = config.load()
            calendar_ids = [c.id for c in stored.calendars]
            refine = stored.refine
        except Exception:  # unreadable settings: their keychain entries cannot be named
            calendar_ids, refine = [], config.Refine()
        key_names = [calendar.secret_name(cid) for cid in calendar_ids]
        key_names += [cls.info.needs_key for cls in engines.registry.values() if cls.info.needs_key]
        # Refine keys of the preset servers and the saved address (a key for any other host cannot be
        # found: `pleed refine key --for <url> --delete` removes it).
        key_names += [f"{KEY_PREFIX}:{host}" for host in known_key_hosts(refine)]
        for key_name in key_names:
            try:
                secrets.delete(key_name)
            except Exception as exc:  # a keychain that refuses is reported, not hidden
                failures.append(f"keychain entry {key_name}: {exc}")
        for path in doomed:
            _remove_tree(path, failures)
        if failures:
            raise _fail("uninstall is incomplete, these could not be removed:\n  " + "\n  ".join(failures))
        typer.echo("Service, pairings, settings, sessions and keys removed.")
    typer.echo("Remove the program itself with the tool you installed it with (uv tool uninstall pleed).")
