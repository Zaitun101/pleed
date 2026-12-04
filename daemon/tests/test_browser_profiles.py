"""Reading a Firefox-family profile to tell whether pleed is installed there."""

from __future__ import annotations

import json
from pathlib import Path

from pleed.browser_profiles import pleed_installed  # the real one (conftest stubs the module attribute)


def profile(root: Path, name: str, addons: list[dict] | str) -> None:
    folder = root / name
    folder.mkdir(parents=True)
    body = addons if isinstance(addons, str) else json.dumps({"schemaVersion": 36, "addons": addons})
    (folder / "extensions.json").write_text(body)


MAC_ZEN = Path("Library/Application Support/zen/Profiles")


def test_installed_and_enabled_in_one_of_the_profiles(tmp_path):
    root = tmp_path / MAC_ZEN
    profile(root, "a.Default", [{"id": "uBlock0@raymondhill.net", "active": True}])
    profile(root, "b.Work", [{"id": "extension@pleed", "active": True}])
    assert pleed_installed("zen", system="Darwin", home=tmp_path) is True


def test_removed_or_disabled_is_not_installed(tmp_path):
    root = tmp_path / MAC_ZEN
    profile(root, "a.Default", [{"id": "uBlock0@raymondhill.net", "active": True}])
    profile(root, "b.Old", [{"id": "extension@pleed", "active": False}])
    assert pleed_installed("zen", system="Darwin", home=tmp_path) is False


def test_cannot_tell_without_profiles_or_for_chromium(tmp_path):
    assert pleed_installed("zen", system="Darwin", home=tmp_path) is None  # no profile folder
    profile(tmp_path / MAC_ZEN, "a.Default", "not json")
    assert pleed_installed("zen", system="Darwin", home=tmp_path) is None  # unreadable
    assert pleed_installed("chrome", system="Darwin", home=tmp_path) is None
    assert pleed_installed("zen", system="Linux", home=tmp_path) is None


def test_windows_profiles_are_under_appdata(tmp_path):
    profile(tmp_path / "Mozilla" / "Firefox" / "Profiles", "x.default-release", [{"id": "extension@pleed"}])
    assert pleed_installed("firefox", system="Windows", home=tmp_path, env={"APPDATA": str(tmp_path)}) is True
    assert pleed_installed("firefox", system="Windows", home=tmp_path, env={}) is None
