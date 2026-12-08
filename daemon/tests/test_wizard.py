"""The setup wizard: scripted answers through the real renderer, with every system call replaced by a
fake (no network, no service manager, no browsers). Settings and the keychain are the real modules on
the temp home and the in-memory keyring from conftest."""

from __future__ import annotations

import _thread
import io
import re
import string
import sys
import threading
import time
import tomllib

import pytest
from rich.console import Console
from typer.testing import CliRunner

from pleed import browsers, cli, config, engines, paths, secrets, wizard, wizard_base, wizard_system
from pleed.doctor import Check
from pleed.install_method import InstallPlan
from pleed.wizard import EngineStatus, Existing, Machine, Options, SetupError
from pleed.wizard_text import TEXT
from pleed.wizard_ui import RichUI

HEALTHY = {"ok": True, "version": "0.1.0", "protocol": 1}
APPLE = Machine(
    os_name="macOS",
    os_version="26.1",
    arch="arm64",
    platform="darwin-arm64",
    python="3.12.8",
    ram_bytes=32 * 1024**3,
    nvidia=False,
    free_disk=200 * 1024**3,
)
CAL_URL = "https://calendar.example.test/ical/secret-token/basic.ics"


class FakeSystem:
    """Every seam of ``wizard.System``; settings, progress and secrets use the real temp-home files."""

    def __init__(self, machine: Machine = APPLE) -> None:
        self._machine = machine
        self.engines: dict[str, EngineStatus] = {
            "mlx-whisper": EngineStatus(True, "", False),
            "faster-whisper": EngineStatus(True, "", False),
            "gigaam": EngineStatus(True, "", False),
            "openai": EngineStatus(False, "no API key: run pleed engines key openai", None),
        }
        self.prepared: list[tuple[str, dict]] = []
        self.prepare_failures: list[Exception] = []
        self.verified: list[str] = []
        self.verify_error: Exception | None = None
        self.service_installs = 0
        self.service_error: Exception | None = None
        self.service_supported = True
        # "auto": the daemon answers once the service runs; or a fixed answer (None: down)
        self.health: dict | None | str = "auto"
        self.health_down_after: int | None = None  # daemon_health calls before it stops answering
        self.health_calls = 0
        self.plans: dict[str, InstallPlan] = {
            "mlx-whisper": InstallPlan("uv-tool", ["uv", "tool", "install", "--force", "pleed[mlx]"]),
            "faster-whisper": InstallPlan("uv-tool", ["uv", "tool", "install", "--force", "pleed[faster]"]),
        }
        self.install_runs: list[InstallPlan] = []
        self.install_rc = 0
        self.install_interrupts = 0  # Ctrl-C presses while the installer runs
        self.interrupt_answers: list[bool] = []  # what on_interrupt said to each
        self.intact = True  # whether pleed still runs after the install
        self.importable: dict[str, bool] = {}
        self.importable_after: dict[str, int] = {}  # engine -> check number from which it imports
        self.import_checks = 0
        self.default_browser_id: str | None = None
        self.interrupt_on_poll: int | None = None
        self.doctor_langs: list[str] = []
        self.doctor_interrupts = False
        self.browsers = [
            browsers.Browser("zen", "Zen", "firefox"),
            browsers.Browser("chrome", "Chrome", "chromium"),
        ]
        self.opened: list[str] = []
        self.codes: list[str] = []
        self.paired = 0
        self.installed_extensions: list[str] = []  # extension copies an earlier setup left behind
        self.installed_in: dict[str, bool | None] = {}  # browser id -> pleed found in its profile
        self.refreshes = 0
        self.pair_after_polls = 3
        self.polls = 0
        self.calendar_urls: list[str] = []
        self.calendar_error: Exception | None = None
        self.doctor_runs = 0
        self.dirs: list[str] = []
        self.now = 1000.0
        self.service_state = "not_installed"
        self.logged: list[str] = []
        self.generic_steps = 0  # times the steps for both browser families were printed
        self.screen = True  # whether the settings page can open in a browser here
        self.settings_opened = 0

    # machine and install state
    def machine(self) -> Machine:
        return self._machine

    def port_check(self, port: int) -> Check:
        return Check("port_owner", True, f"port {port} is free")

    def existing(self) -> Existing:
        return Existing(
            config_exists=config.path().exists(),
            service=self.service_state,
            paired=self.paired,
            progress=self.load_progress(),
        )

    def read_settings(self) -> config.Settings:
        return config.load() if config.path().exists() else config.Settings()

    def update_settings(self, change) -> config.Settings:
        settings = config.load()
        before = settings.model_dump()
        change(settings)
        checked = config.Settings.model_validate(settings.model_dump())
        if checked.model_dump() != before:  # like RealSystem: no change, no rewrite
            config.save(checked)
        return config.load()

    def load_progress(self) -> dict | None:
        return wizard.read_progress()

    def save_progress(self, data: dict) -> None:
        wizard.write_progress(data)

    # engines
    def engine_status(self, name: str, options: dict) -> EngineStatus:
        status = self.engines.get(name, EngineStatus(False, "unknown", None))
        if name == "openai":
            return EngineStatus(
                bool(secrets.get("openai")), "" if secrets.get("openai") else status.reason, None
            )
        return status

    def prepare_engine(self, name: str, options: dict, progress) -> None:
        if self.prepare_failures:
            raise self.prepare_failures.pop(0)
        progress(None, None, "checking the cache")
        progress(400_000_000, 1_600_000_000, "downloading")
        progress(1_600_000_000, 1_600_000_000, "downloading")
        self.prepared.append((name, dict(options)))
        self.engines[name] = EngineStatus(True, "", True)

    def verify_engine(self, name: str, options: dict) -> None:
        self.verified.append(name)
        if self.verify_error:
            raise self.verify_error

    def get_secret(self, name: str) -> str | None:
        return secrets.get(name)

    def set_secret(self, name: str, value: str) -> None:
        secrets.set(name, value)

    def user_full_name(self) -> str:
        return "Sam Sample"

    def ensure_dir(self, path) -> None:
        self.dirs.append(str(path))

    def add_calendar(self, url: str) -> tuple[str, list[dict]]:
        self.calendar_urls.append(url)
        if self.calendar_error:
            raise self.calendar_error
        settings = config.load()
        settings.calendars.append(config.CalendarSettings(id="work", label="Work"))
        config.save(settings)
        secrets.set("calendar:work", url)
        return "Work", [{"title": "Weekly sync", "start": "2026-12-07T03:00:00Z", "has_call_link": True}]

    # service
    def install_service(self) -> bool:
        if self.service_error:
            raise self.service_error
        if not self.service_supported:
            return False
        self.service_installs += 1
        self.service_state = "running"
        return True

    def _health(self) -> dict | None:
        if self.health != "auto":
            return self.health  # type: ignore[return-value]
        return HEALTHY if self.service_state == "running" else None

    def wait_for_daemon(self) -> dict | None:
        return self._health()

    def daemon_health(self) -> dict | None:
        self.health_calls += 1
        if self.health_down_after is not None and self.health_calls > self.health_down_after:
            return None
        return self._health()

    # engine installs
    def install_plan(self, engine: str) -> InstallPlan | None:
        return self.plans.get(engine)

    def run_install(self, plan: InstallPlan, emit, on_interrupt=None) -> int:
        self.install_runs.append(plan)
        emit("Resolved 42 packages")
        for count in range(1, self.install_interrupts + 1):
            stop = on_interrupt is None or on_interrupt(count)
            self.interrupt_answers.append(stop)
            if stop:
                raise KeyboardInterrupt
        engine = next(name for name, known in self.plans.items() if known == plan)
        if self.install_rc == 0:
            emit(f"Installed {engine}")
            self.importable[engine] = True
            self.engines[engine] = EngineStatus(True, "", False)
        else:
            emit("error: network unreachable")
        return self.install_rc

    def install_intact(self) -> bool:
        return self.intact

    def engine_importable(self, engine: str) -> bool:
        self.import_checks += 1
        after = self.importable_after.get(engine)
        if after is not None and self.import_checks >= after:
            return True
        return self.importable.get(engine, self.engines[engine].available)

    def default_browser(self) -> str | None:
        return self.default_browser_id

    # extension and pairing
    def detect_browsers(self) -> list[browsers.Browser]:
        return list(self.browsers)

    def open_extension(self, browser: browsers.Browser, lang: str) -> list[str]:
        self.opened.append(browser.id)
        return [f"pleed extension for {browser.name}", "1. Open the extensions page."]

    def generic_extension_steps(self, lang: str) -> list[tuple[str, list[str]]]:
        self.generic_steps += 1
        return [
            ("chromium", ["Open the Chrome Web Store."]),
            ("firefox", ["Open the signed Firefox download."]),
        ]

    def new_pairing_code(self) -> str:
        code = f"{482917 + len(self.codes)}"
        self.codes.append(code)
        return code

    def refresh_extensions(self, lang: str) -> list[str]:
        self.refreshes += 1
        return list(self.installed_extensions)

    def extension_installed(self, browser: browsers.Browser) -> bool | None:
        return self.installed_in.get(browser.id)

    def paired_count(self) -> int:
        self.polls += 1
        if self.interrupt_on_poll is not None and self.polls >= self.interrupt_on_poll:
            self.interrupt_on_poll = None
            raise KeyboardInterrupt
        if self.pair_after_polls and self.polls >= self.pair_after_polls:
            self.paired += 1
            self.pair_after_polls = 0
        return self.paired

    def doctor(self, lang: str = "en") -> list[Check]:
        self.doctor_runs += 1
        self.doctor_langs.append(lang)
        if self.doctor_interrupts:
            raise KeyboardInterrupt
        return [
            Check("daemon_reachable", True, "daemon answers on 127.0.0.1:47811"),
            Check(
                "paired_browsers",
                self.paired > 0,
                f"{self.paired} browser(s) paired",
                "run `pleed pair`",
            ),
        ]

    def open_settings(self) -> bool:
        if not self.screen:
            return False
        self.settings_opened += 1
        return True

    def log(self, message: str) -> None:
        self.logged.append(message)

    def cancel_download(self) -> None:
        pass

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def make_ui(script: list[str], *, width: int = 80) -> tuple[RichUI, Console]:
    console = Console(
        file=io.StringIO(), width=width, record=True, color_system=None, force_terminal=False, emoji=False
    )
    return RichUI(console, script=script), console


def run(system: FakeSystem, script: list[str], **opts) -> tuple[int, str, list[str]]:
    remaining = list(script)
    ui, console = make_ui(remaining)
    code = wizard.run(system, ui, Options(**{"lang": "en", **opts}))
    return code, console.export_text(), remaining


# Answers for a fresh Apple silicon machine, every recommended choice plus a name and a calendar.
HAPPY = [
    "",  # 1 welcome: press Enter
    "",  # 3 engine: recommended mlx-whisper
    "",  # 3 model: recommended whisper-large-v3-turbo
    "",  # 3 download now: yes
    "",  # 4 transcript language: auto
    "Alex Example",  # 4 own name
    "",  # 5 folder: default
    "",  # 5 filename template: default
    "",  # 5 formats: keep Markdown + JSON
    "",  # 6 recording: keep
    "google",  # 7 calendar provider
    CAL_URL,  # 7 secret link (hidden)
    "",  # 8 install the service: yes
    "",  # 9 browsers: the first one found
    "",  # 9 extension loaded: Enter
]


def test_wizard_happy_path_scripted():
    system = FakeSystem()
    code, out, remaining = run(system, HAPPY)
    assert code == 0, out
    assert remaining == []
    settings = config.load()
    assert settings.transcription.engines == ["auto"]  # «auto» already means mlx-whisper here
    assert settings.transcription.options["mlx-whisper"]["model"] == "mlx-community/whisper-large-v3-turbo"
    assert settings.general.own_name == "Alex Example"
    assert settings.general.language == "auto"
    assert sorted(o.type for o in settings.outputs) == ["json", "markdown"]
    assert {o.dir for o in settings.outputs} == {str(paths.default_output_dir())}
    assert all(p.start == "ask" and p.enabled for p in settings.platforms.values())
    assert [c.id for c in settings.calendars] == ["work"]
    # keychain holds the calendar link; the settings file and the screen never show it
    assert secrets.get("calendar:work") == CAL_URL
    assert CAL_URL not in config.path().read_text()
    assert "secret-token" not in out
    assert system.prepared == [("mlx-whisper", {"model": "mlx-community/whisper-large-v3-turbo"})]
    assert system.service_installs == 1
    assert system.opened == ["zen"]
    assert system.codes and system.paired == 1 and system.polls >= 3  # pairing awaited
    assert system.doctor_runs == 1
    for number in range(1, 11):
        assert f"Step {number}/10" in out
    assert "Apple silicon" in out
    assert "Paired" in out
    assert "pleed sessions" in out
    progress = wizard.read_progress()
    assert progress and progress["finished"] is True


def test_recording_step_marks_only_the_platforms_the_extension_cannot_record_yet_as_soon():
    code, out, _ = run(FakeSystem(), HAPPY)
    assert code == 0, out
    # the table's rows, not the one-line summary that follows it
    rows = {
        name: line
        for line in out.splitlines()
        for name in ("Google Meet", "Yandex Telemost", "Discord", "Zoom")
        if name in line and "·" not in line
    }
    assert set(rows) == {"Google Meet", "Yandex Telemost", "Discord", "Zoom"}
    assert "soon" not in rows["Google Meet"]
    assert "soon" not in rows["Yandex Telemost"]
    assert "soon" not in rows["Discord"]
    assert "soon" not in rows["Zoom"]
    assert frozenset({"meet", "telemost", "discord", "zoom"}) == wizard_base.SUPPORTED_PLATFORMS


def test_test_call_tip_names_every_platform_with_an_adapter():
    for name in ("Google Meet", "Telemost", "Discord", "Zoom"):
        assert name in TEXT["en"]["summary.tip_call"]
    for name in ("Google Meet", "Телемост", "Discord", "Zoom"):
        assert name in TEXT["ru"]["summary.tip_call"]


def test_wizard_shows_the_pairing_code_large_and_counts_down():
    system = FakeSystem()
    system.pair_after_polls = 70  # a minute passes before the extension pairs
    _, out, _ = run(system, HAPPY)
    assert "██" in out  # the big digits
    assert "482 917" in out
    assert "10:00" in out and "9:00" in out


def test_wizard_recovers_from_failed_download():
    system = FakeSystem()
    system.prepare_failures = [OSError("connection reset by peer")]
    script = HAPPY[:4] + ["", *HAPPY[4:]]  # the failure menu: Enter = try again
    code, out, remaining = run(system, script)
    assert code == 0, out
    assert remaining == []
    assert "connection reset by peer" in out
    assert "✗" in out
    assert len(system.prepared) == 1
    assert (
        config.load().transcription.options["mlx-whisper"]["model"] == "mlx-community/whisper-large-v3-turbo"
    )


def test_wizard_failed_download_skipped_leaves_settings_and_ends_in_doctor():
    """A clean machine where the model cannot download and no browser is installed: every failing step
    offers retry/skip, the run goes on and ends in doctor, nothing half-done is saved."""
    system = FakeSystem()
    system.prepare_failures = [OSError("no network")]
    system.browsers = []
    script = [
        "",  # welcome
        "",
        "",
        "",  # engine, model, download
        "skip",  # download failed: skip
        "",
        "",  # language, name (default: system full name)
        "",
        "",
        "",  # outputs
        "",  # recording
        "",  # calendar: skip
        "",  # service
        "skip",  # no browser found: skip
    ]
    code, out, remaining = run(system, script)
    assert remaining == []
    assert code == 1  # steps failed: a script can tell
    assert system.doctor_runs == 1
    settings = config.load()
    assert settings.transcription.engines == ["auto"]  # the failed engine choice was not saved
    assert settings.transcription.options == {}
    assert settings.general.own_name == "Sam Sample"
    assert "no network" in out
    assert "No supported browser" in out
    assert "pleed setup" in out  # how to finish later


def test_wizard_change_after_failure_picks_another_engine():
    system = FakeSystem()
    system.engines["mlx-whisper"] = EngineStatus(False, "mlx-whisper is not installed", None)
    del system.plans["mlx-whisper"]  # setup cannot install it here
    script = ["", "", "", "change", "faster-whisper", "", "", *HAPPY[4:]]
    code, out, remaining = run(system, script)
    assert code == 0, out
    assert remaining == []
    assert "mlx-whisper is not installed" in out
    assert config.load().transcription.engines[0] == "faster-whisper"


@pytest.mark.parametrize("mode", ["keep", "review"])
def test_wizard_rerun_keeps_settings(mode):
    settings = config.load()
    settings.general.own_name = "Kept Name"
    settings.general.language = "ru"
    settings.transcription.engines = ["faster-whisper", "openai"]
    settings.transcription.options = {"faster-whisper": {"model": "medium", "device": "cpu"}}
    settings.outputs = [config.OutputSettings(type="srt", dir="~/notes/calls", filename="{title} {date}")]
    settings.platforms["meet"].start = "always"
    settings.platforms["zoom"].enabled = False
    settings.hooks.webhook_url = "https://hooks.example.test/x"
    settings.calendars = [config.CalendarSettings(id="work", label="Work")]
    config.save(settings)
    raw = config.path().read_text()
    config.path().write_text(raw + '\n[extra]\nfuture_key = "kept"\n')
    before = config.load().model_dump()
    secrets.set("calendar:work", CAL_URL)
    secrets.set("openai", "sk-kept")
    session = paths.sessions_dir() / "meet-20261203T101530-k3x7"
    session.mkdir(parents=True)
    (session / "session.json").write_text("{}")
    wizard.write_progress({"completed": list(wizard.STEPS), "finished": True})

    system = FakeSystem()
    system.engines["faster-whisper"] = EngineStatus(True, "", True)
    system.paired = 1
    system.service_state = "running"
    # keep: welcome, keep (recommended), nothing else is asked; review: welcome, review, then Enter
    # through every question (current values preselected)
    script = ["", ""] if mode == "keep" else ["", "review", *[""] * 11]
    code, out, remaining = run(system, script)
    assert code == 0, out
    assert remaining == []
    assert config.load().model_dump() == before
    assert 'future_key = "kept"' in config.path().read_text()
    assert secrets.get("calendar:work") == CAL_URL
    assert secrets.get("openai") == "sk-kept"
    assert (session / "session.json").exists()
    assert system.service_installs == 1  # the upgrade re-registers the service with this version
    assert system.prepared == []  # the model is already there
    assert "Existing install" in out


def test_keep_mode_updates_the_extension_copies_an_earlier_setup_installed():
    wizard.write_progress({"completed": list(wizard.STEPS), "finished": True})
    system = FakeSystem()
    system.engines["mlx-whisper"] = EngineStatus(True, "", True)
    system.paired = 1
    system.service_state = "running"
    system.installed_extensions = ["/data/extension/chromium", "/data/extension/pleed.xpi"]
    code, out, remaining = run(system, ["", ""])
    assert code == 0, out
    assert system.refreshes == 1
    assert system.opened == []  # nothing is launched for an already paired browser
    flat = " ".join(out.split())
    assert "extension files updated" in flat
    assert "/data/extension/pleed.xpi" in flat


def test_express_rerun_reinstalls_and_pairs_when_the_browser_lost_pleed():
    wizard.write_progress({"completed": list(wizard.STEPS), "finished": True})
    system = FakeSystem()
    system.engines["mlx-whisper"] = EngineStatus(True, "", True)
    system.paired = 1  # the daemon still holds the old pairing
    system.default_browser_id = "zen"
    system.installed_in = {"zen": False}  # but Zen's profile no longer has pleed
    code, out, _, prompts = express(system, [])
    assert code == 0, out
    assert system.opened == ["zen"] and system.codes and system.paired == 2
    flat = " ".join(out.split())
    assert "pleed is not installed in Zen any more" in flat


def test_express_rerun_with_pleed_still_in_the_browser_only_refreshes():
    wizard.write_progress({"completed": list(wizard.STEPS), "finished": True})
    system = FakeSystem()
    system.engines["mlx-whisper"] = EngineStatus(True, "", True)
    system.paired = 1
    system.default_browser_id = "zen"
    system.installed_in = {"zen": True}
    code, out, _, _ = express(system, [])
    assert code == 0, out
    assert system.opened == [] and system.codes == [] and system.refreshes == 1


def test_keep_mode_names_the_engines_default_model_and_survives_brackets_in_the_folder():
    settings = config.load()
    settings.transcription.engines = ["mlx-whisper"]
    settings.transcription.options = {}
    settings.outputs = [config.OutputSettings(type="markdown", dir="~/notes[2026]", filename="{title}")]
    config.save(settings)
    wizard.write_progress({"completed": list(wizard.STEPS), "finished": True})
    system = FakeSystem()
    system.engines["mlx-whisper"] = EngineStatus(True, "", True)
    system.paired = 1
    system.service_state = "running"
    code, out, _ = run(system, ["", ""])
    assert code == 0, out
    assert "(mlx-whisper)" not in out  # not the engine's name twice
    assert "transcripts will use mlx-whisper (whisper-large-v3-turbo)" in out
    assert "~/notes[2026]" in out  # printed as it is, not eaten as markup


def test_wizard_continues_an_interrupted_run():
    system = FakeSystem()
    ui, console = make_ui(HAPPY[:5])  # stops while asking for the name
    assert wizard.run(system, ui, Options(lang="en")) == wizard.EXIT_INTERRUPTED
    out = console.export_text()
    assert "pleed setup" in out
    assert (
        config.load().transcription.options["mlx-whisper"]["model"] == "mlx-community/whisper-large-v3-turbo"
    )  # finished steps are saved
    progress = wizard.read_progress()
    assert progress["completed"] == ["welcome", "system", "transcription"]
    # the next run offers to continue; finished steps are not asked again
    script = ["", "", "", "Alex Example", *HAPPY[6:]]  # welcome, continue (recommended), then step 4 on
    code, out2, remaining = run(system, script)
    assert code == 0, out2
    assert remaining == []
    assert config.load().general.own_name == "Alex Example"
    assert len(system.prepared) == 1  # the model was not downloaded twice


def test_wizard_ctrl_c_mid_step_saves_nothing_of_that_step():
    system = FakeSystem()

    def interrupted(*args):
        raise KeyboardInterrupt

    system.prepare_engine = interrupted
    ui, console = make_ui(HAPPY[:4])
    assert wizard.run(system, ui, Options(lang="en")) == wizard.EXIT_INTERRUPTED
    assert config.load().transcription.engines == ["auto"]
    out = console.export_text()
    assert "Step 3/10" in out
    assert "pleed setup" in out


def test_wizard_lists_engines_in_a_fixed_order_whatever_the_registry_order(monkeypatch):
    """Local engines first, in the declared order, then the cloud ones; not the dict's insertion order."""
    shuffled = {n: engines.registry[n] for n in reversed(list(engines.registry))}  # last first
    monkeypatch.setattr(engines, "registry", shuffled)
    code, out, remaining = run(FakeSystem(), ["", "", "", "", *HAPPY[4:]])
    assert code == 0, out
    listed = re.findall(r"^\s*[›]?\s*\d\. (\S+)", out, re.MULTILINE)
    assert listed[:7] == [
        "mlx-whisper",
        "faster-whisper",
        "gigaam",
        "openai",
        "groq",
        "deepgram",
        "elevenlabs",
    ]


def test_wizard_says_what_gigaam_needs_before_using_it():
    code, out, remaining = run(FakeSystem(), ["", "gigaam", "", *HAPPY[4:]])
    assert code == 0, out
    text = " ".join(out.split())
    assert "gigaam on this computer · Russian only" in text  # in the list
    assert "set the spoken language to Russian to use it" in text
    assert "downloads PyTorch, several GB" in text
    assert "Sber's servers and are not hash-checked" in text
    assert config.load().transcription.engines[0] == "gigaam"


def test_wizard_notes_are_worded_in_russian_too():
    from pleed import wizard_text

    for code in ("russian_only", "heavy_install", "unverified_weights"):
        assert wizard_text._RU[f"engine.note.{code}"] != wizard_text._EN[f"engine.note.{code}"]
    assert "русский" in wizard_text._RU["engine.note.russian_only"]


def test_wizard_cloud_engine_key_goes_to_the_keychain_and_is_checked_only_after_yes():
    system = FakeSystem()
    script = ["", "openai", "y", "sk-secret-123", "", *HAPPY[4:]]  # engine, privacy yes, key, check: no
    code, out, remaining = run(system, script)
    assert code == 0, out
    assert remaining == []
    assert secrets.get("openai") == "sk-secret-123"
    assert "sk-secret-123" not in out
    assert "sk-secret-123" not in config.path().read_text()
    assert system.verified == []  # Enter means no: nothing was sent
    assert "OpenAI" in out
    assert config.load().transcription.engines[0] == "openai"

    secrets.delete("openai")
    config.path().unlink()  # a fresh machine again
    wizard.write_progress({})
    system = FakeSystem()
    script = ["", "openai", "y", "sk-other", "y", *HAPPY[4:]]
    code, out, remaining = run(system, script)
    assert system.verified == ["openai"]
    assert remaining == []


def test_wizard_rejected_cloud_key_offers_a_new_one():
    system = FakeSystem()
    system.verify_error = SetupError("openai: API key rejected")
    script = ["", "openai", "y", "sk-bad", "y", "change", "openai", "y", "", "sk-good", "n", *HAPPY[4:]]
    code, out, remaining = run(system, script)
    assert remaining == []
    assert "API key rejected" in out
    assert secrets.get("openai") == "sk-good"


def test_wizard_service_failure_and_unsupported_os():
    system = FakeSystem()
    system.service_error = SetupError("launchctl bootstrap failed: x", "see the log")
    # the service fails: skip; then the daemon is down, so pairing fails at once: skip
    script = [*HAPPY[:12], "", "skip", *HAPPY[13:], "skip"]
    code, out, remaining = run(system, script)
    assert remaining == []
    assert code == 1
    assert "launchctl bootstrap failed: x" in out
    assert system.codes == []

    system = FakeSystem()
    system.service_supported = False
    system.health = HEALTHY  # started by hand with `pleed serve`
    code, out, remaining = run(system, HAPPY)
    assert code == 0, out
    assert "pleed serve" in out


def test_wizard_keeps_custom_chain_behind_the_choice():
    settings = config.load()
    settings.transcription.engines = ["faster-whisper", "openai", "mlx-whisper"]
    config.save(settings)
    assert wizard.chain_with_first(
        ["faster-whisper", "openai", "mlx-whisper"], "mlx-whisper", "mlx-whisper"
    ) == [
        "mlx-whisper",
        "faster-whisper",
        "openai",
    ]
    assert wizard.chain_with_first(["auto", "openai"], "mlx-whisper", "mlx-whisper") == [
        "mlx-whisper",
        "openai",
    ]
    assert wizard.chain_with_first(["auto"], "openai", "mlx-whisper") == ["openai", "auto"]


@pytest.mark.parametrize(
    ("machine", "engine", "model", "device"),
    [
        (APPLE, "mlx-whisper", "mlx-community/whisper-large-v3-turbo", None),
        (
            Machine("Linux", "6.8", "x86_64", "linux-x86_64", "3.12", 64 * 1024**3, True, 10**12),
            "faster-whisper",
            "large-v3-turbo",
            "cuda",
        ),
        (
            Machine("Linux", "6.8", "x86_64", "linux-x86_64", "3.12", 8 * 1024**3, False, 10**12),
            "faster-whisper",
            "small",
            None,
        ),
        (
            Machine("Windows", "11", "amd64", "windows-amd64", "3.12", 16 * 1024**3, False, 10**12),
            "faster-whisper",
            "medium",
            None,
        ),
        (
            Machine("Linux", "6.8", "x86_64", "linux-x86_64", "3.12", None, False, 10**12),
            "faster-whisper",
            "small",
            None,
        ),
    ],
)
def test_recommendation_by_machine(machine, engine, model, device):
    rec = wizard.recommend(machine)
    assert (rec.engine, rec.model, rec.options.get("device")) == (engine, model, device)


# ---- non-interactive -------------------------------------------------------------------------


@pytest.fixture
def fake_cli_system(monkeypatch) -> FakeSystem:
    system = FakeSystem()
    monkeypatch.setattr(cli, "_wizard_system", lambda: system)
    return system


def test_non_interactive_flags(fake_cli_system, tmp_path):
    out_dir = tmp_path / "transcripts"
    result = CliRunner().invoke(
        cli.app,
        [
            "setup",
            "--non-interactive",
            "--lang",
            "en",
            "--engine",
            "faster-whisper",
            "--model",
            "small",
            "--output-dir",
            str(out_dir),
            "--formats",
            "markdown,srt",
            "--no-service",
            "--no-extension",
            "--calendar-url-stdin",
        ],
        input=CAL_URL + "\n",
    )
    assert result.exit_code == 0, result.output
    settings = config.load()
    assert settings.transcription.engines[0] == "faster-whisper"
    assert settings.transcription.options["faster-whisper"]["model"] == "small"
    assert sorted(o.type for o in settings.outputs) == ["markdown", "srt"]
    assert {o.dir for o in settings.outputs} == {str(out_dir)}
    assert fake_cli_system.calendar_urls == [CAL_URL]
    assert CAL_URL not in result.output and CAL_URL not in config.path().read_text()
    assert fake_cli_system.service_installs == 0
    assert fake_cli_system.opened == [] and fake_cli_system.codes == []
    assert fake_cli_system.doctor_runs == 1
    assert "Step 10/10" in result.output


def test_non_interactive_defaults_need_no_input(fake_cli_system):
    result = CliRunner().invoke(cli.app, ["setup", "--non-interactive", "--lang", "en"], input="")
    assert result.exit_code == 0, result.output
    settings = config.load()
    # the recommendation for this machine («auto» means mlx-whisper here)
    assert settings.transcription.engines == ["auto"]
    assert settings.transcription.options["mlx-whisper"]["model"] == "mlx-community/whisper-large-v3-turbo"
    assert fake_cli_system.service_installs == 1
    assert fake_cli_system.opened == ["zen"]
    assert fake_cli_system.paired == 1


def test_non_interactive_never_sends_to_a_cloud_and_needs_a_stored_key(fake_cli_system):
    result = CliRunner().invoke(
        cli.app,
        [
            "setup",
            "--non-interactive",
            "--engine",
            "openai",
            "--no-service",
            "--no-extension",
            "--lang",
            "en",
        ],
    )
    assert result.exit_code == 1
    assert "pleed engines key openai" in result.output
    assert config.load().transcription.engines == ["auto"]
    secrets.set("openai", "sk-x")
    result = CliRunner().invoke(
        cli.app,
        [
            "setup",
            "--non-interactive",
            "--engine",
            "openai",
            "--no-service",
            "--no-extension",
            "--lang",
            "en",
        ],
    )
    assert result.exit_code == 0, result.output
    assert fake_cli_system.verified == []
    assert config.load().transcription.engines[0] == "openai"


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--engine", "nope"], "unknown engine"),
        (["--formats", "markdown,docx"], "unknown format"),
        (["--lang", "de"], "--lang"),
        (["--calendar-url-stdin"], "no calendar address"),
    ],
)
def test_non_interactive_bad_flags_fail_before_changing_anything(fake_cli_system, args, message):
    result = CliRunner().invoke(cli.app, ["setup", "--non-interactive", *args], input="")
    assert result.exit_code != 0
    assert message in result.output
    assert not config.path().exists()
    assert fake_cli_system.service_installs == 0


def test_setup_help_documents_the_flags():
    # NO_COLOR/TERM: CI terminals get colour codes that can split an option name in two.
    result = CliRunner().invoke(
        cli.app, ["setup", "--help"], env={"COLUMNS": "200", "NO_COLOR": "1", "TERM": "dumb"}
    )
    assert result.exit_code == 0
    output = re.sub(r"\x1b\[[0-9;]*m", "", result.output)
    for flag in (
        "--non-interactive",
        "--lang",
        "--engine",
        "--model",
        "--output-dir",
        "--formats",
        "--no-service",
        "--no-extension",
        "--calendar-url-stdin",
        "--yes",
        "--custom",
    ):
        assert flag in output
    # wrapped help (CI may ignore COLUMNS) puts the panel's border between two words
    flat = "".join(re.sub(r"[─-╿]", "", output).split())
    assert "ten-stepwizard" in flat  # what --custom is for
    assert "settingspage" in flat  # where a plain `pleed setup` leaves the choices


# ---- strings ---------------------------------------------------------------------------------


def _fields(text: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


# Words that stay the same in both languages.
SAME_IN_BOTH = {"Python", "Outlook", "Apple", "silicon"}


def test_wizard_russian_strings_complete():
    assert set(TEXT) == {"en", "ru"}
    assert set(TEXT["en"]) == set(TEXT["ru"]), set(TEXT["en"]) ^ set(TEXT["ru"])
    for key, english in TEXT["en"].items():
        russian = TEXT["ru"][key]
        assert russian.strip(), key
        assert _fields(english) == _fields(russian), key
        words = re.findall(r"[A-Za-z]{4,}", re.sub(r"`[^`]*`|\{[^}]*\}", "", english))
        if set(words) - SAME_IN_BOTH:
            assert re.search(r"[А-Яа-яЁё]", russian), f"{key} is not translated"


def test_wizard_speaks_russian():
    system = FakeSystem()
    remaining = ["", ""]
    ui, console = make_ui(remaining)
    wizard.run(system, ui, Options(lang="ru"))
    out = console.export_text()
    assert "Шаг 1/10" in out and "Шаг 2/10" in out and "Шаг 3/10" in out
    assert "Step " not in out


def test_mixed_outputs_keep_their_names_when_a_folder_is_given(tmp_path):
    settings = config.load()
    settings.outputs = [
        config.OutputSettings(type="markdown", dir="~/a", filename="{title}"),
        config.OutputSettings(type="srt", dir="~/b", filename="{date} {title}"),
    ]
    config.save(settings)
    system = FakeSystem()
    code, out, _ = run(
        system, [], interactive=False, output_dir=str(tmp_path), service=False, extension=False
    )
    assert code == 0, out
    outputs = config.load().outputs
    assert [(o.type, o.dir, o.filename) for o in outputs] == [
        ("markdown", str(tmp_path), "{title}"),
        ("srt", str(tmp_path), "{date} {title}"),
    ]


@pytest.mark.parametrize("how", ["ask", "yes", "non-interactive", "no-service"])
def test_keep_mode_installs_a_missing_service(how):
    """doctor says «service not installed: run pleed setup», so a keep run must install it."""
    config.load()
    wizard.write_progress({"completed": list(wizard.STEPS), "finished": True})
    system = FakeSystem()
    system.paired = 1
    system.engines["mlx-whisper"] = EngineStatus(True, "", True)
    script = {"ask": ["", "", ""], "yes": ["", ""], "non-interactive": [], "no-service": ["", ""]}[how]
    opts = {
        "ask": {},
        "yes": {"yes": True},
        "non-interactive": {"interactive": False},
        "no-service": {"service": False},
    }[how]
    code, out, remaining = run(system, script, **opts)
    assert code == 0, out
    assert remaining == []
    assert system.service_installs == (0 if how == "no-service" else 1)
    assert ("Install and start the background service?" in out) == (how == "ask")


def test_continue_mode_does_not_ask_a_finished_service_step_again():
    config.load()
    wizard.write_progress({"completed": list(wizard.STEPS[:8]), "finished": False})
    system = FakeSystem()
    system.service_state = "running"
    system.engines["mlx-whisper"] = EngineStatus(True, "", True)
    code, out, remaining = run(system, ["", "", "", ""])  # welcome, continue, browser, loaded
    assert code == 0, out
    assert remaining == []
    assert "Install and start" not in out
    assert system.service_installs == 1  # re-registered with this version, without a question


def test_settings_file_alone_recommends_going_through_the_steps():
    config.load()  # another command wrote the defaults; nothing was set up
    system = FakeSystem()
    remaining = ["", ""]
    ui, console = make_ui(remaining)
    wizard.run(system, ui, Options(lang="en"))
    out = console.export_text()
    assert re.search(r"2\. Go through every step\s+★", out), out
    assert "Type a number [2]" in out


def test_keep_mode_asks_which_browser_when_none_is_paired():
    config.load()
    wizard.write_progress({"completed": list(wizard.STEPS), "finished": True})
    system = FakeSystem()
    system.service_state = "running"
    system.engines["mlx-whisper"] = EngineStatus(True, "", True)
    code, out, remaining = run(system, ["", "", "2", ""])  # welcome, keep, Chrome, loaded
    assert code == 0, out
    assert remaining == []
    assert system.opened == ["chrome"]
    assert system.paired == 1


def test_russian_sizes_use_russian_units():
    assert wizard.size_text(1614, wizard.Texts("ru")) == "1,6 ГБ"
    assert wizard.size_text(481, wizard.Texts("en")) == "481 MB"


def test_keep_mode_changes_nothing_in_a_default_config():
    config.load()  # engines ["auto"], no engine options
    wizard.write_progress({"completed": list(wizard.STEPS), "finished": True})
    before = config.load().model_dump()
    system = FakeSystem()
    system.paired = 1
    system.engines["mlx-whisper"] = EngineStatus(True, "", True)
    code, out, remaining = run(system, ["", "", ""])  # welcome, keep, install the missing service
    assert code == 0, out
    assert config.load().model_dump() == before


def test_unknown_engine_in_the_settings_falls_back_to_the_recommendation():
    settings = config.load()
    settings.transcription.engines = ["engine-from-the-future"]
    config.save(settings)
    wizard.write_progress({"completed": list(wizard.STEPS), "finished": True})
    system = FakeSystem()
    system.paired = 1
    code, out, remaining = run(system, ["", "", ""])  # welcome, keep (the model downloads unasked), service
    assert code == 0, out
    assert remaining == []
    assert system.prepared == [("mlx-whisper", {})]  # no model option added: the engine's default
    assert config.load().transcription.engines == ["mlx-whisper", "engine-from-the-future"]


def test_cuda_recommendation_saves_the_device():
    machine = Machine("Linux", "6.8", "x86_64", "linux-x86_64", "3.12", 64 * 1024**3, True, 10**12)
    system = FakeSystem(machine)
    code, out, _ = run(system, [], interactive=False, service=False, extension=False)
    assert code == 0, out
    options = config.load().transcription.options["faster-whisper"]
    assert options == {"device": "cuda", "model": "large-v3-turbo"}


# ---- review round 1 ---------------------------------------------------------------------------


def test_non_interactive_continues_an_interrupted_run_and_installs_the_service():
    system = FakeSystem()
    ui, _ = make_ui(HAPPY[:5])  # stopped in step 4
    assert wizard.run(system, ui, Options(lang="en")) == wizard.EXIT_INTERRUPTED
    code, out, _ = run(system, [], interactive=False, extension=False)
    assert code == 0, out
    assert system.service_installs == 1
    assert len(system.prepared) == 1  # finished steps are not redone
    assert wizard.read_progress()["finished"] is True


def test_non_interactive_after_another_command_wrote_the_settings_goes_through_every_step():
    config.load()  # e.g. `pleed calendar add` wrote the defaults; nothing else was set up
    system = FakeSystem()
    code, out, _ = run(system, [], interactive=False, extension=False)
    assert code == 0, out
    assert system.service_installs == 1
    model = config.load().transcription.options["mlx-whisper"]["model"]
    assert model == "mlx-community/whisper-large-v3-turbo"


def test_step_two_names_our_daemon_as_the_port_holder():
    config.load()
    wizard.write_progress({"completed": list(wizard.STEPS), "finished": True})
    system = FakeSystem()
    system.service_state = "running"
    system.paired = 1
    system.engines["mlx-whisper"] = EngineStatus(True, "", True)
    _, out, _ = run(system, ["", ""])
    assert "port 47811 is used by the pleed background program (that is fine)" in out
    _, fresh, _ = run(FakeSystem(), [], interactive=False, service=False, extension=False)
    assert "port 47811 is free" in fresh


# pairing


def test_pairing_does_not_wait_when_the_daemon_is_down():
    system = FakeSystem()
    script = [*HAPPY[:12], *HAPPY[13:], "skip"]  # no service question; the failed pairing: skip
    code, out, remaining = run(system, script, service=False)
    assert remaining == []
    assert code == 1
    assert system.now == 1000.0  # not a second of waiting
    assert system.codes == []
    assert "pleed serve" in out
    assert system.doctor_runs == 1


def test_pairing_stops_waiting_when_the_daemon_goes_away():
    system = FakeSystem()
    system.pair_after_polls = 0  # the extension never pairs
    system.health_down_after = 2  # step 2 (no daemon yet), the check before the wait; then it dies
    code, out, remaining = run(system, [*HAPPY, "skip"])
    assert remaining == []
    assert code == 1
    assert system.codes  # the wait started
    assert system.now < 1000.0 + 60
    assert "pleed serve" in out


def test_non_interactive_pairing_fails_at_once_without_a_daemon():
    system = FakeSystem()
    code, out, _ = run(system, [], interactive=False, service=False)
    assert code == 1
    assert system.now == 1000.0
    assert system.doctor_runs == 1


def test_ctrl_c_while_waiting_skips_pairing_and_still_runs_doctor():
    system = FakeSystem()
    system.pair_after_polls = 0
    system.interrupt_on_poll = 5
    code, out, remaining = run(system, HAPPY)
    assert remaining == []
    assert code == 0, out
    assert system.doctor_runs == 1
    assert "Ctrl-C" in out  # the card says how to stop waiting
    assert "pleed pair" in out
    assert "Setup paused" not in out


def test_second_ctrl_c_after_skipping_pairing_pauses_setup():
    system = FakeSystem()
    system.pair_after_polls = 0
    system.interrupt_on_poll = 5
    system.doctor_interrupts = True
    code, out, _ = run(system, HAPPY)
    assert code == wizard.EXIT_INTERRUPTED
    assert "Setup paused" in out


# engine installs


def not_installed(system: FakeSystem, engine: str = "mlx-whisper") -> None:
    system.engines[engine] = EngineStatus(False, f"{engine} is not installed: pip install 'pleed[mlx]'", None)


def test_missing_engine_is_installed_with_the_command_for_this_install():
    system = FakeSystem()
    not_installed(system)
    script = ["", "", "", "", "", *HAPPY[4:]]  # welcome, engine, model, install: yes, download: yes
    code, out, remaining = run(system, script)
    assert code == 0, out
    assert remaining == []
    assert [p.display() for p in system.install_runs] == ["uv tool install --force 'pleed[mlx]'"]
    assert "Installed mlx-whisper" in out  # the installer's output is streamed
    assert "not installed yet" in out  # said in the recommendation line
    assert "pip install" not in out
    assert system.prepared == [("mlx-whisper", {"model": "mlx-community/whisper-large-v3-turbo"})]


def test_failed_engine_install_offers_the_next_engine():
    system = FakeSystem()
    not_installed(system)
    system.install_rc = 1
    # install: yes (fails), answer differently, engine: Enter (now faster-whisper), model, download
    script = ["", "", "", "", "change", "", "", "", *HAPPY[4:]]
    code, out, remaining = run(system, script)
    assert code == 0, out
    assert remaining == []
    assert "error: network unreachable" in out
    assert "uv tool install --force 'pleed[mlx]'" in out  # the fix names the exact command
    assert "2. Answer differently  ★" in out  # trying the same install again cannot help
    assert re.search(r"What now\?\n(?:[^\n]*\n){3}\s*Type a number \[2\]", out)
    assert re.search(r"Engine\n(?:[^\n]*\n){1,14}?\s*Type a number \[2\]", out)  # faster-whisper next
    assert config.load().transcription.options["faster-whisper"]["model"] == "medium"


def test_one_ctrl_c_during_a_uv_tool_install_does_not_stop_it():
    """Stopping `uv tool install --force` midway removes pleed itself: the first Ctrl-C only
    says so and the install goes on."""
    system = FakeSystem()
    not_installed(system)
    system.install_interrupts = 1
    script = ["", "", "", "", "", *HAPPY[4:]]
    code, out, _ = run(system, script)
    assert code == 0, out
    assert system.interrupt_answers == [False]
    assert "must finish" in out


def test_a_second_ctrl_c_stops_the_install_and_names_the_repair_command():
    system = FakeSystem()
    not_installed(system)
    system.install_interrupts = 2
    code, out, _ = run(system, ["", "", "", "", ""])
    assert code == wizard.EXIT_INTERRUPTED
    assert system.interrupt_answers == [False, True]
    assert "uv tool install --force 'pleed[mlx]'" in out.split("must finish", 1)[1]


def test_a_failed_install_that_broke_pleed_says_to_reinstall_it():
    system = FakeSystem()
    not_installed(system)
    system.install_rc = 1
    system.intact = False
    code, out, _ = run(system, ["", "", "", "", "skip", *HAPPY[4:]])
    flat = " ".join(out.split())  # the terminal wraps long lines
    assert "removed pleed itself" in flat
    assert "reinstall it in a terminal: uv tool install --force 'pleed[mlx]'" in flat


def test_engine_installed_in_another_terminal_is_seen_on_try_again():
    system = FakeSystem()
    not_installed(system)
    system.importable_after = {"mlx-whisper": 2}  # the second check (a fresh process) finds it
    script = ["", "", "", "n", "retry", "", *HAPPY[4:]]  # install: no; try again; download
    code, out, remaining = run(system, script)
    assert code == 0, out
    assert remaining == []
    assert system.install_runs == []
    assert system.prepared


def test_non_interactive_installs_an_engine_only_with_yes():
    system = FakeSystem()
    not_installed(system)
    code, out, _ = run(system, [], interactive=False, service=False, extension=False)
    assert code == 1
    assert system.install_runs == []
    assert "uv tool install --force 'pleed[mlx]'" in out
    code, out, _ = run(system, [], interactive=False, service=False, extension=False, yes=True)
    assert code == 0, out
    assert len(system.install_runs) == 1


def test_engine_that_cannot_be_installed_here_names_the_reason():
    system = FakeSystem()
    system.engines["mlx-whisper"] = EngineStatus(False, "needs Apple Silicon macOS", None)
    del system.plans["mlx-whisper"]
    script = ["", "", "", "change", "faster-whisper", "", "", *HAPPY[4:]]
    code, out, remaining = run(system, script)
    assert code == 0, out
    assert "needs Apple Silicon macOS" in out


def test_missing_engine_in_russian():
    system = FakeSystem()
    not_installed(system)
    remaining = ["", "", "", "n"]
    ui, console = make_ui(remaining)
    wizard.run(system, ui, Options(lang="ru"))
    out = console.export_text()
    assert "mlx-whisper не установлен" in out
    assert "is not installed" not in out
    assert "uv tool install --force 'pleed[mlx]'" in out


# minors


def test_engine_flag_still_shows_the_privacy_note():
    secrets.set("openai", "sk-x")
    system = FakeSystem()
    script = ["", "", "", *HAPPY[4:]]  # welcome, key: keep, check: no
    code, out, remaining = run(system, script, engine="openai")
    assert code == 0, out
    assert remaining == []
    assert "audio of your calls leaves your computer to OpenAI" in " ".join(out.split())


def test_default_browser_is_preselected():
    system = FakeSystem()
    system.default_browser_id = "chrome"
    code, out, _ = run(system, HAPPY)
    assert code == 0, out
    assert system.opened == ["chrome"]


def test_summary_runs_doctor_in_the_wizard_language():
    system = FakeSystem()
    remaining: list[str] = []
    ui, _ = make_ui(remaining)
    wizard.run(system, ui, Options(lang="ru", interactive=False, service=False, extension=False))
    assert system.doctor_langs == ["ru"]


def test_outlook_steps_cover_the_ics_link_and_work_accounts():
    for lang in ("en", "ru"):
        steps = TEXT[lang]["calendar.outlook_steps"]
        assert "ICS" in steps
    assert "copy the ICS link" in TEXT["en"]["calendar.outlook_steps"]
    assert "organization" in TEXT["en"]["calendar.outlook_steps"]
    # Microsoft's own section names (the Russian help: «Публикация календаря», not «Опубликовать календарь»)
    assert "“Publish a calendar”" in TEXT["en"]["calendar.outlook_steps"]
    assert "«Публикация календаря»" in TEXT["ru"]["calendar.outlook_steps"]
    assert "«Опубликовать календарь»" not in TEXT["ru"]["calendar.outlook_steps"]


def test_calendar_url_from_a_terminal_is_read_hidden(fake_cli_system, monkeypatch):
    asked = []
    monkeypatch.setattr(cli, "_stdin_is_tty", lambda: True)
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": asked.append(prompt) or CAL_URL)
    result = CliRunner().invoke(
        cli.app,
        [
            "setup",
            "--non-interactive",
            "--lang",
            "en",
            "--no-service",
            "--no-extension",
            "--calendar-url-stdin",
        ],
    )
    assert result.exit_code == 0, result.output
    assert asked
    assert fake_cli_system.calendar_urls == [CAL_URL]
    assert CAL_URL not in result.output


def test_piped_calendar_url_implies_non_interactive(fake_cli_system):
    result = CliRunner().invoke(
        cli.app,
        ["setup", "--lang", "en", "--no-service", "--no-extension", "--calendar-url-stdin"],
        input=CAL_URL + "\n",
    )
    assert result.exit_code == 0, result.output
    assert fake_cli_system.calendar_urls == [CAL_URL]
    assert "Press Enter" not in result.output


# ---- review round 2 ---------------------------------------------------------------------------


def _setup(args: list[str]):
    return CliRunner().invoke(cli.app, ["setup", *args], input="")


def test_model_flag_takes_the_label_the_wizard_shows(fake_cli_system):
    """The smoke-run command: the label from the model list must not go to Hugging Face as a repo id."""
    result = _setup(
        [
            "--non-interactive",
            "--lang",
            "ru",
            "--engine",
            "mlx-whisper",
            "--model",
            "whisper-large-v3-turbo",
            "--no-service",
            "--no-extension",
            "--yes",
        ]
    )
    assert result.exit_code == 0, result.output
    model = "mlx-community/whisper-large-v3-turbo"
    assert fake_cli_system.prepared == [("mlx-whisper", {"model": model})]
    assert config.load().transcription.options["mlx-whisper"]["model"] == model


@pytest.mark.parametrize(
    ("engine", "given", "saved"),
    [
        ("mlx-whisper", "mlx-community/whisper-small-mlx", "mlx-community/whisper-small-mlx"),
        ("mlx-whisper", "someone/whisper-custom", "someone/whisper-custom"),  # any repo id stays
        ("mlx-whisper", "large-v3-turbo", "mlx-community/whisper-large-v3-turbo"),  # a size, as in --help
        ("mlx-whisper", "Whisper-Small", "mlx-community/whisper-small-mlx"),
        ("faster-whisper", "tiny", "tiny"),  # a size faster-whisper knows, not in the list
        ("faster-whisper", "medium", "medium"),
    ],
)
def test_model_flag_resolves_labels_and_keeps_repo_ids(fake_cli_system, engine, given, saved):
    args = ["--non-interactive", "--lang", "en", "--engine", engine, "--model", given]
    result = _setup([*args, "--no-service", "--no-extension"])
    assert result.exit_code == 0, result.output
    assert config.load().transcription.options[engine]["model"] == saved


def test_model_flag_for_an_engine_without_a_list_passes_through(fake_cli_system):
    secrets.set("openai", "sk-x")
    args = ["--non-interactive", "--lang", "en", "--engine", "openai", "--model", "whisper-1"]
    result = _setup([*args, "--no-service", "--no-extension"])
    assert result.exit_code == 0, result.output
    assert config.load().transcription.options["openai"]["model"] == "whisper-1"


def test_unknown_model_flag_is_a_usage_error_before_anything_changes(fake_cli_system):
    args = ["--non-interactive", "--lang", "ru", "--engine", "mlx-whisper", "--model", "whisper-huge"]
    result = _setup([*args, "--yes"])
    assert result.exit_code == 2, result.output
    assert "whisper-huge" in result.output
    assert "неизвестная модель" in result.output
    assert "whisper-large-v3-turbo" in result.output  # the valid choices are listed
    assert "Шаг 1/10" not in result.output
    assert fake_cli_system.prepared == []
    assert not config.path().exists()


def test_unknown_model_for_the_default_engine_is_caught_too(fake_cli_system):
    result = _setup(["--non-interactive", "--lang", "en", "--model", "huge", "--no-service"])
    assert result.exit_code == 2, result.output
    assert "unknown model" in result.output
    assert fake_cli_system.prepared == []


def test_unknown_model_flag_in_an_interactive_run_asks_instead():
    system = FakeSystem()
    script = ["", "", "", *HAPPY[4:]]  # welcome, model: recommended, download
    code, out, remaining = run(system, script, engine="mlx-whisper", model="whisper-huge")
    assert code == 0, out
    assert remaining == []
    assert "unknown model" in out
    assert system.prepared == [("mlx-whisper", {"model": "mlx-community/whisper-large-v3-turbo"})]


def test_model_question_accepts_the_label():
    system = FakeSystem()
    script = ["", "", "whisper-small", "", *HAPPY[4:]]
    code, out, remaining = run(system, script)
    assert code == 0, out
    assert remaining == []
    assert system.prepared == [("mlx-whisper", {"model": "mlx-community/whisper-small-mlx"})]


HF_ERROR = (
    "401 Client Error. (Request ID: Root=1-6751c0de-1234)\n"
    "\n"
    "Repository Not Found for url: https://huggingface.co/api/models/whisper-large-v3-turbo/revision/main.\n"
    "Please make sure you specified the correct `repo_id` and `repo_type`.\n"
    "If you are trying to access a private or gated repo, make sure you are authenticated.\n"
    "Invalid username or password."
)


def test_download_error_is_one_line_and_the_full_text_goes_to_the_log():
    system = FakeSystem()
    system.prepare_failures = [RuntimeError(HF_ERROR)]
    script = HAPPY[:4] + ["", *HAPPY[4:]]
    code, out, remaining = run(system, script)
    assert code == 0, out
    assert "401 Client Error. (Request ID: Root=1-6751c0de-1234)" in out
    assert "Repository Not Found" not in out
    assert "check the connection" in out  # the hint stays
    assert any("Repository Not Found" in entry for entry in system.logged)


def test_long_first_error_line_is_trimmed_to_the_screen():
    system = FakeSystem()
    system.prepare_failures = [RuntimeError("x" * 500)]
    code, out, _ = run(system, HAPPY[:4] + ["", *HAPPY[4:]])
    assert code == 0, out
    runs = [len(r) for r in re.findall(r"x{20,}…", out)]
    assert runs and max(runs) < 80  # cut to fit one line of the 80-column screen, marked with …


def test_calendar_prompt_follows_the_language(fake_cli_system, monkeypatch):
    asked = []
    monkeypatch.setattr(cli, "_stdin_is_tty", lambda: True)
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": asked.append(prompt) or CAL_URL)
    args = ["--non-interactive", "--lang", "ru", "--no-service", "--no-extension", "--calendar-url-stdin"]
    result = _setup(args)
    assert result.exit_code == 0, result.output
    assert asked and "скрыт" in asked[0]


# ---- review round 3 ---------------------------------------------------------------------------


class BlockingDownload(FakeSystem):
    """A download that never finishes on its own; Ctrl-C arrives a moment after it starts."""

    def __init__(self) -> None:
        super().__init__()
        self.gate = threading.Event()
        self.cancelled = False

    def prepare_engine(self, name, options, progress) -> None:
        progress(None, None, "downloading")
        threading.Timer(0.3, _thread.interrupt_main).start()
        self.gate.wait(30)

    def cancel_download(self) -> None:
        self.cancelled = True
        self.gate.set()


def test_ctrl_c_stops_a_running_download_at_once():
    system = BlockingDownload()
    started = time.monotonic()
    try:
        code, out, _ = run(system, HAPPY)
    finally:
        system.gate.set()
    assert code == wizard.EXIT_INTERRUPTED
    assert time.monotonic() - started < 5  # not the 30 s the download would block
    assert "Setup paused" in out
    assert system.cancelled  # the download was told to stop
    assert "mlx-whisper" not in config.load().transcription.options  # the step saved nothing


def test_interruptible_returns_the_result_and_raises_the_error():
    assert wizard_base.interruptible(lambda: 42, lambda: None) == 42
    with pytest.raises(ValueError, match="boom"):
        wizard_base.interruptible(lambda: (_ for _ in ()).throw(ValueError("boom")), lambda: None)


def test_setup_exits_hard_when_a_download_thread_outlives_ctrl_c(fake_cli_system, monkeypatch):
    exits = []
    monkeypatch.setattr(cli.wizard, "run", lambda *a, **k: wizard.EXIT_INTERRUPTED)
    monkeypatch.setattr(cli, "_hard_exit", exits.append)
    gate = threading.Event()
    # like the hub's download pool: daemon threads (started from a daemon thread), still joined at exit
    worker = threading.Thread(target=gate.wait, args=(10,), daemon=True)
    worker.start()
    try:
        result = _setup(["--non-interactive", "--lang", "en"])
    finally:
        gate.set()
        worker.join()
    assert exits == [wizard.EXIT_INTERRUPTED]
    assert result.exit_code == wizard.EXIT_INTERRUPTED


def test_setup_exits_normally_when_nothing_is_left_running(fake_cli_system, monkeypatch):
    exits = []
    monkeypatch.setattr(cli.wizard, "run", lambda *a, **k: wizard.EXIT_INTERRUPTED)
    monkeypatch.setattr(cli, "_hard_exit", exits.append)
    monkeypatch.setattr(cli.threading, "enumerate", lambda: [threading.current_thread()])
    result = _setup(["--non-interactive", "--lang", "en"])
    assert exits == []
    assert result.exit_code == wizard.EXIT_INTERRUPTED


# ---- the real installer runner -----------------------------------------------------------------


def _printing_plan(lines: int) -> InstallPlan:
    script = f"import time\nfor i in range({lines}):\n    print('line', i, flush=True)\n    time.sleep(0.05)"
    return InstallPlan("uv-tool", [sys.executable, "-c", script])


def test_run_install_keeps_waiting_when_the_interrupt_handler_says_so():
    from pleed.wizard_system import RealSystem

    seen: list[str] = []
    presses: list[int] = []

    def emit(text: str) -> None:
        seen.append(text)
        if len(seen) == 1:
            raise KeyboardInterrupt  # Ctrl-C while the installer is busy

    def keep_going(count: int) -> bool:
        presses.append(count)
        return False

    code = RealSystem().run_install(_printing_plan(4), emit, keep_going)
    assert code == 0
    assert presses == [1]
    assert seen[-1] == "line 3"  # the installer was not stopped and its output kept coming


def test_run_install_stops_the_installer_when_the_handler_says_stop():
    from pleed.wizard_system import RealSystem

    def emit(text: str) -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        RealSystem().run_install(_printing_plan(100), emit, lambda count: True)


# ---- CUDA detection ---------------------------------------------------------------------------


def _smi(summary, memory="8192"):
    def run(*args):
        return memory if args else summary

    return run


CUDA_12 = "| NVIDIA-SMI 560.94   Driver Version: 560.94   CUDA Version: 12.6 |"
CUDA_11 = "| NVIDIA-SMI 451.67   Driver Version: 451.67   CUDA Version: 11.0 |"


def test_cuda_is_recommended_only_when_faster_whisper_can_use_it():
    from pleed.wizard_system import cuda_usable

    def yes(name):
        return True

    def no(name):
        return False

    def only_cublas(name):
        return name.startswith("cublas")

    def older_cudnn_name(name):
        return name in ("cublas64_12.dll", "cudnn64_9.dll")

    assert cuda_usable(_smi(CUDA_12), windows=False)
    assert cuda_usable(_smi(CUDA_12), windows=True, dll_loads=yes)
    assert not cuda_usable(_smi(None), windows=False)  # no nvidia-smi
    assert not cuda_usable(_smi(CUDA_11), windows=False)  # driver too old for CTranslate2's CUDA 12
    assert not cuda_usable(_smi(CUDA_12, "2048"), windows=False)  # an MX250: too small for the model
    assert not cuda_usable(_smi(CUDA_12, ""), windows=False)
    assert not cuda_usable(_smi(CUDA_12), windows=True, dll_loads=no)  # cuBLAS / cuDNN not installed
    assert not cuda_usable(_smi(CUDA_12), windows=True, dll_loads=only_cublas)
    assert cuda_usable(_smi(CUDA_12), windows=True, dll_loads=older_cudnn_name)


# ---- express setup (plain `pleed setup`) ------------------------------------------------------


class PromptLog(RichUI):
    """The real renderer, noting every question with the section (step header) it was asked in."""

    def __init__(self, console: Console, script: list[str]) -> None:
        super().__init__(console, script=script)
        self.section = ""
        self.prompts: list[tuple[str, str]] = []

    def header(self, counter: str, title: str) -> None:
        self.section = title
        super().header(counter, title)

    def _read(self, prompt: str, *, secret: bool = False) -> str:
        self.prompts.append((self.section, prompt))
        return super()._read(prompt, secret=secret)


def express(
    system: FakeSystem, script: list[str], **opts
) -> tuple[int, str, list[str], list[tuple[str, str]]]:
    remaining = list(script)
    console = Console(
        file=io.StringIO(), width=80, record=True, color_system=None, force_terminal=False, emoji=False
    )
    ui = PromptLog(console, remaining)
    code = wizard.run(system, ui, Options(**{"lang": "en", "express": True, **opts}))
    return code, console.export_text(), remaining, ui.prompts


PAIRING: list[str] = []  # express asks nothing, not even for the browser: the code and the wait only


def test_express_asks_nothing_before_the_browser_extension():
    system = FakeSystem()
    code, out, remaining, prompts = express(system, PAIRING)
    assert code == 0, out
    assert remaining == []
    assert prompts == []  # not a single question: only the code to type into the extension
    settings = config.load()
    assert settings.transcription.engines == ["auto"]
    assert settings.transcription.options == {
        "mlx-whisper": {"model": "mlx-community/whisper-large-v3-turbo"}
    }
    assert settings.general.language == "auto"
    assert settings.general.own_name == ""  # the name the call page shows
    assert sorted(o.type for o in settings.outputs) == ["json", "markdown"]
    assert {o.dir for o in settings.outputs} == {str(paths.default_output_dir())}
    assert all(p.start == "ask" and p.enabled for p in settings.platforms.values())
    assert settings.calendars == []
    assert system.prepared == [("mlx-whisper", {"model": "mlx-community/whisper-large-v3-turbo"})]
    assert system.service_installs == 1
    assert system.opened == ["zen"] and system.paired == 1
    assert system.doctor_runs == 1
    flat = " ".join(out.split())
    assert "Press Enter" not in out
    assert "Other browsers found: Chrome" in flat
    assert "pleed extension open --browser chrome" in flat
    assert "whisper-large-v3-turbo (1.6 GB)" in flat  # what downloads and how big, before it does
    assert "Step 6/6" in out and "Step 7/" not in out
    assert "Download whisper-large-v3-turbo now" not in out
    assert "settings page" in flat
    assert system.settings_opened == 1
    assert wizard.read_progress()["finished"] is True


def test_express_checks_the_system_in_one_line_and_details_only_problems():
    _, out, _, _ = express(FakeSystem(), PAIRING)
    section = out.split("System check", 1)[1].split("Transcription", 1)[0]
    assert len([line for line in section.splitlines() if "✓" in line]) == 1
    assert "macOS 26.1" in section and "Python" not in section
    low = Machine("macOS", "26.1", "arm64", "darwin-arm64", "3.12.8", 32 * 1024**3, False, 2 * 1024**3)
    _, out, _, _ = express(FakeSystem(low), PAIRING)
    section = out.split("System check", 1)[1].split("Transcription", 1)[0]
    assert "only 2 GB free on disk" in section
    assert "Python 3.12.8" in section  # a problem: the full details


def test_express_skips_the_download_of_a_model_already_there():
    system = FakeSystem()
    system.engines["mlx-whisper"] = EngineStatus(True, "", True)
    code, out, _, prompts = express(system, PAIRING)
    assert code == 0, out
    assert system.prepared == []
    assert "whisper-large-v3-turbo is already downloaded" in out
    assert prompts == []


def custom_settings() -> None:
    settings = config.load()
    settings.general.own_name = "Kept Name"
    settings.general.language = "ru"
    settings.transcription.engines = ["faster-whisper", "openai"]
    settings.transcription.options = {"faster-whisper": {"model": "medium", "device": "cpu"}}
    settings.outputs = [config.OutputSettings(type="srt", dir="~/notes/calls", filename="{title} {date}")]
    settings.platforms["meet"].start = "always"
    settings.platforms["zoom"].enabled = False
    settings.platforms["discord"].start = "manual"
    settings.hooks.webhook_url = "https://hooks.example.test/x"
    settings.calendars = [config.CalendarSettings(id="work", label="Work")]
    config.save(settings)
    config.path().write_text(config.path().read_text() + '\n[extra]\nfuture_key = "kept"\n')


@pytest.mark.parametrize("progress", ["finished", "unfinished", "none"])
def test_express_rerun_keeps_a_customised_config_byte_for_byte(progress):
    custom_settings()
    before = config.path().read_bytes()
    if progress == "finished":
        wizard.write_progress({"completed": list(wizard.STEPS), "finished": True})
    elif progress == "unfinished":
        wizard.write_progress({"completed": list(wizard.STEPS[:5]), "finished": False})
    system = FakeSystem()
    system.engines["faster-whisper"] = EngineStatus(True, "", True)
    system.service_state = "running"
    system.paired = 1
    code, out, remaining, prompts = express(system, [])
    assert code == 0, out
    assert prompts == []  # a browser is paired: nothing to ask at all
    assert config.path().read_bytes() == before
    assert system.prepared == []
    assert system.service_installs == 1  # repaired: re-registered with this version
    assert system.opened == []
    flat = " ".join(out.split())
    assert "pleed pair" in flat  # how to link another browser
    assert system.settings_opened == 1


def test_express_on_a_partial_config_fills_only_what_is_missing():
    config.path().parent.mkdir(parents=True, exist_ok=True)
    config.path().write_text(
        '[general]\nown_name = "Kept Name"\n\n'
        '[platforms.zoom]\nstart = "always"\n\n'
        '[transcription]\nengines = ["faster-whisper"]\n'
    )
    system = FakeSystem()
    code, out, _, prompts = express(system, PAIRING)
    assert code == 0, out
    assert prompts == []
    raw = tomllib.loads(config.path().read_text())
    assert raw["general"]["own_name"] == "Kept Name"
    assert raw["general"]["language"] == "auto"
    assert raw["platforms"]["zoom"]["start"] == "always"
    assert raw["platforms"]["meet"]["start"] == "ask"
    assert raw["transcription"]["engines"] == ["faster-whisper"]
    assert raw["transcription"]["options"] == {"faster-whisper": {"model": "medium"}}  # was missing
    assert sorted(o["type"] for o in raw["outputs"]) == ["json", "markdown"]


def test_express_opens_the_settings_page_only_when_it_can():
    system = FakeSystem()
    run(system, [], interactive=False, service=False, extension=False)
    assert system.settings_opened == 0  # non-interactive: never
    system = FakeSystem()
    code, out, _ = run(system, HAPPY)
    assert code == 0, out
    assert system.settings_opened == 0  # --custom: as before
    system = FakeSystem()
    system.screen = False  # over SSH, no display
    code, out, _, _ = express(system, PAIRING)
    assert code == 0, out
    assert system.settings_opened == 0
    assert "pleed settings" in out
    system = FakeSystem()
    code, out, _, _ = express(system, [], service=False, extension=False)
    assert system.settings_opened == 0  # no daemon: the page would not load
    assert "pleed settings" in out


def test_express_keeps_the_recovery_menu_when_a_step_fails():
    system = FakeSystem()
    system.prepare_failures = [OSError("connection reset by peer")]
    code, out, remaining, prompts = express(system, [""])  # the failure menu: Enter = try again
    assert code == 0, out
    assert remaining == []
    assert [section for section, _ in prompts] == ["Transcription"]
    assert "Type a number [1]" in out
    assert len(system.prepared) == 1


def test_express_speaks_russian():
    code, out, _, _ = express(FakeSystem(), PAIRING, lang="ru")
    assert code == 0, out
    assert "Шаг 1/6" in out and "Step " not in out
    assert "страниц" in out  # the settings page line


def test_menus_say_type_a_number_and_show_no_cursor():
    system = FakeSystem()
    _, out, _ = run(system, HAPPY)
    assert "Type a number [1]" in out
    assert not re.search(r"^\s*[›>]\s*\d+\.", out, re.MULTILINE)
    _, out, _ = run(FakeSystem(), HAPPY[:3], lang="ru")
    assert "Введите номер [1]" in out


def test_setup_cli_runs_express_by_default_and_the_full_wizard_with_custom(monkeypatch):
    monkeypatch.setattr(cli, "_is_terminal", lambda: True)
    express_system = FakeSystem()
    monkeypatch.setattr(cli, "_wizard_system", lambda: express_system)
    result = CliRunner().invoke(cli.app, ["setup", "--lang", "en"], input="")
    assert result.exit_code == 0, result.output
    assert "Step 6/6" in result.output
    assert express_system.paired == 1 and express_system.settings_opened == 1

    wizard_base._progress_path().unlink()
    config.path().unlink()
    custom_system = FakeSystem()
    monkeypatch.setattr(cli, "_wizard_system", lambda: custom_system)
    result = CliRunner().invoke(cli.app, ["setup", "--custom", "--lang", "en"], input="\n" * 20)
    assert result.exit_code == 0, result.output
    assert "Step 10/10" in result.output
    assert "Type a number" in result.output
    assert custom_system.settings_opened == 0

    result = CliRunner().invoke(cli.app, ["setup", "--custom", "--non-interactive"])
    assert result.exit_code != 0
    assert "--custom" in result.output


@pytest.mark.parametrize(
    ("env", "platform_name", "shown"),
    [
        ({}, "darwin", True),
        ({"SSH_CONNECTION": "10.0.0.2 51000 10.0.0.1 22"}, "darwin", False),
        ({"SSH_TTY": "/dev/ttys003"}, "darwin", False),
        ({}, "win32", True),
        ({}, "linux", False),
        ({"DISPLAY": ":0"}, "linux", True),
        ({"WAYLAND_DISPLAY": "wayland-0"}, "linux", True),
        ({"DISPLAY": ":0", "SSH_CONNECTION": "x"}, "linux", False),
    ],
)
def test_settings_page_opens_only_on_a_screen(env, platform_name, shown):
    assert wizard_system.has_display(env, platform_name) is shown


def test_real_system_opens_the_settings_page_like_pleed_settings(monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr(wizard_system.webbrowser, "open", lambda url: opened.append(url) or True)
    monkeypatch.setattr(wizard_system, "has_display", lambda: True)
    assert wizard_system.RealSystem().open_settings() is True
    assert len(opened) == 1 and re.fullmatch(r"http://127\.0\.0\.1:47811/ui/#token=\S+", opened[0])
    monkeypatch.setattr(wizard_system, "has_display", lambda: False)
    assert wizard_system.RealSystem().open_settings() is False
    assert len(opened) == 1


@pytest.mark.parametrize(
    ("default", "found", "shown", "others"),
    [
        ("chrome", ["zen", "chrome"], "chrome", ["Zen"]),  # the default browser, supported and installed
        (None, ["zen", "chrome"], "zen", ["Chrome"]),  # default unknown or unsupported: the first found
        ("arc", ["zen", "chrome"], "zen", ["Chrome"]),  # supported but not installed here: the first found
        ("zen", ["zen"], "zen", []),
    ],
)
def test_express_shows_the_steps_for_one_browser_without_asking(default, found, shown, others):
    system = FakeSystem()
    system.default_browser_id = default
    every = {
        "zen": browsers.Browser("zen", "Zen", "firefox"),
        "chrome": browsers.Browser("chrome", "Chrome", "chromium"),
    }
    system.browsers = [every[b] for b in found]
    code, out, _, prompts = express(system, [])
    assert code == 0, out
    assert prompts == []
    assert system.opened == [shown]
    flat = " ".join(out.split())
    for name in others:
        assert f"Other browsers found: {name}" in flat
    if not others:
        assert "Other browsers found" not in flat
    assert system.paired == 1


def test_express_without_a_known_browser_prints_the_steps_for_both_families():
    system = FakeSystem()
    system.browsers = []
    code, out, _, prompts = express(system, [])
    assert code == 0, out
    assert prompts == []
    assert system.opened == [] and system.generic_steps == 1
    assert "Chrome Web Store" in out and "signed Firefox download" in out
    assert system.codes and system.paired == 1  # still waits for the code: the browser may be one we missed


def test_custom_still_asks_for_the_browsers_and_waits_for_enter():
    system = FakeSystem()
    _, out, _ = run(system, HAPPY)
    assert "Press Enter when the extension shows in the browser" in out
    assert "Browsers" in out


def test_real_setup_opens_chrome_listing_and_leaves_pairing_to_wizard(tmp_path, monkeypatch):
    app = tmp_path / "Google Chrome.app"
    chrome = browsers.Browser("chrome", "Google Chrome", "chromium", app)
    calls = []
    monkeypatch.setattr(browsers, "current_system", lambda: "Darwin")
    monkeypatch.setattr(
        wizard_system.extension_install, "run_command", lambda args: calls.append(args) or True
    )
    lines = wizard_system.RealSystem().open_extension(chrome, "en")
    url = wizard_system.extension_install.CHROME_STORE_URL
    assert calls == [["open", "-a", str(app), url]]
    assert url in lines and "pleed pair" not in " ".join(lines)
    assert not (paths.data_dir() / "extension").exists()


def test_real_system_prints_the_steps_for_both_families():
    found = wizard_system.RealSystem().generic_extension_steps("en")
    assert [family for family, _ in found] == ["chromium", "firefox"]
    text = {family: "\n".join(lines) for family, lines in found}
    assert "chromewebstore.google.com" in text["chromium"]
    assert "addons.mozilla.org/firefox/addon/" in text["firefox"]
    assert "pleed pair" not in text["chromium"]  # setup shows the code itself


def test_several_other_browsers_are_listed_with_their_ids():
    system = FakeSystem()
    system.browsers.append(browsers.Browser("arc", "Arc", "chromium"))
    _, out, _, _ = express(system, [])
    flat = " ".join(out.split())
    assert "Other browsers found: Chrome (chrome), Arc (arc)" in flat
    assert "pleed extension open --browser <name>" in flat


# ---- review round: express keeps what is there -------------------------------------------------


def finished_install(system: FakeSystem) -> None:
    wizard.write_progress({"completed": list(wizard.STEPS), "finished": True})
    system.service_state = "running"
    system.paired = 1


@pytest.mark.parametrize("how", ["express", "non-interactive"])
def test_quiet_runs_keep_outputs_turned_off(how):
    settings = config.load()
    settings.outputs = []  # the settings page lets a webhook-only user remove every destination
    config.save(settings)
    before = config.path().read_bytes()
    system = FakeSystem()
    system.engines["mlx-whisper"] = EngineStatus(True, "", True)
    finished_install(system)
    if how == "express":
        code, out, _, prompts = express(system, [])
        assert prompts == []
    else:
        code, out, _ = run(system, [], interactive=False)
    assert code == 0, out
    assert config.load().outputs == []
    assert config.path().read_bytes() == before
    assert system.dirs == []  # no folder made for outputs that are off


@pytest.mark.parametrize("how", ["express", "non-interactive"])
def test_quiet_runs_never_reorder_the_engine_list(how):
    settings = config.load()
    settings.transcription.engines = ["whisperx-future", "faster-whisper"]
    settings.transcription.options = {"faster-whisper": {"model": "medium"}}
    config.save(settings)
    before = config.path().read_bytes()
    system = FakeSystem()
    system.engines["faster-whisper"] = EngineStatus(True, "", True)
    finished_install(system)
    if how == "express":
        code, out, _, prompts = express(system, [])
        assert prompts == []
    else:
        code, out, _ = run(system, [], interactive=False)
    assert code == 0, out
    assert config.path().read_bytes() == before
    flat = " ".join(out.split())
    assert "whisperx-future" in flat  # said, not silently dropped
    assert "faster-whisper" in flat


def test_express_with_only_unknown_engines_changes_nothing_and_says_so():
    settings = config.load()
    settings.transcription.engines = ["whisperx-future"]
    config.save(settings)
    before = config.path().read_bytes()
    system = FakeSystem()
    finished_install(system)
    code, out, _, prompts = express(system, ["skip"])  # the recovery menu: skip
    assert code == 1
    assert [section for section, _ in prompts] == ["Transcription"]
    assert config.path().read_bytes() == before
    assert system.prepared == []
    assert "pleed settings" in " ".join(out.split())


INTEL_8GB = Machine("macOS", "15.6", "x86_64", "darwin-x86_64", "3.12.8", 8 * 1024**3, False, 200 * 1024**3)


def test_rerun_after_a_failed_download_takes_the_model_recommended_here():
    system = FakeSystem(INTEL_8GB)
    system.prepare_failures = [OSError("network unreachable")]
    code, out, _, _ = express(system, ["skip"])  # the download fails: skip it
    assert code == 1, out
    assert system.prepared == []
    code, out, _, prompts = express(system, [])
    assert code == 0, out
    assert prompts == []
    assert system.prepared == [("faster-whisper", {"model": "small"})]  # not faster-whisper's own default
    assert config.load().transcription.options["faster-whisper"] == {"model": "small"}


def test_express_does_not_start_a_download_that_cannot_fit():
    short = Machine("macOS", "26.1", "arm64", "darwin-arm64", "3.12.8", 32 * 1024**3, False, 1 * 1024**3)
    system = FakeSystem(short)
    code, out, _, prompts = express(system, [])
    assert prompts == []
    assert system.prepared == []
    flat = " ".join(out.split())
    assert "not enough free disk" in flat
    assert "pleed setup --custom" in flat  # or a smaller model on the settings page
    assert system.paired == 1  # the rest went on: pairing still happened
    assert "not finished: Transcription" in flat
    assert code == 1


def test_a_run_that_changes_nothing_does_not_rewrite_the_settings_file():
    config.path().parent.mkdir(parents=True, exist_ok=True)
    config.path().write_text('# my notes about pleed\n[general]\nown_name = "Kept Name"  # shown on my mic\n')
    before = config.path().read_bytes()
    system = FakeSystem()
    system.engines["mlx-whisper"] = EngineStatus(True, "", True)
    finished_install(system)
    code, out, _, _ = express(system, [])
    assert code == 0, out
    assert config.path().read_bytes() == before  # comments and layout kept


def test_real_system_saves_only_a_real_change():
    config.path().parent.mkdir(parents=True, exist_ok=True)
    config.path().write_text('# hand-written\n[general]\nown_name = "Kept"\n')
    before = config.path().read_bytes()
    real = wizard_system.RealSystem()
    real.update_settings(lambda s: None)
    real.update_settings(lambda s: setattr(s.general, "own_name", "Kept"))
    assert config.path().read_bytes() == before
    real.update_settings(lambda s: setattr(s.general, "own_name", "New"))
    assert config.load().general.own_name == "New"


def test_plain_setup_without_a_terminal_refuses_and_changes_nothing(fake_cli_system, monkeypatch):
    monkeypatch.setattr(cli, "_is_terminal", lambda: False)
    result = CliRunner().invoke(cli.app, ["setup", "--lang", "en"], input="")
    assert result.exit_code == 2
    assert "--non-interactive" in result.output
    assert not config.path().exists()
    assert fake_cli_system.service_installs == 0 and fake_cli_system.settings_opened == 0


def test_express_catches_a_model_typo_before_anything_downloads():
    system = FakeSystem()
    code, out, _, _ = express(system, [], model="larg")
    assert code == wizard.EXIT_USAGE
    assert system.prepared == []
    assert "unknown model" in out


NVIDIA_LINUX = Machine("Linux", "6.8", "x86_64", "linux-x86_64", "3.12.8", 64 * 1024**3, True, 10**12)


@pytest.mark.parametrize("case", ["intel", "nvidia", "cloud-key-stored"])
def test_express_asks_nothing_on_other_machines_and_engines(case):
    system = FakeSystem({"intel": INTEL_8GB, "nvidia": NVIDIA_LINUX}.get(case, APPLE))
    if case == "cloud-key-stored":
        settings = config.load()
        settings.transcription.engines = ["openai"]
        config.save(settings)
        secrets.set("openai", "sk-stored")
    code, out, remaining, prompts = express(system, [])
    assert code == 0, out
    assert prompts == []
    assert system.paired == 1
    assert system.verified == []  # nothing sent to a cloud without asking
