"""Browser detection against fixture trees (never the real machine) and the id table."""

from __future__ import annotations

import os
import plistlib
from pathlib import Path

import pytest

from pleed import browsers


def make_app(root: Path, folder: str, bundle_id: str) -> Path:
    app = root / folder
    (app / "Contents").mkdir(parents=True)
    (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": bundle_id}))
    return app


def touch(path: Path, executable: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("")
    if executable:
        path.chmod(0o755)
    return path


def test_detect_browsers_macos_fixture_tree(tmp_path):
    system_apps = tmp_path / "Applications"
    user_apps = tmp_path / "home" / "Applications"
    chrome = make_app(system_apps, "Google Chrome.app", "com.google.Chrome")
    make_app(system_apps, "Safari.app", "com.apple.Safari")  # not supported: ignored
    make_app(system_apps, "Notes.app", "com.apple.Notes")
    zen = make_app(user_apps, "Zen.app", "app.zen-browser.zen")
    renamed = make_app(system_apps, "My Fox.app", "org.mozilla.firefox")  # found by bundle id, not by name
    (system_apps / "Broken.app").mkdir()  # no Info.plist
    junk = make_app(system_apps, "Junk.app", "x")
    (junk / "Contents" / "Info.plist").write_text("<plist><dict>\n<key>oops")  # malformed: skipped, not fatal
    make_app(user_apps, "Google Chrome.app", "com.google.Chrome")  # second copy: the first root wins

    found = browsers.detect("Darwin", roots=[system_apps, user_apps])

    assert [(b.id, b.family, b.app_path) for b in found] == [
        ("chrome", "chromium", chrome),
        ("firefox", "firefox", renamed),
        ("zen", "firefox", zen),
    ]
    assert found[0].name == "Google Chrome"


def test_detect_macos_every_known_bundle_id(tmp_path):
    ids = {
        "chrome": "com.google.Chrome",
        "edge": "com.microsoft.edgemac",
        "brave": "com.brave.Browser",
        "arc": "company.thebrowser.Browser",
        "vivaldi": "com.vivaldi.Vivaldi",
        "opera": "com.operasoftware.Opera",
        "chromium": "org.chromium.Chromium",
        "yandex": "ru.yandex.desktop.yandex-browser",
        "firefox": "org.mozilla.firefox",
        "firefox-dev": "org.mozilla.firefoxdeveloperedition",
        "firefox-nightly": "org.mozilla.nightly",
        "zen": "app.zen-browser.zen",
        "librewolf": "io.gitlab.librewolf-community",
        "floorp": "one.ablaze.floorp",
    }
    assert set(ids) == set(browsers.known_ids())
    for browser_id, bundle in ids.items():
        make_app(tmp_path, f"{browser_id}.app", bundle)
    found = browsers.detect("Darwin", roots=[tmp_path])
    assert [b.id for b in found] == browsers.known_ids()  # fixed order: chromium family first


def test_detect_macos_missing_folders_is_empty(tmp_path):
    assert browsers.detect("Darwin", roots=[tmp_path / "nope"]) == []


def test_detect_windows_fixture_tree(tmp_path):
    pf, pf86, local = tmp_path / "pf", tmp_path / "pf86", tmp_path / "local"
    chrome = touch(pf / "Google/Chrome/Application/chrome.exe")
    brave = touch(local / "BraveSoftware/Brave-Browser/Application/brave.exe")
    zen = touch(pf / "Zen Browser/zen.exe")
    touch(pf86 / "Mozilla Firefox/firefox.exe")
    env = {"ProgramFiles": str(pf), "ProgramFiles(x86)": str(pf86), "LocalAppData": str(local)}

    found = browsers.detect("Windows", env=env)

    assert [(b.id, b.app_path) for b in found] == [
        ("chrome", chrome),
        ("brave", brave),
        ("firefox", pf86 / "Mozilla Firefox/firefox.exe"),
        ("zen", zen),
    ]


def test_detect_windows_without_env_roots_is_empty():
    assert browsers.detect("Windows", env={}) == []


@pytest.mark.skipif(os.name == "nt", reason="Windows has no executable bit: every file counts")
def test_detect_linux_fixture_tree(tmp_path):
    bin_dir = tmp_path / "usr-bin"
    chromium = touch(bin_dir / "chromium", executable=True)
    firefox = touch(bin_dir / "firefox", executable=True)
    touch(bin_dir / "vivaldi")  # present but not executable: ignored
    touch(bin_dir / "brave-browser", executable=True)

    found = browsers.detect("Linux", roots=[bin_dir])

    assert [(b.id, b.app_path) for b in found] == [
        ("brave", bin_dir / "brave-browser"),
        ("chromium", chromium),
        ("firefox", firefox),
    ]


def test_detect_linux_reads_path_from_env(tmp_path):
    bin_dir = tmp_path / "somewhere"
    zen = touch(bin_dir / "zen-browser", executable=True)
    found = browsers.detect("Linux", env={"PATH": str(bin_dir)})
    assert zen in [b.app_path for b in found]


def test_by_id_and_extensions_urls():
    assert browsers.by_id("Zen").family == "firefox"
    assert browsers.by_id("nope") is None
    urls = {i: browsers.by_id(i).extensions_url for i in browsers.known_ids()}
    assert urls["chrome"] == "chrome://extensions"
    assert urls["edge"] == "edge://extensions"
    assert urls["brave"] == "brave://extensions"
    assert urls["arc"] == "arc://extensions"
    assert urls["vivaldi"] == "vivaldi://extensions"
    assert urls["opera"] == "opera://extensions"
    assert urls["yandex"] == "browser://extensions"
    assert urls["chromium"] == "chrome://extensions"
    assert {urls[i] for i in ("firefox", "zen", "librewolf", "floorp")} == {
        "about:debugging#/runtime/this-firefox"
    }


def test_family_split():
    chromium = {"chrome", "edge", "brave", "arc", "vivaldi", "opera", "chromium", "yandex"}
    for browser_id in browsers.known_ids():
        expected = "chromium" if browser_id in chromium else "firefox"
        assert browsers.by_id(browser_id).family == expected, browser_id


def test_unsigned_permanent_flags():
    permanent = {i for i in browsers.known_ids() if browsers.by_id(i).unsigned_permanent}
    assert permanent == {"zen", "librewolf", "floorp", "firefox-dev", "firefox-nightly"}
    assert not browsers.by_id("firefox").unsigned_permanent
    assert not browsers.by_id("chrome").unsigned_permanent
    # Zen is built without required signing: no about:config change; the others need it
    assert not browsers.by_id("zen").needs_signatures_pref
    assert all(browsers.by_id(i).needs_signatures_pref for i in permanent - {"zen"})


def test_default_browser_on_macos_from_launch_services(tmp_path):
    prefs = tmp_path / "launchservices.plist"
    handlers = [
        {"LSHandlerURLScheme": "mailto", "LSHandlerRoleAll": "com.apple.mail"},
        {"LSHandlerURLScheme": "https", "LSHandlerRoleAll": "App.Zen-Browser.Zen"},
    ]
    prefs.write_bytes(plistlib.dumps({"LSHandlers": handlers}))
    assert browsers.default_browser_id("Darwin", launch_services=prefs) == "zen"
    assert browsers.default_browser_id("Darwin", launch_services=tmp_path / "missing.plist") is None


def test_default_browser_on_linux_from_xdg_settings():
    assert browsers.default_browser_id("Linux", xdg=lambda: "google-chrome.desktop\n") == "chrome"
    assert browsers.default_browser_id("Linux", xdg=lambda: "firefox.desktop") == "firefox"
    assert browsers.default_browser_id("Linux", xdg=lambda: "") is None
    assert browsers.default_browser_id("Windows", progid=lambda: "") is None
    assert browsers.default_browser_id("Windows", progid=lambda: "ChromeHTML") == "chrome"
    assert browsers.default_browser_id("Windows", progid=lambda: "MSEdgeHTM") == "edge"
    assert browsers.default_browser_id("Windows", progid=lambda: "FirefoxURL-308046B0AF4A39CB") == "firefox"
    assert browsers.default_browser_id("Windows", progid=lambda: "YandexHTML") == "yandex"
    assert browsers.default_browser_id("Windows", progid=lambda: "IE.HTTPS") is None
