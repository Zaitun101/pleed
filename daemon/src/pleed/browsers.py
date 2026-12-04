"""Which supported browsers are installed, and which extension build each one takes.

Chromium family (Chrome, Edge, Brave, Arc, Vivaldi, Opera, Chromium, Yandex Browser) loads the
unpacked Chrome build; Firefox family (Firefox and its editions, Zen, LibreWolf, Floorp) takes the
Firefox build. Detection only looks: nothing here starts a browser or touches a profile.

macOS: app bundles under ``/Applications`` and ``~/Applications``, recognised by the bundle id in
``Info.plist`` (so a renamed app is still found). Windows and Linux: the usual install paths, best
effort.
"""

from __future__ import annotations

import os
import platform
import plistlib
import shutil
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

__all__ = ["Browser", "Family", "by_id", "current_system", "default_browser_id", "detect", "known_ids"]

Family = Literal["chromium", "firefox"]
_FIREFOX_URL = "about:debugging#/runtime/this-firefox"


@dataclass(frozen=True)
class Browser:
    id: str
    name: str
    family: Family
    app_path: Path | None = None  # None: not found on this machine (known only by id)

    @property
    def unsigned_permanent(self) -> bool:
        """Can keep an unsigned extension across restarts (release Firefox cannot)."""
        return self.id in _UNSIGNED_PERMANENT

    @property
    def needs_signatures_pref(self) -> bool:
        """Needs ``xpinstall.signatures.required=false`` in about:config first (Zen does not)."""
        return _UNSIGNED_PERMANENT.get(self.id, False)

    @property
    def extensions_url(self) -> str:
        """The page where this browser lists (and loads) extensions."""
        return _SPECS[self.id].url


@dataclass(frozen=True)
class _Spec:
    id: str
    name: str
    family: Family
    url: str
    bundle_id: str
    windows: tuple[str, ...] = ()  # relative to Program Files, Program Files (x86) or %LocalAppData%
    linux: tuple[str, ...] = ()  # executable names looked up in the usual bin folders


def _chromium(id_: str, name: str, scheme: str, bundle_id: str, windows=(), linux=()) -> _Spec:
    return _Spec(id_, name, "chromium", f"{scheme}://extensions", bundle_id, tuple(windows), tuple(linux))


def _firefox(id_: str, name: str, bundle_id: str, windows=(), linux=()) -> _Spec:
    return _Spec(id_, name, "firefox", _FIREFOX_URL, bundle_id, tuple(windows), tuple(linux))


# Order matters: it is the order of detect() and of the default pick.
_SPEC_LIST = (
    _chromium(
        "chrome",
        "Google Chrome",
        "chrome",
        "com.google.Chrome",
        ["Google/Chrome/Application/chrome.exe"],
        ["google-chrome", "google-chrome-stable"],
    ),
    _chromium(
        "edge",
        "Microsoft Edge",
        "edge",
        "com.microsoft.edgemac",
        ["Microsoft/Edge/Application/msedge.exe"],
        ["microsoft-edge", "microsoft-edge-stable"],
    ),
    _chromium(
        "brave",
        "Brave",
        "brave",
        "com.brave.Browser",
        ["BraveSoftware/Brave-Browser/Application/brave.exe"],
        ["brave-browser", "brave"],
    ),
    _chromium("arc", "Arc", "arc", "company.thebrowser.Browser"),
    _chromium(
        "vivaldi",
        "Vivaldi",
        "vivaldi",
        "com.vivaldi.Vivaldi",
        ["Vivaldi/Application/vivaldi.exe"],
        ["vivaldi", "vivaldi-stable"],
    ),
    _chromium(
        "opera",
        "Opera",
        "opera",
        "com.operasoftware.Opera",
        ["Programs/Opera/opera.exe", "Opera/opera.exe"],
        ["opera"],
    ),
    _chromium(
        "chromium",
        "Chromium",
        "chrome",
        "org.chromium.Chromium",
        ["Chromium/Application/chrome.exe"],
        ["chromium", "chromium-browser"],
    ),
    _chromium(
        "yandex",
        "Yandex Browser",
        "browser",
        "ru.yandex.desktop.yandex-browser",
        ["Yandex/YandexBrowser/Application/browser.exe"],
        ["yandex-browser", "yandex-browser-stable"],
    ),
    _firefox(
        "firefox",
        "Firefox",
        "org.mozilla.firefox",
        ["Mozilla Firefox/firefox.exe"],
        ["firefox"],
    ),
    _firefox(
        "firefox-dev",
        "Firefox Developer Edition",
        "org.mozilla.firefoxdeveloperedition",
        ["Firefox Developer Edition/firefox.exe"],
        ["firefox-developer-edition"],
    ),
    _firefox(
        "firefox-nightly",
        "Firefox Nightly",
        "org.mozilla.nightly",
        ["Firefox Nightly/firefox.exe"],
        ["firefox-nightly"],
    ),
    _firefox("zen", "Zen", "app.zen-browser.zen", ["Zen Browser/zen.exe"], ["zen-browser", "zen"]),
    _firefox(
        "librewolf",
        "LibreWolf",
        "io.gitlab.librewolf-community",
        ["LibreWolf/librewolf.exe"],
        ["librewolf"],
    ),
    _firefox("floorp", "Floorp", "one.ablaze.floorp", ["Floorp/floorp.exe"], ["floorp"]),
)
# Firefox family browsers that accept an unsigned extension for good -> whether about:config must be
# changed first. Zen is built without required signing, so it needs nothing; release Firefox is absent.
_UNSIGNED_PERMANENT = {
    "zen": False,
    "librewolf": True,
    "floorp": True,
    "firefox-dev": True,
    "firefox-nightly": True,
}
_SPECS = {spec.id: spec for spec in _SPEC_LIST}
_BY_BUNDLE_ID = {spec.bundle_id: spec for spec in _SPEC_LIST}

_LINUX_BIN_DIRS = ("/usr/bin", "/usr/local/bin", "/snap/bin", "/opt/bin")


def current_system() -> str:
    """``"Darwin"``, ``"Windows"`` or ``"Linux"`` (what ``platform.system()`` says)."""
    return platform.system()


def known_ids() -> list[str]:
    return list(_SPECS)


def by_id(browser_id: str) -> Browser | None:
    """A browser by its id (``chrome``, ``zen``, ...), whether or not it is installed."""
    spec = _SPECS.get(browser_id.strip().lower())
    return Browser(spec.id, spec.name, spec.family) if spec else None


def detect(
    system: str | None = None,
    *,
    roots: Sequence[Path] | None = None,
    env: Mapping[str, str] | None = None,
) -> list[Browser]:
    """The supported browsers installed here, in a fixed order.

    ``roots`` replaces the folders searched on macOS (application folders) and Linux (bin
    folders); ``env`` replaces the environment read on Windows. Both exist for tests.
    """
    system = system or current_system()
    if system == "Darwin":
        found = _detect_macos(roots)
    elif system == "Windows":
        found = _detect_windows(os.environ if env is None else env)
    else:
        found = _detect_linux(roots, os.environ if env is None else env)
    order = {browser_id: i for i, browser_id in enumerate(_SPECS)}
    return sorted(found, key=lambda b: order[b.id])


def _browser(spec: _Spec, path: Path) -> Browser:
    return Browser(spec.id, spec.name, spec.family, path)


def _bundle_id(app: Path) -> str | None:
    try:
        with (app / "Contents" / "Info.plist").open("rb") as handle:
            data = plistlib.load(handle)
        return data.get("CFBundleIdentifier") if isinstance(data, dict) else None
    except Exception:  # any app on the machine: a plist that is binary, malformed or odd is just not ours
        return None


def _detect_macos(roots: Sequence[Path] | None) -> list[Browser]:
    roots = roots if roots is not None else [Path("/Applications"), Path.home() / "Applications"]
    found: dict[str, Browser] = {}
    for root in roots:
        try:
            apps = sorted(p for p in root.iterdir() if p.suffix == ".app")
        except OSError:
            continue
        for app in apps:
            spec = _BY_BUNDLE_ID.get(_bundle_id(app) or "")
            if spec and spec.id not in found:  # the first root wins: /Applications before ~/Applications
                found[spec.id] = _browser(spec, app)
    return list(found.values())


def _detect_windows(env: Mapping[str, str]) -> list[Browser]:
    bases = [Path(env[k]) for k in ("ProgramFiles", "ProgramFiles(x86)", "LocalAppData") if env.get(k)]
    found = []
    for spec in _SPEC_LIST:
        path = next((b / rel for b in bases for rel in spec.windows if (b / rel).is_file()), None)
        if path:
            found.append(_browser(spec, path))
    return found


def _is_executable(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def _detect_linux(roots: Sequence[Path] | None, env: Mapping[str, str]) -> list[Browser]:
    if roots is None:
        on_path = [Path(p) for p in env.get("PATH", "").split(os.pathsep) if p]
        roots = [*on_path, *(Path(p) for p in _LINUX_BIN_DIRS)]
    found = []
    for spec in _SPEC_LIST:
        path = next((r / n for r in roots for n in spec.linux if _is_executable(r / n)), None)
        if path:
            found.append(_browser(spec, path))
    return found


_LAUNCH_SERVICES = (
    Path.home() / "Library/Preferences/com.apple.LaunchServices/com.apple.launchservices.secure.plist"
)


def _xdg_default() -> str:
    exe = shutil.which("xdg-settings")
    if exe is None:
        return ""
    try:
        result = subprocess.run(
            [exe, "get", "default-web-browser"], capture_output=True, text=True, timeout=5, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout if result.returncode == 0 else ""


# Windows: the ProgId of the https handler (``UserChoice``) starts with the browser's own prefix;
# Firefox-family ProgIds end with an install hash (``FirefoxURL-308046B0AF4A39CB``).
_WINDOWS_PROGIDS = (
    ("chromehtml", "chrome"),
    ("msedgehtm", "edge"),
    ("bravehtml", "brave"),
    ("vivaldihtm", "vivaldi"),
    ("opera", "opera"),
    ("chromiumhtm", "chromium"),
    ("yandexhtml", "yandex"),
    ("firefoxurl", "firefox"),
    ("zen", "zen"),
    ("librewolf", "librewolf"),
    ("floorp", "floorp"),
)
_USER_CHOICE = r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice"


def _windows_progid() -> str:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _USER_CHOICE) as key:
            value, _ = winreg.QueryValueEx(key, "ProgId")
    except (ImportError, OSError):
        return ""
    return value if isinstance(value, str) else ""


def default_browser_id(
    system: str | None = None,
    *,
    launch_services: Path | None = None,
    xdg: Callable[[], str] = _xdg_default,
    progid: Callable[[], str] = _windows_progid,
) -> str | None:
    """The id of the system's default web browser when it is one we support; None when unknown.

    macOS: the ``https`` handler in LaunchServices; Linux: ``xdg-settings``; Windows: the ``https``
    ``UserChoice`` ProgId in the registry.
    """
    system = system or current_system()
    if system == "Darwin":
        try:
            with (launch_services or _LAUNCH_SERVICES).open("rb") as handle:
                handlers = plistlib.load(handle).get("LSHandlers", [])
        except Exception:  # missing, binary-odd or not a dict: no answer, never an error
            return None
        for handler in handlers if isinstance(handlers, list) else []:
            if isinstance(handler, dict) and handler.get("LSHandlerURLScheme") == "https":
                bundle = str(handler.get("LSHandlerRoleAll", "")).lower()
                spec = next((s for s in _SPEC_LIST if s.bundle_id.lower() == bundle), None)
                return spec.id if spec else None
        return None
    if system == "Linux":
        desktop = xdg().strip().removesuffix(".desktop").lower()
        if not desktop:
            return None
        spec = next((s for s in _SPEC_LIST if desktop in s.linux or desktop == s.id), None)
        return spec.id if spec else None
    if system == "Windows":
        value = progid().strip().lower()
        return next((found for prefix, found in _WINDOWS_PROGIDS if value and value.startswith(prefix)), None)
    return None
