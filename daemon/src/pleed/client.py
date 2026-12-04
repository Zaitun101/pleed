"""Talking to the running daemon from the CLI (standard library only)."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

from pleed import config
from pleed.server import auth

__all__ = ["DaemonError", "base_url", "call", "configured_port", "health", "settings_url"]

DEFAULT_PORT = config.Server().port


class DaemonError(Exception):
    """The daemon answered with an error status; ``status`` and ``body`` carry its answer."""

    def __init__(self, status: int, body: Any) -> None:
        super().__init__(f"HTTP {status}: {body}")
        self.status = status
        self.body = body


def configured_port() -> int:
    """``server.port`` from the settings; the default when the config cannot be read."""
    try:
        return config.load().server.port
    except Exception:
        return DEFAULT_PORT


def base_url(port: int | None = None) -> str:
    return f"http://127.0.0.1:{configured_port() if port is None else port}"


def settings_url() -> str:
    """The settings page with the UI token in the fragment (it never reaches a server log)."""
    return f"{base_url()}/ui/#token={auth.ui_token()}"


def call(
    method: str,
    path: str,
    *,
    port: int | None = None,
    token: str | None = None,
    body: Any = None,
    timeout: float = 5.0,
) -> Any:
    """JSON request to the daemon. Raises :class:`DaemonError` for an error status and
    ``OSError`` when nothing answers."""
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(base_url(port) + path, data=data, method=method)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        raw_error = exc.read()
        try:
            detail: Any = json.loads(raw_error)
        except ValueError:
            detail = raw_error.decode("utf-8", errors="replace")
        raise DaemonError(exc.code, detail) from None
    except urllib.error.URLError as exc:
        raise OSError(str(exc.reason)) from exc
    return json.loads(raw) if raw else None


def health(port: int | None = None, timeout: float = 1.0) -> dict | None:
    """The daemon's ``/v1/health`` answer, or None when nothing pleed-like is listening."""
    try:
        answer = call("GET", "/v1/health", port=port, timeout=timeout)
    except (OSError, DaemonError, ValueError):
        return None
    return answer if isinstance(answer, dict) and answer.get("ok") is True else None
