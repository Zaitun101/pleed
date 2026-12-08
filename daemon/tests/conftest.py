"""Shared fixtures: every test runs against a temp home and an in-memory keyring."""

from __future__ import annotations

import os
import time

import keyring
import pytest
from keyring.backend import KeyringBackend
from keyring.errors import PasswordDeleteError
from starlette.testclient import TestClient

from pleed import browser_profiles, config, engines, extension_install, paths
from pleed.server.app import create_app
from pleed.server.auth import PairingManager
from pleed.store import SessionStore

BASE = "http://127.0.0.1:47811"


class MemoryKeyring(KeyringBackend):
    """In-memory keyring backend; never touches the real OS keychain."""

    priority = 1  # type: ignore[assignment]

    def __init__(self) -> None:
        super().__init__()
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.store.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.store[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        try:
            del self.store[(service, username)]
        except KeyError:
            raise PasswordDeleteError(username) from None


@pytest.fixture(autouse=True)
def memory_keyring():
    previous = keyring.get_keyring()
    backend = MemoryKeyring()
    keyring.set_keyring(backend)
    yield backend
    keyring.set_keyring(previous)


@pytest.fixture(autouse=True)
def english_locale(monkeypatch):
    """Texts that follow the system locale (``ui_language = "auto"``) are English unless a test says so."""
    for name in ("LC_ALL", "LC_MESSAGES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LANG", "en_US.UTF-8")


@pytest.fixture(autouse=True)
def forget_codex_model_failures():
    """A failed `codex debug models` is remembered per process; no test inherits another's."""
    from pleed.refine import providers

    providers._codex_failed_at.clear()
    yield
    providers._codex_failed_at.clear()


@pytest.fixture(autouse=True)
def pleed_home(tmp_path, monkeypatch):
    home = tmp_path / "ct-home"
    monkeypatch.setenv("PLEED_HOME", str(home))
    return home


@pytest.fixture(autouse=True)
def no_release_downloads(monkeypatch):
    """No test downloads the signed Firefox build from GitHub; tests that need it fake ``_download``."""

    def offline(url: str, **kwargs) -> bytes | None:
        raise OSError(f"network is off in tests: {url}")

    monkeypatch.setattr(extension_install, "_download", offline)


@pytest.fixture(autouse=True)
def no_browser_profiles(monkeypatch):
    """No test reads the real browsers' profiles; tests that need an answer replace this one."""
    monkeypatch.setattr(browser_profiles, "pleed_installed", lambda *a, **k: None)


@pytest.fixture
def utc_zone():
    """Outputs format dates in the machine's zone: pin it to UTC (request it per module)."""
    if not hasattr(time, "tzset"):  # Windows: the tests build their dates in local time anyway
        yield
        return
    before = os.environ.get("TZ")
    os.environ["TZ"] = "UTC"
    time.tzset()
    yield
    if before is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = before
    time.tzset()


class ConfigProvider:
    load = staticmethod(config.load)
    save = staticmethod(config.save)


@pytest.fixture
def pairing() -> PairingManager:
    return PairingManager(paths.config_dir())


@pytest.fixture
def client(tmp_path, pairing) -> TestClient:
    app = create_app(
        SessionStore(tmp_path / "sessions"),
        ConfigProvider,
        pairing=pairing,
        engines_provider=lambda: engines.describe_all(config.load()),
        chrome_extension_id="",
    )
    return TestClient(app, base_url=BASE)


@pytest.fixture
def auth(pairing) -> dict[str, str]:
    return {"Authorization": f"Bearer {pairing.redeem(pairing.new_code())}"}
