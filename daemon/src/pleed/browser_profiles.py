"""Is pleed installed in a browser? Read from the browser's own profiles, never written.

Only the Firefox family can be told reliably: every profile lists its add-ons in
``extensions.json``. The daemon's pairings cannot tell it: a pairing outlives an extension that
was removed from the browser, so a second ``pleed setup`` would otherwise see «paired» and skip.
"""

from __future__ import annotations

import json
import os
import platform
from collections.abc import Mapping
from pathlib import Path

__all__ = ["GECKO_ID", "pleed_installed"]

GECKO_ID = "extension@pleed"

# Profile folders, relative to ~/Library/Application Support (macOS) or %APPDATA% (Windows).
# Firefox's editions share one folder of profiles.
_PROFILES: dict[str, dict[str, str]] = {
    "firefox": {"Darwin": "Firefox/Profiles", "Windows": "Mozilla/Firefox/Profiles"},
    "firefox-dev": {"Darwin": "Firefox/Profiles", "Windows": "Mozilla/Firefox/Profiles"},
    "firefox-nightly": {"Darwin": "Firefox/Profiles", "Windows": "Mozilla/Firefox/Profiles"},
    "zen": {"Darwin": "zen/Profiles", "Windows": "zen/Profiles"},
    "librewolf": {"Darwin": "librewolf/Profiles", "Windows": "librewolf/Profiles"},
    "floorp": {"Darwin": "Floorp/Profiles", "Windows": "Floorp/Profiles"},
}


def _root(system: str, home: Path, env: Mapping[str, str]) -> Path | None:
    if system == "Darwin":
        return home / "Library" / "Application Support"
    if system == "Windows":
        appdata = env.get("APPDATA")
        return Path(appdata) if appdata else None
    return None


def _has_pleed(extensions_json: Path) -> bool | None:
    try:
        addons = json.loads(extensions_json.read_text(encoding="utf-8")).get("addons", [])
    except (OSError, ValueError, AttributeError):
        return None
    return any(
        isinstance(a, dict) and a.get("id") == GECKO_ID and a.get("active", True) is not False for a in addons
    )


def pleed_installed(
    browser_id: str,
    *,
    system: str | None = None,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> bool | None:
    """True: a profile of this browser has pleed installed and enabled. False: its profiles were read
    and none has it. None: cannot tell (the Chromium family, an unknown browser or system, no
    readable profile)."""
    relative = _PROFILES.get(browser_id, {}).get(system or platform.system())
    if relative is None:
        return None
    root = _root(system or platform.system(), home or Path.home(), os.environ if env is None else env)
    if root is None:
        return None
    answers = [_has_pleed(p) for p in sorted((root / relative).glob("*/extensions.json"))]
    read = [a for a in answers if a is not None]
    if not read:
        return None
    return any(read)
