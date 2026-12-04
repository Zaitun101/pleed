"""Filesystem locations. Env ``PLEED_HOME`` puts everything under one root (tests, dev)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import platformdirs

APP_NAME = "pleed"


def _home_override() -> Path | None:
    value = os.environ.get("PLEED_HOME")
    return Path(value).expanduser() if value else None


def _windows_root() -> Path | None:
    r"""Windows: ``%LOCALAPPDATA%\pleed`` holds ``config`` and ``data`` (platformdirs alone would give
    ``pleed\pleed`` for both, the app name doubling as its author)."""
    if sys.platform != "win32":
        return None
    return Path(platformdirs.user_data_dir(APP_NAME, appauthor=False))


def config_dir() -> Path:
    root = _home_override() or _windows_root()
    return root / "config" if root else Path(platformdirs.user_config_dir(APP_NAME))


def data_dir() -> Path:
    root = _home_override() or _windows_root()
    return root / "data" if root else Path(platformdirs.user_data_dir(APP_NAME))


def sessions_dir() -> Path:
    return data_dir() / "sessions"


def default_output_dir() -> Path:
    root = _home_override()
    base = root if root else Path.home() / APP_NAME
    return base / "transcripts"
