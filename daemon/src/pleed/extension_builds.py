"""Which extension build each paired browser last ran, compared with the build this pleed carries.

``extension/build.mjs`` writes a build id (``chrome-<12 hex>`` / ``firefox-<12 hex>``, a content hash of the
built files) into the extension's scripts and into ``extension_dist/<target>/BUILD``. The extension names its
build when it asks for its config (``GET /v1/extension-config?build=…&browser=…``); the daemon remembers the
last one per paired browser here, keyed by the same token digest ``tokens.json`` keeps (never the token).
``pleed doctor`` warns when a browser still runs another build than the bundled one: after an upgrade the
extension must be reloaded, or the browser keeps running the old code and may record nothing.

An extension that predates build ids sends none: it is unknown, never an error.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import Any

from pleed import _fs, paths

__all__ = ["BUILD_FILE", "LOG_FILE", "TARGETS", "BuildLog", "bundled", "target_of", "token_key"]

log = logging.getLogger("pleed.extension_builds")

BUILD_FILE = "BUILD"
LOG_FILE = "extension_builds.json"
TARGETS = ("chrome", "firefox")
MAX_ENTRIES = 32  # browsers remembered; the oldest report goes first
_BUILD_RE = re.compile(r"^(chrome|firefox)-[0-9a-f]{12}$")
_BROWSER_RE = re.compile(r"^[a-z]{1,16}/[0-9]{1,5}$")


def token_key(token: str) -> str:
    """The digest a paired browser is remembered by: the same sha256 ``tokens.json`` keeps."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def target_of(build: Any) -> str | None:
    """``chrome`` / ``firefox`` of a well-formed build id, else None."""
    match = _BUILD_RE.match(build) if isinstance(build, str) else None
    return match.group(1) if match else None


def _browser(value: Any) -> str:
    return value if isinstance(value, str) and _BROWSER_RE.match(value) else "unknown"


def bundled(bundle: Path | None = None) -> dict[str, str]:
    """The build id of each target this pleed carries (``{"chrome": …, "firefox": …}``); a target whose
    ``BUILD`` file is missing or malformed is left out (an older bundle, a broken install)."""
    if bundle is None:
        from pleed.extension_install import bundle_dir

        bundle = bundle_dir()
    found: dict[str, str] = {}
    for target in TARGETS:
        try:
            build = (bundle / target / BUILD_FILE).read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            continue
        if target_of(build) == target:
            found[target] = build
    return found


class BuildLog:
    """``extension_builds.json`` under the config directory: ``{"browsers": {<token digest>: {build, browser,
    seen_at}}}``. Written only when a browser's build or name changes; unreadable means empty."""

    def __init__(self, directory: Path | None = None) -> None:
        self.dir = Path(directory) if directory is not None else paths.config_dir()
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self.dir / LOG_FILE

    def record(self, key: str, build: Any, browser: Any, now_ms: int) -> None:
        """Remember ``build`` for the browser ``key``; a malformed build id is ignored (unknown)."""
        if target_of(build) is None:
            return
        entry = {"build": build, "browser": _browser(browser), "seen_at": int(now_ms)}
        with self._lock:
            entries = self.entries()
            old = entries.get(key)
            if old is not None and old["build"] == entry["build"] and old["browser"] == entry["browser"]:
                return
            entries[key] = entry
            newest = sorted(entries.items(), key=lambda item: item[1]["seen_at"])[-MAX_ENTRIES:]
            self._write({"browsers": dict(newest)})

    def entries(self) -> dict[str, dict[str, Any]]:
        """Every remembered browser with a well-formed entry."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            browsers = data["browsers"]
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, KeyError, TypeError):
            log.warning("unreadable %s, treated as empty", LOG_FILE)
            return {}
        if not isinstance(browsers, dict):
            return {}
        return {
            str(key): {
                "build": e["build"],
                "browser": _browser(e.get("browser")),
                "seen_at": e.get("seen_at", 0),
            }
            for key, e in browsers.items()
            if isinstance(e, dict)
            and target_of(e.get("build")) is not None
            and isinstance(e.get("seen_at", 0), int)
        }

    def _write(self, data: dict[str, Any]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=f".{LOG_FILE}-", suffix=".tmp")  # mode 0600
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f)
            _fs.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
