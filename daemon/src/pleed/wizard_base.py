"""Shared pieces of the setup wizard: the data it works with, the ``System`` seam, the recommendation
and model catalogue, the progress file, and the ``Context`` / ``Step`` the steps are built on.

``wizard`` runs the steps (``wizard_steps``); ``wizard_system`` is the real ``System``.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Protocol

import pleed
from pleed import _fs, config, paths
from pleed.browsers import Browser
from pleed.doctor import Check
from pleed.engines.catalog import MODELS, ModelInfo
from pleed.install_method import InstallPlan
from pleed.model import Transcript
from pleed.wizard_text import Texts
from pleed.wizard_ui import UI, Choice, DownloadProgress

STEPS = (
    "welcome",
    "system",
    "transcription",
    "language",
    "outputs",
    "recording",
    "calendar",
    "service",
    "extension",
    "summary",
)
EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_INTERRUPTED = 0, 1, 2, 130
PROGRESS_FILE = "setup.json"
SMALL_RAM_BYTES = 12 * 1024**3  # below it a CPU machine gets the small model
LOW_DISK_BYTES = 4 * 1024**3
# Express never starts a model download unless the model plus this much stays free: the Hugging Face
# client only warns about space, and a disk filled to zero breaks other programs (and leaves a partial
# blob in the cache).
DOWNLOAD_HEADROOM_BYTES = 512 * 1024**2
DEFAULT_FILENAME = config.OutputSettings.model_fields["filename"].default
DEFAULT_FORMATS = ("markdown", "json")
FORMAT_LABELS = {
    "markdown": "Markdown (.md)",
    "json": "JSON (.json)",
    "srt": "SRT (.srt)",
    "vtt": "WebVTT (.vtt)",
    "txt": "Text (.txt)",
}
# Who receives the audio of a cloud engine (shown in the privacy note); the engine name otherwise.
CLOUD_PROVIDERS = {
    "openai": "OpenAI",
    "groq": "Groq",
    "deepgram": "Deepgram",
    "elevenlabs": "ElevenLabs",
}
# The order setup lists engines in (local first, then cloud); an engine not named sorts after these, by name.
ENGINE_ORDER = ("mlx-whisper", "faster-whisper", "gigaam", "openai", "groq", "deepgram", "elevenlabs")
PLATFORM_LABELS = {"meet": "Google Meet", "telemost": "Yandex Telemost", "discord": "Discord", "zoom": "Zoom"}
# Platforms the bundled extension records today; the others keep their settings and are marked «soon».
SUPPORTED_PLATFORMS = frozenset({"meet", "telemost", "discord", "zoom"})
TRANSCRIPT_LANGUAGES = (
    ("en", "English"),
    ("ru", "Русский"),
    ("uk", "Українська"),
    ("de", "Deutsch"),
    ("es", "Español"),
    ("fr", "Français"),
)
LANGUAGE_CODE = re.compile(r"^[a-z]{2,3}$")
_SAMPLE_STARTED = datetime(2026, 12, 4, 10, 30)

Outcome = Literal["ok", "warn", "skipped", "failed"]
Mode = Literal["fresh", "keep", "review", "continue"]


class SetupError(Exception):
    """A step could not do its work. The message (and ``fix``) are shown to the user as they are.
    ``fatal``: the wizard cannot go on past it (an unreadable settings file it must not overwrite).
    ``suggest``: the preselected way on (``retry``, or ``change`` when trying again cannot help)."""

    def __init__(self, message: str, fix: str = "", *, fatal: bool = False, suggest: str = "retry") -> None:
        super().__init__(message)
        self.fix = fix
        self.fatal = fatal
        self.suggest = suggest


class Quit(Exception):
    pass


@dataclass(frozen=True)
class Machine:
    os_name: str
    os_version: str
    arch: str
    platform: str  # ``engines.current_platform()`` tag, e.g. ``darwin-arm64``
    python: str
    ram_bytes: int | None
    nvidia: bool
    free_disk: int


@dataclass(frozen=True)
class EngineStatus:
    available: bool
    reason: str
    cached: bool | None  # None: the engine has no local model


@dataclass(frozen=True)
class Existing:
    config_exists: bool
    service: str  # running | stopped | not_installed | unsupported | error
    paired: int
    progress: dict[str, Any] | None

    @property
    def installed(self) -> bool:
        return self.config_exists or self.service in ("running", "stopped") or self.paired > 0


@dataclass(frozen=True)
class Recommendation:
    engine: str
    model: str
    reason: str  # a text key
    options: dict[str, Any] = field(default_factory=dict)  # extra engine options (CUDA device)


# The model catalog lives with the engines (the settings page lists it too).


# Sizes faster-whisper turns into repo ids itself (``faster_whisper.utils._MODELS``, 1.1): valid as
# ``model`` though only some are in the list above.
FASTER_WHISPER_SIZES = frozenset(
    {
        "tiny",
        "tiny.en",
        "base",
        "base.en",
        "small",
        "small.en",
        "medium",
        "medium.en",
        "large-v1",
        "large-v2",
        "large-v3",
        "large",
        "distil-large-v2",
        "distil-medium.en",
        "distil-small.en",
        "distil-large-v3",
        "distil-large-v3.5",
        "large-v3-turbo",
        "turbo",
    }
)


@dataclass
class Options:
    """What the command line fixed in advance; None means «ask» (or, non-interactive or express, «keep or
    recommend»). ``express``: the plain ``pleed setup``, which takes the current settings, else the
    recommendation, without a question and leaves only the browser pairing to the person; False is the
    full wizard of ``pleed setup --custom``."""

    interactive: bool = True
    express: bool = False
    yes: bool = False
    lang: str | None = None
    engine: str | None = None
    model: str | None = None
    output_dir: str | None = None
    formats: list[str] | None = None
    service: bool = True
    extension: bool = True
    calendar_url: str | None = None


class System(Protocol):
    """Everything the wizard does to the machine. ``wizard_system.RealSystem`` is the real one."""

    def machine(self) -> Machine: ...
    def port_check(self, port: int) -> Check: ...
    def existing(self) -> Existing: ...
    def read_settings(self) -> config.Settings: ...
    def update_settings(self, change: Callable[[config.Settings], None]) -> config.Settings: ...
    def load_progress(self) -> dict[str, Any] | None: ...
    def save_progress(self, data: dict[str, Any]) -> None: ...
    def engine_status(self, name: str, options: dict[str, Any]) -> EngineStatus: ...
    def prepare_engine(self, name: str, options: dict[str, Any], progress: DownloadProgress) -> None: ...
    def verify_engine(self, name: str, options: dict[str, Any]) -> None: ...
    def install_plan(self, engine: str) -> InstallPlan | None: ...
    def run_install(
        self,
        plan: InstallPlan,
        emit: Callable[[str], None],
        on_interrupt: Callable[[int], bool] | None = None,
    ) -> int: ...
    def install_intact(self) -> bool: ...
    def engine_importable(self, engine: str) -> bool: ...
    def get_secret(self, name: str) -> str | None: ...
    def set_secret(self, name: str, value: str) -> None: ...
    def user_full_name(self) -> str: ...
    def ensure_dir(self, path: Path) -> None: ...
    def add_calendar(self, url: str) -> tuple[str, list[dict[str, Any]]]: ...
    def install_service(self) -> bool: ...
    def wait_for_daemon(self) -> dict[str, Any] | None: ...
    def daemon_health(self) -> dict[str, Any] | None: ...
    def detect_browsers(self) -> list[Browser]: ...
    def default_browser(self) -> str | None: ...
    def refresh_extensions(self, lang: str) -> list[str]: ...
    def open_extension(self, browser: Browser, lang: str) -> list[str]: ...
    # No browser recognised: the steps for each family (``chromium``, ``firefox``), extension copied.
    def generic_extension_steps(self, lang: str) -> list[tuple[str, list[str]]]: ...
    def new_pairing_code(self) -> str: ...
    def paired_count(self) -> int: ...
    def extension_installed(self, browser: Browser) -> bool | None: ...
    def doctor(self, lang: str = "en") -> list[Check]: ...
    def open_settings(self) -> bool: ...  # False: no screen to open a browser on (an SSH session)
    def log(self, message: str) -> None: ...
    def cancel_download(self) -> None: ...
    def clock(self) -> float: ...
    def sleep(self, seconds: float) -> None: ...


# ---- pure helpers ------------------------------------------------------------------------------


def recommend(machine: Machine) -> Recommendation:
    """The engine and model for this machine: MLX on Apple silicon, CUDA with an NVIDIA GPU, else the
    CPU with a model that fits the memory (unknown memory counts as little)."""
    if machine.platform == "darwin-arm64":
        return Recommendation("mlx-whisper", "mlx-community/whisper-large-v3-turbo", "rec.apple")
    if machine.nvidia:
        return Recommendation("faster-whisper", "large-v3-turbo", "rec.nvidia", {"device": "cuda"})
    if machine.ram_bytes is not None and machine.ram_bytes >= SMALL_RAM_BYTES:
        return Recommendation("faster-whisper", "medium", "rec.cpu_medium")
    return Recommendation("faster-whisper", "small", "rec.cpu_small")


def default_model(engine: str, machine: Machine) -> str | None:
    rec = recommend(machine)
    if engine == rec.engine:
        return rec.model
    catalog = MODELS.get(engine)
    if not catalog:
        return None
    if engine == "faster-whisper":  # chosen on a Mac: the CPU rule
        small = machine.ram_bytes is None or machine.ram_bytes < SMALL_RAM_BYTES
        return "small" if small else "medium"
    return next(m.value for m in catalog if m.label.endswith("turbo"))


def chain_with_first(chain: Sequence[str], choice: str, auto_means: str) -> list[str]:
    """``choice`` first, then the rest of ``chain`` without anything that means the same engine."""

    def resolved(name: str) -> str:
        return auto_means if name == "auto" else name

    kept = [n for n in chain if resolved(n) != resolved(choice)]
    return [choice, *dict.fromkeys(kept)]


def resolve_model(engine: str, text: str) -> str | None:
    """The ``model`` option for what a person typed: a label from the list (``whisper-large-v3-turbo``),
    a size (``large-v3-turbo``), a list value, a repo id (``org/name``) or a folder. None when the
    engine has a list and the text is none of these. Engines without a list take any text."""
    text = text.strip()
    catalog = MODELS.get(engine)
    if not catalog:
        return text or None
    lowered = text.lower()
    for info in catalog:
        if lowered in (info.value.lower(), info.label.lower()):
            return info.value
    for info in catalog:
        if info.label.lower() == f"whisper-{lowered}":
            return info.value
    if "/" in text or "\\" in text or text.startswith((".", "~")) or Path(text).is_absolute():
        return text  # a repo id or a folder: the engine reports it if it does not exist
    if engine == "faster-whisper" and lowered in FASTER_WHISPER_SIZES:
        return lowered
    return None


def model_labels(engine: str) -> list[str]:
    return [info.label for info in MODELS.get(engine, ())]


INTERRUPT_POLL_S = 0.2


def interruptible(work: Callable[[], Any], on_interrupt: Callable[[], None]) -> Any:
    """Run ``work`` in a worker thread while this thread waits in short joins, so Ctrl-C lands within
    ``INTERRUPT_POLL_S`` even when ``work`` blocks (a download waits for its own worker threads). On
    Ctrl-C ``on_interrupt`` asks the work to stop and the interrupt goes on at once; the worker is a
    daemon thread, so it never holds the process open."""
    outcome: dict[str, Any] = {}

    def target() -> None:
        try:
            outcome["value"] = work()
        except BaseException as exc:  # handed to the waiting thread
            outcome["error"] = exc

    worker = threading.Thread(target=target, name="pleed-setup-work", daemon=True)
    worker.start()
    try:
        while worker.is_alive():
            worker.join(INTERRUPT_POLL_S)
    except KeyboardInterrupt:
        on_interrupt()
        raise
    if "error" in outcome:
        raise outcome["error"]
    return outcome.get("value")


def one_line(error: BaseException | str, width: int) -> str:
    """The first meaningful line of an error, cut to ``width`` characters (the rest goes to the log)."""
    text = str(error)
    line = next((part.strip() for part in text.splitlines() if part.strip()), "")
    if not line:
        line = type(error).__name__ if isinstance(error, BaseException) else ""
    width = max(width, 20)
    return line if len(line) <= width else line[: width - 1].rstrip() + "…"


def catalog_model(engine: str, model: str | None) -> ModelInfo | None:
    return next((m for m in MODELS.get(engine, ()) if m.value == model), None)


def size_text(size_mb: int, t: Texts) -> str:
    if size_mb < 1000:
        return t("size.mb", n=size_mb)
    number = f"{size_mb / 1000:.1f}"
    return t("size.gb", n=number.replace(".", t("size.decimal")))


def sample_transcript(title: str) -> Transcript:
    return Transcript(
        session_id="meet-20261204T103000-abcd",
        platform="meet",
        title=title,
        meeting_code="abc-defg-hij",
        started_at=int(_SAMPLE_STARTED.timestamp() * 1000),
    )


def normal_dir(text: str) -> str:
    """A folder as the settings want it: ``~/...`` and absolute paths as typed, a relative one absolute."""
    text = text.strip()
    if text.startswith("~") or Path(text).is_absolute():
        return text
    return str(Path(text).resolve())


def home_short(folder: str) -> str:
    """``/Users/sam/pleed/transcripts`` -> ``~/pleed/transcripts`` (for showing only)."""
    try:
        rest = Path(folder).expanduser().relative_to(Path.home())
    except ValueError:
        return folder
    return "~" if str(rest) == "." else f"~/{rest.as_posix()}"


def when_text(iso: str) -> str:
    try:
        moment = datetime.fromisoformat(iso)
    except ValueError:
        return iso
    if len(iso) == 10:  # an all-day event
        return moment.strftime("%Y-%m-%d")
    return moment.astimezone().strftime("%Y-%m-%d %H:%M")


# ---- progress file -----------------------------------------------------------------------------


def _progress_path() -> Path:
    return paths.config_dir() / PROGRESS_FILE


def read_progress() -> dict[str, Any] | None:
    """Which steps the last run finished; None when there was none (or the file is unreadable)."""
    try:
        data = json.loads(_progress_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_progress(data: dict[str, Any]) -> None:
    target = _progress_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".setup-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        _fs.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# ---- the run -----------------------------------------------------------------------------------


@dataclass
class Context:
    system: System
    ui: UI
    opt: Options
    t: Texts
    machine: Machine
    rec: Recommendation
    existing: Existing
    settings: config.Settings
    mode: Mode | None = None
    progress: dict[str, Any] = field(default_factory=dict)
    finished_before: frozenset[str] = frozenset()
    results: dict[str, Outcome] = field(default_factory=dict)
    ask_again: set[str] = field(default_factory=set)  # «answer differently» after a failure
    rejected_keys: set[str] = field(default_factory=set)
    unavailable: set[str] = field(default_factory=set)  # engines that failed to run or install this run

    def quiet(self, step_id: str) -> bool:
        """Answer this step's questions without asking: non-interactive, express, «keep», or already done."""
        if step_id in self.ask_again:
            return False
        if not self.opt.interactive or self.opt.express or self.mode == "keep":
            return True
        return self.mode == "continue" and step_id in self.finished_before

    @property
    def preserving(self) -> bool:
        """No person answers the questions (express or non-interactive): quiet answers must keep every
        value the settings hold, even an empty output list or an engine name this version lacks."""
        return self.opt.express or not self.opt.interactive

    def choose(self, prompt: str, choices: Sequence[Choice], default: str) -> str:
        """A numbered menu whose input line says, in the wizard's language, to type a number."""
        return self.ui.choose(prompt, choices, default, self.t("menu.type_number"))

    def update(self, change: Callable[[config.Settings], None]) -> None:
        self.settings = self.system.update_settings(change)

    def mark_done(self, step_id: str) -> None:
        if self.mode in (None, "keep"):
            return  # nothing chosen yet, or a repair run: the record of the last full run stands
        completed = self.progress.setdefault("completed", [])
        if step_id not in completed:
            completed.append(step_id)
        self.progress["version"] = pleed.__version__
        self.system.save_progress(self.progress)

    def auto_means(self) -> str:
        return self.rec.engine


class Step:
    id = ""
    has_questions = False

    def ask(self, ctx: Context) -> dict[str, Any]:
        return {}

    def act(self, ctx: Context, answers: dict[str, Any]) -> Outcome:
        raise NotImplementedError


@dataclass(frozen=True)
class Phase:
    """What the screen shows as one numbered step: a title (a text key; None: no header) over one or
    more steps, with an optional dim lead line under the header."""

    title: str | None
    steps: list[Step]
    lead: str | None = None
