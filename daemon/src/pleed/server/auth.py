"""Pairing codes, bearer tokens and request-origin policy for the local API.

Pairing state lives in two files under the config directory, shared by every process: the CLI
mints codes (``pleed pair``) and UI tokens, the daemon redeems codes and checks tokens.

- ``pairing.json``: ``{"codes": [{"hash", "expires_at", "used"}]}``, sha256 of the 6-digit code.
- ``tokens.json``: ``{"tokens": [{"hash", "kind", "created_at", "expires_at"}]}``, sha256 of the
  32-byte URL-safe token. ``kind`` is ``extension`` (no expiry) or ``ui`` (1 hour).

Both files are written atomically with mode 0600. Plain tokens and codes are never stored.
A file that cannot be parsed counts as empty: access fails closed.

Concurrency: every read-modify-write of either file runs under a thread lock and a
cross-process file lock (``.pairing.lock`` next to the files), so the CLI (mint, revoke) and the
daemon (redeem) serialize: a revoked token can never be written back by a concurrent mint.
Reads (``valid``) take no lock; atomic replace gives them a consistent snapshot.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from pleed import _fs, paths

log = logging.getLogger(__name__)

CODE_TTL_S = 10 * 60
UI_TOKEN_TTL_S = 60 * 60
MAX_FAILED_REDEEMS = 10  # within CODE_TTL_S, then redeeming is locked until the window clears

LOCK_FILE = ".pairing.lock"
PAIRING_FILE = "pairing.json"
TOKENS_FILE = "tokens.json"

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "[::1]"})


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(a, b)


@contextmanager
def _file_lock(path: Path) -> Iterator[None]:
    """Exclusive cross-process lock on ``path`` (created if missing), held for the block.

    POSIX: ``flock``. Windows: ``msvcrt.locking`` on the file's first byte (a byte-range lock
    the OS drops when the handle closes or the process dies, like ``flock``), retried until free.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if os.name == "nt":
            _lock_windows(fd)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # closing the descriptor releases the lock


def _lock_windows(fd: int) -> None:
    """Block until this process holds the byte-range lock on byte 0 of ``fd``.

    ``LK_LOCK`` gives up after 10 one-second tries and raises; the holders here keep the lock for
    milliseconds, so a short non-blocking retry loop without a deadline is the closer match to
    ``flock``'s plain blocking wait.
    """
    import msvcrt

    while True:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return
        except OSError:
            time.sleep(0.01)


def _number(value: Any) -> float | None:
    """A finite number, or None for anything else (bad types in a hand-edited or damaged file)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if value == value else None  # NaN -> None


class PairingManager:
    """``clock`` returns epoch seconds."""

    def __init__(self, path_dir: Path | None = None, *, clock: Callable[[], float] = time.time) -> None:
        self.dir = Path(path_dir) if path_dir is not None else paths.config_dir()
        self._clock = clock
        self._lock = threading.Lock()
        self._failures: deque[float] = deque()

    # ---- codes -------------------------------------------------------------------------

    def new_code(self) -> str:
        """A fresh 6-digit single-use code, valid for 10 minutes."""
        code = f"{secrets.randbelow(1_000_000):06d}"
        now = self._clock()
        with self._exclusive():
            codes = [c for c in self._read(PAIRING_FILE, "codes") if self._live_code(c, now)]
            codes.append({"hash": _hash(code), "expires_at": now + CODE_TTL_S, "used": False})
            self._write(PAIRING_FILE, {"codes": codes})
        return code

    def locked(self) -> bool:
        """Too many wrong codes recently: redeeming is refused until the window clears."""
        with self._lock:
            return self._locked(self._clock())

    def redeem(self, code: str) -> str | None:
        """Exchange a valid unused code for an extension token. ``None`` if it is wrong,
        expired, used, or redeeming is locked."""
        now = self._clock()
        digest = _hash(code) if isinstance(code, str) else ""
        with self._exclusive():
            if self._locked(now):
                return None
            codes = self._read(PAIRING_FILE, "codes")
            match = next(
                (c for c in codes if _same(str(c.get("hash", "")), digest) and self._live_code(c, now)),
                None,
            )
            if match is None:
                self._failures.append(now)
                return None
            self._failures.clear()
            match["used"] = True
            self._write(PAIRING_FILE, {"codes": [c for c in codes if self._live_code(c, now)]})
            return self._mint("extension", None, now)

    # ---- tokens ------------------------------------------------------------------------

    def new_ui_token(self) -> str:
        """A token for the settings page, valid for 1 hour."""
        now = self._clock()
        with self._exclusive():
            return self._mint("ui", now + UI_TOKEN_TTL_S, now)

    def valid(self, token: str) -> bool:
        return self.token_kind(token) is not None

    def token_kind(self, token: str) -> str | None:
        """``extension`` or ``ui`` for a live token, else None."""
        if not isinstance(token, str) or not token:
            return None
        digest = _hash(token)
        now = self._clock()
        for t in self._read(TOKENS_FILE, "tokens"):
            if _same(str(t.get("hash", "")), digest) and self._live_token(t, now):
                return str(t.get("kind", ""))
        return None

    def extension_token_count(self) -> int:
        """How many browsers are paired (live ``extension`` tokens)."""
        now = self._clock()
        return sum(
            1
            for t in self._read(TOKENS_FILE, "tokens")
            if t.get("kind") == "extension" and self._live_token(t, now)
        )

    def extension_token_hashes(self) -> set[str]:
        """The sha256 digests of the live ``extension`` tokens (one per paired browser)."""
        now = self._clock()
        return {
            str(t.get("hash", ""))
            for t in self._read(TOKENS_FILE, "tokens")
            if t.get("kind") == "extension" and self._live_token(t, now)
        }

    def revoke_all(self) -> None:
        with self._exclusive():
            self._write(TOKENS_FILE, {"tokens": []})

    # ---- internals ---------------------------------------------------------------------

    @contextmanager
    def _exclusive(self) -> Iterator[None]:
        with self._lock, _file_lock(self.dir / LOCK_FILE):
            yield

    @staticmethod
    def _live_code(code: dict[str, Any], now: float) -> bool:
        expires = _number(code.get("expires_at"))
        return not code.get("used") and expires is not None and expires > now

    @staticmethod
    def _live_token(token: dict[str, Any], now: float) -> bool:
        """Entries whose fields do not parse are dead (fail closed)."""
        if token.get("expires_at") is None:
            return True
        expires = _number(token.get("expires_at"))
        return expires is not None and expires > now

    def _locked(self, now: float) -> bool:
        while self._failures and self._failures[0] <= now - CODE_TTL_S:
            self._failures.popleft()
        return len(self._failures) >= MAX_FAILED_REDEEMS

    def _mint(self, kind: str, expires_at: float | None, now: float) -> str:
        token = secrets.token_urlsafe(32)
        tokens = [t for t in self._read(TOKENS_FILE, "tokens") if self._live_token(t, now)]
        tokens.append({"hash": _hash(token), "kind": kind, "created_at": now, "expires_at": expires_at})
        self._write(TOKENS_FILE, {"tokens": tokens})
        return token

    def _read(self, name: str, key: str) -> list[dict[str, Any]]:
        try:
            data = json.loads((self.dir / name).read_text(encoding="utf-8"))
            entries = data[key]
        except FileNotFoundError:
            return []
        except (OSError, ValueError, KeyError, TypeError):
            log.warning("unreadable %s, treated as empty", name)
            return []
        return [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []

    def _write(self, name: str, data: dict[str, Any]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=f".{name}-", suffix=".tmp")  # mode 0600
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f)
            _fs.replace(tmp, self.dir / name)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


def ui_token(manager: PairingManager | None = None) -> str:
    """Mint a short-lived (1 h) token for the settings page; used by the CLI."""
    return (manager or PairingManager()).new_ui_token()


# ---- request policy --------------------------------------------------------------------


def host_allowed(host_header: str | None) -> bool:
    """Only loopback names: anything else is a DNS-rebinding attempt."""
    if not host_header:
        return False
    host = host_header.lower()
    if host.startswith("["):
        end = host.find("]")
        name = host[: end + 1] if end != -1 else ""
    else:
        name = host.split(":", 1)[0]
    return name in LOOPBACK_HOSTS


def origin_allowed(origin: str | None, host_header: str | None, chrome_extension_ids: Sequence[str]) -> bool:
    """CORS policy: no Origin (curl, CLI), one of the known Chrome extension ids, any Firefox
    extension, or the daemon's own origin (the ``/ui`` page). Everything else is refused."""
    if origin is None:
        return True
    if origin.startswith("moz-extension://") and len(origin) > len("moz-extension://"):
        return True
    if any(i and origin == f"chrome-extension://{i}" for i in chrome_extension_ids):
        return True
    return bool(host_header) and origin == f"http://{host_header}"


def bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, value = authorization.partition(" ")
    value = value.strip()
    return value if scheme.lower() == "bearer" and value else None
