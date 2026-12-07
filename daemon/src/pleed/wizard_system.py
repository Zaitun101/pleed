"""The real ``wizard.System``: what the setup wizard does to this machine (and nothing else does).

Every method maps to an existing piece of pleed (engines, keychain, calendar, service manager,
extension installer, pairing, doctor); failures the user can act on come out as ``SetupError``.
"""

from __future__ import annotations

import ctypes
import importlib
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import webbrowser
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import numpy as np

from pleed import (
    browser_profiles,
    browsers,
    calendar,
    client,
    config,
    doctor,
    engines,
    extension_install,
    install_method,
    paths,
    secrets,
    service,
)
from pleed._proc import no_window
from pleed.calendar import cache as calendar_cache
from pleed.calendar.feeds import FeedError, normalize_url
from pleed.engines import _hf
from pleed.install_method import ENGINE_EXTRAS, InstallPlan
from pleed.server.auth import PairingManager
from pleed.wizard_base import EngineStatus, Existing, Machine, SetupError, read_progress, write_progress
from pleed.wizard_ui import DownloadProgress

__all__ = ["DAEMON_WAIT_S", "EXE", "RealSystem"]

# Platforms an engine's extra installs on (others: the engine names its own reason).
ENGINE_PLATFORMS = {"mlx-whisper": ("darwin-arm64",)}
IMPORT_CHECK_TIMEOUT_S = 60

# The command that runs pleed; the service manager appends ``serve``.
EXE = [sys.executable, "-m", "pleed"]
DAEMON_WAIT_S = 15.0
SETUP_LOG = "setup.log"
SILENCE = np.zeros(16_000, dtype=np.float32)  # one second: the smallest real request to a cloud engine


def has_display(env: Mapping[str, str] | None = None, platform_name: str | None = None) -> bool:
    """Whether a browser opened from here shows on a screen the person sees: not over SSH, and on
    Linux and the BSDs only with an X11 or Wayland display (else ``webbrowser`` falls back to a text
    browser inside the terminal)."""
    env = os.environ if env is None else env
    platform_name = sys.platform if platform_name is None else platform_name
    if env.get("SSH_CONNECTION") or env.get("SSH_TTY"):
        return False
    if platform_name == "darwin" or platform_name.startswith(("win", "cygwin")):
        return True
    return bool(env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"))


def _ram_bytes() -> int | None:
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (AttributeError, OSError, ValueError):
        pass
    if sys.platform == "win32":

        class _MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = _MemoryStatus()
        status.dwLength = ctypes.sizeof(_MemoryStatus)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):  # type: ignore[attr-defined]
            return int(status.ullTotalPhys)
    return None


# What CTranslate2's CUDA build needs to be worth recommending (faster-whisper with device=cuda):
# a driver for CUDA 12, room for large-v3-turbo, and (Windows) the cuBLAS and cuDNN libraries,
# which the Python wheels do not bring there. Short of any of these the CPU is the honest choice.
CUDA_MIN_MAJOR = 12
CUDA_MIN_VRAM_MIB = 3500  # a 4 GB card reports a little less
_WINDOWS_CUDA_DLLS = (("cublas64_12.dll",), ("cudnn_ops64_9.dll", "cudnn64_9.dll"))
_CUDA_VERSION = re.compile(r"CUDA Version:\s*(\d+)\.")


def _nvidia_smi(*args: str) -> str | None:
    exe = shutil.which("nvidia-smi")
    if exe is None:
        return None
    try:
        result = subprocess.run(
            [exe, *args],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=5,
            check=False,
            **no_window(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout if result.returncode == 0 else None


def _dll_loads(name: str) -> bool:
    try:
        ctypes.WinDLL(name)  # type: ignore[attr-defined]
    except OSError:
        return False
    return True


def cuda_usable(
    smi: Callable[..., str | None] = _nvidia_smi,
    *,
    windows: bool = sys.platform == "win32",
    dll_loads: Callable[[str], bool] = _dll_loads,
) -> bool:
    """An NVIDIA GPU that faster-whisper can use with CUDA here (see ``CUDA_MIN_*``)."""
    summary = smi()
    match = _CUDA_VERSION.search(summary or "")
    if not match or int(match.group(1)) < CUDA_MIN_MAJOR:
        return False
    memory = smi("--query-gpu=memory.total", "--format=csv,noheader,nounits") or ""
    sizes = [int(line) for line in (s.strip() for s in memory.splitlines()) if line.isdigit()]
    if not sizes or max(sizes) < CUDA_MIN_VRAM_MIB:
        return False
    if windows:
        return all(any(dll_loads(name) for name in names) for names in _WINDOWS_CUDA_DLLS)
    return True


def _has_nvidia() -> bool:
    return cuda_usable()


def _windows_display_name() -> str:
    """The account's display name (``NameDisplay``: «Ольга Петрова»), empty when Windows has none:
    a local account without a full name, or a Microsoft account whose name is not cached."""
    try:
        from ctypes import wintypes

        secur32 = ctypes.WinDLL("secur32")  # type: ignore[attr-defined]
        get = secur32.GetUserNameExW
        get.argtypes = [ctypes.c_int, wintypes.LPWSTR, ctypes.POINTER(wintypes.ULONG)]
        get.restype = wintypes.BOOLEAN
        name_display = 3
        size = wintypes.ULONG(0)
        get(name_display, None, ctypes.byref(size))
        if not size.value:
            return ""
        buffer = ctypes.create_unicode_buffer(size.value + 1)
        if not get(name_display, buffer, ctypes.byref(size)):
            return ""
        return buffer.value.strip()
    except (AttributeError, OSError):
        return ""


def _free_disk() -> int:
    probe = paths.data_dir()
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return shutil.disk_usage(probe).free


def _service_state() -> str:
    try:
        return service.get_manager().status()
    except NotImplementedError:
        return "unsupported"
    except Exception:
        return "error"


class RealSystem:
    # ---- machine and install state -------------------------------------------------------------

    def machine(self) -> Machine:
        system = platform.system()
        version = platform.mac_ver()[0] if system == "Darwin" else platform.release()
        return Machine(
            os_name={"Darwin": "macOS"}.get(system, system),
            os_version=version,
            arch=platform.machine(),
            platform=engines.current_platform(),
            python=platform.python_version(),
            ram_bytes=_ram_bytes(),
            nvidia=_has_nvidia(),
            free_disk=_free_disk(),
        )

    def port_check(self, port: int) -> doctor.Check:
        return doctor.port_check(port)

    def existing(self) -> Existing:
        return Existing(
            config_exists=config.path().exists(),
            service=_service_state(),
            paired=PairingManager().extension_token_count(),
            progress=read_progress(),
        )

    def read_settings(self) -> config.Settings:
        """The saved settings; the defaults (not written) when there is no file yet."""
        return config.load() if config.path().exists() else config.Settings()

    def update_settings(self, change: Callable[[config.Settings], None]) -> config.Settings:
        """Load, change, validate, save; nothing is written when nothing changed, so a hand-written
        file keeps its comments and layout through a re-run."""
        settings = config.load()
        before = settings.model_dump()
        change(settings)
        checked = config.Settings.model_validate(settings.model_dump())
        if checked.model_dump() != before:
            config.save(checked)
        return checked

    def load_progress(self) -> dict[str, Any] | None:
        return read_progress()

    def save_progress(self, data: dict[str, Any]) -> None:
        write_progress(data)

    # ---- engines and keys ----------------------------------------------------------------------

    def _engine(self, name: str, options: dict[str, Any]) -> Any:
        return engines.registry[name](options)

    def engine_status(self, name: str, options: dict[str, Any]) -> EngineStatus:
        importlib.invalidate_caches()  # a package installed meanwhile (another terminal) is seen
        engine = self._engine(name, options)
        available, reason = engine.available()
        cached = getattr(engine, "model_cached", None)
        return EngineStatus(available, reason, cached() if callable(cached) else None)

    def prepare_engine(self, name: str, options: dict[str, Any], progress: DownloadProgress) -> None:
        self._engine(name, options).prepare(progress)

    def verify_engine(self, name: str, options: dict[str, Any]) -> None:
        """One second of silence through the engine: only after the user said yes (cloud engines)."""
        engine = self._engine(name, options)
        engine.prepare(lambda *_: None)
        engine.transcribe(SILENCE, None)

    def install_plan(self, engine: str) -> InstallPlan | None:
        """The command that adds ``engine`` to this install; None when it cannot be installed here (a
        cloud engine, or a platform the engine does not run on)."""
        if engine not in ENGINE_EXTRAS:
            return None
        allowed = ENGINE_PLATFORMS.get(engine)
        if allowed is not None and engines.current_platform() not in allowed:
            return None
        extra = ENGINE_EXTRAS[engine][0]
        found = install_method.current_plan(extra)
        if found.method == "none" or (found.method != "uv-tool" and not install_method.extra_packages(extra)):
            return None  # no installer here, or the metadata names no packages for the extra: nothing to run
        return found

    def run_install(
        self,
        plan: InstallPlan,
        emit: Callable[[str], None],
        on_interrupt: Callable[[int], bool] | None = None,
    ) -> int:
        """Run the install command, passing every output line to ``emit``; its exit code. The installer
        runs in a session of its own, so the terminal's Ctrl-C reaches only this process: each press
        calls ``on_interrupt(count)``, which says whether to stop the installer (default: stop at once).
        Stopped, it is terminated and ``KeyboardInterrupt`` goes on."""
        process = subprocess.Popen(
            plan.command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",  # uv writes UTF-8
            errors="replace",
            # its own session (process group on Windows): `uv tool install --force` cut midway by the
            # terminal's Ctrl-C would leave no pleed behind
            **(
                {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
                if sys.platform == "win32"
                else {"start_new_session": True}
            ),
        )
        presses = 0
        try:
            assert process.stdout is not None
            while True:
                try:
                    for line in process.stdout:
                        emit(line.rstrip())
                    return process.wait()
                except KeyboardInterrupt:
                    presses += 1
                    if on_interrupt is None or on_interrupt(presses):
                        raise
        except BaseException:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
            raise
        finally:
            importlib.invalidate_caches()

    def install_intact(self) -> bool:
        """Whether this pleed still starts (a failed reinstall can leave its environment empty)."""
        return self.module_importable("pleed")

    def module_importable(self, module: str) -> bool:
        """Whether a fresh interpreter of this install imports ``module`` (this process may have cached
        the failure, or the install replaced its environment)."""
        try:
            result = subprocess.run(
                [sys.executable, "-c", f"import {module}"],
                capture_output=True,
                timeout=IMPORT_CHECK_TIMEOUT_S,
                check=False,
                stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return result.returncode == 0

    def engine_importable(self, engine: str) -> bool:
        if engine not in ENGINE_EXTRAS:
            return False
        return self.module_importable(ENGINE_EXTRAS[engine][1])

    def get_secret(self, name: str) -> str | None:
        return secrets.get(name)

    def set_secret(self, name: str, value: str) -> None:
        secrets.set(name, value)

    def user_full_name(self) -> str:
        if sys.platform == "win32":
            return _windows_display_name()
        try:
            import pwd

            return pwd.getpwuid(os.getuid()).pw_gecos.split(",")[0].strip()
        except Exception:  # no passwd entry
            return ""

    def ensure_dir(self, path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path, prefix=".pleed-"):
            pass

    # ---- calendar ------------------------------------------------------------------------------

    def add_calendar(self, url: str) -> tuple[str, list[dict[str, Any]]]:
        """Add the calendar behind ``url``; the same link again replaces its calendar instead of adding a
        second one (a «Try again», or a re-run with ``--calendar-url-stdin``)."""
        try:
            cal = calendar.add(config.load, config.save, url, calendar_id=self._calendar_with(url))
        except (calendar.FeedError, ValueError) as exc:  # messages never hold the address
            raise SetupError(str(exc)) from None
        try:
            cached = calendar_cache.load(cal.id)
            upcoming = calendar.report(cal, cached)["next"] if cached is not None else []
        except Exception:  # the calendar is added; the preview of the next event is only a nicety
            upcoming = []
        return cal.label, upcoming

    @staticmethod
    def _calendar_with(url: str) -> str | None:
        try:
            wanted = normalize_url(url)
        except FeedError:
            return None  # calendar.add reports the bad address
        for cal in config.load().calendars:
            stored = secrets.get(calendar.secret_name(cal.id))
            if stored is None:
                continue
            try:
                if normalize_url(stored) == wanted:
                    return cal.id
            except FeedError:
                continue
        return None

    # ---- service -------------------------------------------------------------------------------

    def install_service(self) -> bool:
        try:
            service.get_manager().install(EXE)
        except NotImplementedError:
            return False
        except service.ServiceError as exc:
            raise SetupError(str(exc), f"log: {paths.data_dir() / 'daemon.log'}") from None
        return True

    def wait_for_daemon(self) -> dict[str, Any] | None:
        deadline = time.monotonic() + DAEMON_WAIT_S
        while time.monotonic() < deadline:
            health = client.health()
            if health is not None:
                return health
            time.sleep(0.5)
        return None

    def daemon_health(self) -> dict[str, Any] | None:
        return client.health()

    # ---- extension and pairing -----------------------------------------------------------------

    def detect_browsers(self) -> list[browsers.Browser]:
        return browsers.detect()

    def open_extension(self, browser: browsers.Browser, lang: str) -> list[str]:
        if browser.id == "chrome":
            return extension_install.chrome_store_steps(
                browser, lang, run=extension_install.run_command, pair_step=False
            )
        try:
            installed = extension_install.install(
                browser.family, make_xpi=browser.unsigned_permanent, signed=browser.family == "firefox"
            )
        except extension_install.BundleMissing:
            raise SetupError(extension_install.bundle_missing_message(lang)) from None
        except OSError as exc:
            raise SetupError(extension_install.install_failed_message(exc, lang)) from None
        system = browsers.current_system()
        run = extension_install.run_command
        # The browser opens the signed file and asks «Add pleed?»; never over an installed copy
        # (a second install of the same add-on can end with none). No folder to show then.
        fresh = browser_profiles.pleed_installed(browser.id) is not True
        signed = installed.signed_xpi if fresh else None
        revealed = signed is None and extension_install.reveal(installed.folder, system=system, run=run)
        launched = extension_install.launch_browser(browser, system=system, run=run, target=signed)
        return extension_install.steps(
            browser, installed, lang, revealed=revealed, launched=launched, pair_step=False
        )

    def generic_extension_steps(self, lang: str) -> list[tuple[str, list[str]]]:
        """When detection fails, print the store link and manual guidance without opening a browser."""
        chrome = browsers.by_id("chrome")
        firefox = browsers.by_id("firefox")
        assert chrome is not None and firefox is not None
        chrome_steps = extension_install.chrome_store_steps(chrome, lang, pair_step=False)
        chrome_steps.append(
            "Для другого браузера на Chromium: pleed extension open --browser <имя>"
            if lang == "ru" else "For another Chromium browser: pleed extension open --browser <name>"
        )
        try:
            installed = extension_install.install(firefox.family, signed=True)
        except extension_install.BundleMissing:
            raise SetupError(extension_install.bundle_missing_message(lang)) from None
        except OSError as exc:
            raise SetupError(extension_install.install_failed_message(exc, lang)) from None
        return [
            (chrome.family, chrome_steps),
            (firefox.family, extension_install.steps(firefox, installed, lang, pair_step=False)),
        ]

    def new_pairing_code(self) -> str:
        return PairingManager().new_code()

    def refresh_extensions(self, lang: str) -> list[str]:
        """Update the extension copies an earlier setup installed; the folders it rewrote."""
        try:
            installed = extension_install.refresh_installed()
        except extension_install.BundleMissing:
            raise SetupError(extension_install.bundle_missing_message(lang)) from None
        except OSError as exc:
            raise SetupError(extension_install.install_failed_message(exc, lang)) from None
        return [str(item.signed_xpi or item.xpi or item.folder) for item in installed]

    def paired_count(self) -> int:
        return PairingManager().extension_token_count()

    def extension_installed(self, browser: browsers.Browser) -> bool | None:
        return browser_profiles.pleed_installed(browser.id)

    def default_browser(self) -> str | None:
        return browsers.default_browser_id()

    def doctor(self, lang: str = "en") -> list[doctor.Check]:
        return doctor.run(lang)

    def open_settings(self) -> bool:
        """The settings page in the default browser, as `pleed settings` opens it; False when there is
        no screen here (a browser could only open in the terminal, or on someone else's desktop)."""
        if not has_display():
            return False
        try:
            return bool(webbrowser.open(client.settings_url()))
        except webbrowser.Error:
            return False

    def cancel_download(self) -> None:
        _hf.cancel()

    def log(self, message: str) -> None:
        """Full error texts the screen shortens: ``setup.log`` next to the daemon log (best effort)."""
        try:
            target = paths.data_dir() / SETUP_LOG
            target.parent.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            with target.open("a", encoding="utf-8") as handle:
                handle.write(f"{stamp} {message.rstrip()}\n")
        except OSError:
            pass

    def clock(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)
