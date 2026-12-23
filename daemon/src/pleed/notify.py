"""One-line system notifications from the daemon (macOS and Linux; elsewhere only the log)."""

from __future__ import annotations

import logging
import shutil
import subprocess
import sys

from pleed import _proc

__all__ = ["send"]

log = logging.getLogger("pleed.notify")

TIMEOUT_S = 10
# The text goes in as arguments, never into the script: nothing in it can be read as AppleScript.
_OSASCRIPT = (
    "on run argv",
    'display notification (item 2 of argv) with title (item 1 of argv) sound name "Funk"',
    "end run",
)


def _command(title: str, body: str) -> list[str] | None:
    if sys.platform == "darwin":
        lines = [part for line in _OSASCRIPT for part in ("-e", line)]
        return ["/usr/bin/osascript", *lines, title, body]
    if sys.platform.startswith("linux") and (tool := shutil.which("notify-send")):
        return [tool, "--app-name=Pleed", "--urgency=critical", "--", title, body]
    return None


def send(title: str, body: str) -> bool:
    """Show a notification; False (and a log line) when the system has no way to or refused."""
    command = _command(title, body)
    if command is None:
        log.warning("no system notifications here: %s. %s", title, body)
        return False
    try:
        subprocess.run(command, capture_output=True, check=True, timeout=TIMEOUT_S, **_proc.no_window())
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("could not show a notification: %s", exc)
        return False
    return True
