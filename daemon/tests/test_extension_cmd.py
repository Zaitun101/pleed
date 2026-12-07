"""``pleed extension``: copies the bundled build, reveals it, prints steps; the OS is a fake runner."""

from __future__ import annotations

import json
import os
import shutil
import tomllib
import zipfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pleed import browsers, cli_extension, config, extension_install, paths
from pleed.cli import app

runner = CliRunner()


@pytest.fixture
def bundle(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "extension_dist"
    for target, key in (("chrome", "key"), ("firefox", "browser_specific_settings")):
        (root / target).mkdir(parents=True)
        (root / target / "manifest.json").write_text(json.dumps({"name": "pleed", key: 1}))
        (root / target / "background.js").write_text("// background")
    (root / "firefox" / "sub").mkdir()
    (root / "firefox" / "sub" / "x.txt").write_text("nested")
    (root / "VERSION").write_text("0.1.0\n")
    monkeypatch.setattr(extension_install, "bundle_dir", lambda: root)
    return root


@pytest.fixture
def ran(monkeypatch) -> list[list[str] | str]:
    calls: list[list[str] | str] = []
    monkeypatch.setattr(
        cli_extension,
        "_RUN",
        lambda command: calls.append(command if isinstance(command, str) else list(command)) or True,
    )
    return calls


@pytest.fixture
def mac_with(monkeypatch, tmp_path):
    """Pretend macOS with the given (id, app name) browsers installed."""

    def install(*ids: str) -> dict[str, Path]:
        apps = {}
        for browser_id in ids:
            apps[browser_id] = tmp_path / "Applications" / f"{browser_id}.app"
        found = [browsers.Browser(i, browsers.by_id(i).name, browsers.by_id(i).family, apps[i]) for i in ids]
        monkeypatch.setattr(browsers, "detect", lambda *a, **k: found)
        monkeypatch.setattr(browsers, "current_system", lambda: "Darwin")
        monkeypatch.setattr(browsers, "default_browser_id", lambda *a, **k: None)
        return apps

    return install


def set_language(value: str) -> None:
    settings = config.load()
    settings.general.ui_language = value
    config.save(settings)


def test_chrome_opens_only_the_store(ran, mac_with):
    apps = mac_with("chrome")
    result = runner.invoke(app, ["extension"])
    url = extension_install.CHROME_STORE_URL
    assert result.exit_code == 0, result.output
    assert ran == [["open", "-a", str(apps["chrome"]), url]]
    assert url in result.output and "pleed pair" in result.output
    assert "Developer mode" not in result.output
    assert not (paths.data_dir() / "extension").exists()


def test_extension_open_copies_and_prints_steps(bundle, ran, mac_with):
    apps = mac_with("chrome")
    result = runner.invoke(app, ["extension", "open", "--unpacked", "--browser", "chrome"])

    assert result.exit_code == 0, result.output
    folder = paths.data_dir() / "extension" / "chromium"
    assert (folder / "manifest.json").is_file()
    assert json.loads((folder / "manifest.json").read_text())["key"] == 1  # the chrome build
    assert not (folder / "sub").exists()
    out = result.output
    assert str(folder) in out
    assert "chrome://extensions" in out
    assert "Developer mode" in out and "Load unpacked" in out
    assert "pleed pair" in out
    assert "1. " in out and "2. " in out and "3. " in out and "4. " in out and "5. " in out
    assert "Cmd+Shift+G" in out  # ~/Library is hidden in the Load-unpacked dialog
    assert "Pin pleed" in out
    assert ["open", "-R", str(folder)] in ran
    assert ["open", "-a", str(apps["chrome"])] in ran
    assert "Zen" not in out and ".xpi" not in out  # nothing about the other family


def test_extension_open_zen_makes_xpi_and_needs_no_pref(bundle, ran, mac_with):
    mac_with("zen")
    result = runner.invoke(app, ["extension", "open", "--unpacked", "--browser", "zen"])

    assert result.exit_code == 0, result.output
    folder = paths.data_dir() / "extension" / "firefox"
    xpi = paths.data_dir() / "extension" / "pleed.xpi"
    assert json.loads((folder / "manifest.json").read_text())["browser_specific_settings"] == 1
    with zipfile.ZipFile(xpi) as archive:
        names = archive.namelist()
    assert names[0] == "manifest.json"
    assert sorted(names) == ["background.js", "manifest.json", "sub/x.txt"]
    out = result.output
    assert str(folder / "manifest.json") in out and str(xpi) in out
    assert "about:debugging#/runtime/this-firefox" in out
    assert "Load Temporary Add-on" in out and "gone after the browser restarts" in out
    assert "1. Zen accepts unsigned extensions" in out  # the permanent install is the numbered path
    assert "Install Add-on From File" in out
    assert "2. Pair" in out and "3. " not in out
    assert "Only to try it" in out  # the temporary load is an aside, not a step
    assert "xpinstall" not in out and "about:config" not in out


@pytest.mark.parametrize("browser_id", ["librewolf", "floorp", "firefox-dev", "firefox-nightly"])
def test_extension_open_unsigned_browsers_get_the_pref_and_the_xpi(bundle, ran, mac_with, browser_id):
    mac_with(browser_id)
    result = runner.invoke(app, ["extension", "open", "--unpacked", "-b", browser_id])
    assert result.exit_code == 0, result.output
    out = result.output
    xpi = paths.data_dir() / "extension" / "pleed.xpi"
    assert xpi.is_file() and str(xpi) in out
    assert "about:config" in out and "xpinstall.signatures.required" in out
    assert "Install Add-on From File" in out
    assert "Zen accepts" not in out
    assert "1. For a permanent install" in out and "2. Open about:addons" in out and "3. Pair" in out


def test_extension_open_release_firefox_gets_temporary_steps_only(bundle, ran, mac_with):
    mac_with("firefox")
    result = runner.invoke(app, ["extension", "open", "--unpacked", "-b", "firefox"])
    assert result.exit_code == 0, result.output
    out = result.output
    assert "Load Temporary Add-on" in out
    assert "xpinstall" not in out and "about:config" not in out
    assert "Install Add-on From File" not in out and ".xpi" not in out
    assert "only if it is signed" in out
    assert not (paths.data_dir() / "extension" / "pleed.xpi").exists()
    assert "pleed pair" in out


def test_extension_open_firefox_family_in_russian(bundle, ran, mac_with):
    set_language("ru")
    mac_with("zen", "librewolf", "firefox")
    zen = runner.invoke(app, ["extension", "open", "--unpacked", "-b", "zen"]).output
    assert "Zen принимает неподписанные расширения" in zen and "xpinstall" not in zen
    wolf = runner.invoke(app, ["extension", "open", "--unpacked", "-b", "librewolf"]).output
    assert "xpinstall.signatures.required в false" in wolf and "Установить дополнение из файла" in wolf
    release = runner.invoke(app, ["extension", "open", "--unpacked", "-b", "firefox"]).output
    assert "Загрузить временное дополнение" in release
    assert "xpinstall" not in release and "только если оно подписано" in release
    assert "Load Temporary" not in release


def test_steps_unknown_language_falls_back_to_english(bundle, tmp_path):
    installed = extension_install.install("chromium", bundle=bundle, destination=tmp_path / "dest")
    lines = extension_install.steps(browsers.by_id("chrome"), installed, "xx")
    assert any("Load unpacked" in line for line in lines)


@pytest.mark.parametrize(
    ("system", "setup"),
    [("Windows", "win"), ("Linux", "linux")],
)
def test_extension_pick_uses_detection_on_windows_and_linux(
    bundle, ran, monkeypatch, tmp_path, system, setup
):
    if setup == "win":
        exe = tmp_path / "pf" / "Google" / "Chrome" / "Application" / "chrome.exe"
        env = {"ProgramFiles": str(tmp_path / "pf")}
        real_detect = browsers.detect
        monkeypatch.setattr(browsers, "detect", lambda *a, **k: real_detect("Windows", env=env))
    else:
        exe = tmp_path / "bin" / "google-chrome"
        real_detect = browsers.detect
        monkeypatch.setattr(browsers, "detect", lambda *a, **k: real_detect("Linux", roots=[exe.parent]))
    exe.parent.mkdir(parents=True)
    exe.write_text("")
    exe.chmod(0o755)
    monkeypatch.setattr(browsers, "current_system", lambda: system)
    monkeypatch.setattr(browsers, "default_browser_id", lambda *a, **k: None)

    result = runner.invoke(app, ["extension", "open"])

    assert result.exit_code == 0, result.output
    assert extension_install.CHROME_STORE_URL in result.output
    assert ran == [[str(exe), extension_install.CHROME_STORE_URL]]


def test_extension_open_in_russian(bundle, ran, mac_with):
    mac_with("edge")
    set_language("ru")
    result = runner.invoke(app, ["extension", "open", "--browser", "edge"])
    assert result.exit_code == 0, result.output
    assert "edge://extensions" in result.output
    assert "Режим разработчика" in result.output
    assert "Developer mode" not in result.output


def test_extension_open_auto_language_follows_the_system(bundle, ran, mac_with, monkeypatch):
    mac_with("chrome")
    monkeypatch.delenv("LC_ALL", raising=False)
    monkeypatch.delenv("LC_MESSAGES", raising=False)
    monkeypatch.setenv("LANG", "ru_RU.UTF-8")
    result = runner.invoke(app, ["extension", "open", "-b", "chrome"])
    assert "Установить" in result.output
    assert "Режим разработчика" not in result.output


def test_extension_bare_command_is_open(bundle, ran, mac_with):
    mac_with("brave")
    result = runner.invoke(app, ["extension"])
    assert result.exit_code == 0, result.output
    assert "brave://extensions" in result.output


def test_extension_without_a_known_default_takes_the_first_found(bundle, ran, mac_with):
    mac_with("arc", "zen")
    result = runner.invoke(app, ["extension", "open"])
    assert "arc://extensions" in result.output


def test_extension_takes_the_system_default_browser(bundle, ran, mac_with, monkeypatch):
    mac_with("chrome", "zen")
    monkeypatch.setattr(browsers, "default_browser_id", lambda *a, **k: "zen")
    result = runner.invoke(app, ["extension", "open"])
    assert result.exit_code == 0, result.output
    assert extension_install.signed_xpi_url("0.1.0") in result.output
    assert "chrome://extensions" not in result.output
    assert not (paths.data_dir() / "extension" / "firefox").exists()


def test_extension_browser_not_installed_still_prints_steps(bundle, ran, mac_with):
    mac_with("chrome")
    result = runner.invoke(app, ["extension", "open", "--browser", "vivaldi"])
    assert result.exit_code == 0, result.output
    assert "vivaldi://extensions" in result.output
    assert not any(c[:2] == ["open", "-a"] for c in ran)  # nothing to start


def test_extension_unknown_browser_and_none_found(bundle, ran, mac_with, monkeypatch):
    mac_with("chrome")
    result = runner.invoke(app, ["extension", "open", "--browser", "netscape"])
    assert result.exit_code == 1
    assert "unknown browser 'netscape'" in result.output
    monkeypatch.setattr(browsers, "detect", lambda *a, **k: [])
    result = runner.invoke(app, ["extension", "open"])
    assert result.exit_code == 1
    assert "--browser" in result.output


def test_extension_open_replaces_the_old_copy(bundle, ran, mac_with):
    mac_with("chrome")
    folder = paths.data_dir() / "extension" / "chromium"
    folder.mkdir(parents=True)
    (folder / "old.js").write_text("old")
    (bundle / "VERSION").write_text("0.2.0\n")
    result = runner.invoke(app, ["extension", "open", "--unpacked", "-b", "chrome"])
    assert result.exit_code == 0, result.output
    assert not (folder / "old.js").exists()
    assert "0.2.0" in result.output
    assert not list((paths.data_dir() / "extension").glob("*.new"))


def test_extension_path_prints_only_paths(bundle, ran, mac_with):
    mac_with("chrome", "zen")
    chrome = runner.invoke(app, ["extension", "path", "-b", "chrome"])
    assert chrome.output.strip() == str(paths.data_dir() / "extension" / "chromium")
    firefox = runner.invoke(app, ["extension", "path", "-b", "zen"])
    assert firefox.output.splitlines() == [
        str(paths.data_dir() / "extension" / "firefox"),
        str(paths.data_dir() / "extension" / "pleed.xpi"),
    ]
    assert ran == []  # path never touches the file manager or the browser


def test_missing_bundle_message_for_an_installed_package_says_reinstall(tmp_path, monkeypatch, ran, mac_with):
    mac_with("chrome")
    monkeypatch.setattr(
        extension_install, "bundle_dir", lambda: tmp_path / "site-packages" / "extension_dist"
    )
    monkeypatch.setattr(extension_install, "_repair_command", lambda: "uv tool install --force pleed")
    result = runner.invoke(app, ["extension", "open", "--unpacked", "-b", "chrome"])
    assert result.exit_code == 1
    assert "uv tool install --force pleed" in result.output
    assert "npm" not in result.output  # an installed package has no extension sources to build
    assert "Traceback" not in result.output
    assert ran == []
    set_language("ru")
    ru = runner.invoke(app, ["extension", "path", "-b", "chrome"])
    assert "Переустановите" in ru.output
    assert "uv tool install --force pleed" in ru.output


def test_missing_bundle_message_without_a_known_install_method():
    text = extension_install.bundle_missing_message(
        "en", bundle=Path("/x/extension_dist"), repair=lambda: None
    )
    assert "Reinstall it the same way you installed it." in text


def test_missing_bundle_message_in_a_checkout_says_rebuild(tmp_path):
    repo = tmp_path / "repo with space"
    (repo / "extension" / "scripts").mkdir(parents=True)
    (repo / "extension" / "scripts" / "bundle.mjs").write_text("")
    bundle = repo / "daemon" / "src" / "pleed" / "extension_dist"
    text = extension_install.bundle_missing_message("en", bundle=bundle, repair=lambda: "never used")
    assert f"cd '{repo / 'extension'}' && npm ci && node scripts/bundle.mjs" in text
    assert "never used" not in text
    ru = extension_install.bundle_missing_message("ru", bundle=bundle, repair=lambda: "never used")
    assert "собранного расширения" in ru
    assert "node scripts/bundle.mjs" in ru


def test_extension_path_for_release_firefox_prints_no_xpi(bundle, ran, mac_with):
    mac_with("firefox")
    out = runner.invoke(app, ["extension", "path", "-b", "firefox"]).output
    assert out.splitlines() == [str(paths.data_dir() / "extension" / "firefox")]


# ---- the swap: the old copy survives a failing step ----------------------------------------


def seed_old(root: Path) -> Path:
    folder = root / "chromium"
    folder.mkdir(parents=True)
    (folder / "old.js").write_text("old")
    return folder


def failing_rename(fail_on):
    real = os.replace
    calls: list[tuple[str, str]] = []

    def rename(src, dst):
        calls.append((Path(src).name, Path(dst).name))
        if fail_on(Path(src).name, Path(dst).name):
            raise OSError("simulated: folder in use")
        return real(src, dst)

    return rename, calls


def assert_old_intact(folder: Path):
    assert (folder / "old.js").read_text() == "old"
    assert not (folder / "manifest.json").exists()  # nothing of the new build leaked in
    root = folder.parent
    assert not (root / "chromium.new").exists()


def test_swap_failing_to_move_the_old_copy_aside_leaves_it_untouched(bundle, tmp_path, monkeypatch):
    dest = tmp_path / "dest"
    folder = seed_old(dest)
    rename, _ = failing_rename(lambda src, dst: (src, dst) == ("chromium", "chromium.old"))
    monkeypatch.setattr(extension_install, "_rename", rename)
    with pytest.raises(OSError, match="folder in use"):
        extension_install.install("chromium", bundle=bundle, destination=dest)
    assert_old_intact(folder)


def test_swap_failing_to_move_the_new_copy_in_restores_the_old_one(bundle, tmp_path, monkeypatch):
    dest = tmp_path / "dest"
    folder = seed_old(dest)
    rename, calls = failing_rename(lambda src, dst: (src, dst) == ("chromium.new", "chromium"))
    monkeypatch.setattr(extension_install, "_rename", rename)
    with pytest.raises(OSError, match="folder in use"):
        extension_install.install("chromium", bundle=bundle, destination=dest)
    assert ("chromium.old", "chromium") in calls
    assert_old_intact(folder)
    assert not (dest / "chromium.old").exists()


def test_failing_copy_leaves_the_old_copy_and_no_staging(bundle, tmp_path, monkeypatch):
    dest = tmp_path / "dest"
    folder = seed_old(dest)

    def boom(*args, **kwargs):
        raise OSError("simulated: disk full")

    monkeypatch.setattr(extension_install.shutil, "copytree", boom)
    with pytest.raises(OSError, match="disk full"):
        extension_install.install("chromium", bundle=bundle, destination=dest)
    assert_old_intact(folder)


def test_failing_cleanup_of_the_old_copy_does_not_fail_the_install(bundle, tmp_path, monkeypatch):
    dest = tmp_path / "dest"
    seed_old(dest)
    real = shutil.rmtree

    def rmtree(path, *args, **kwargs):
        if Path(path).name == "chromium.old":
            return None  # as if the delete silently failed
        return real(path, *args, **kwargs)

    monkeypatch.setattr(extension_install.shutil, "rmtree", rmtree)
    installed = extension_install.install("chromium", bundle=bundle, destination=dest)
    assert (installed.folder / "manifest.json").is_file()
    assert not (installed.folder / "old.js").exists()


def test_install_recovers_from_a_run_that_died_between_the_renames(bundle, tmp_path):
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / "chromium.old").mkdir()
    (dest / "chromium.old" / "old.js").write_text("old")  # target is missing: the old copy is the real one
    installed = extension_install.install("chromium", bundle=bundle, destination=dest)
    assert (installed.folder / "manifest.json").is_file()
    assert not (dest / "chromium.old").exists()


def test_cli_reports_a_failing_swap_without_a_traceback(bundle, ran, mac_with, monkeypatch):
    mac_with("chrome")
    seed_old(paths.data_dir() / "extension")
    rename, _ = failing_rename(lambda src, dst: src == "chromium")
    monkeypatch.setattr(extension_install, "_rename", rename)
    result = runner.invoke(app, ["extension", "open", "--unpacked", "-b", "chrome"])
    assert result.exit_code == 1
    assert "Could not install the extension" in result.output and "folder in use" in result.output
    assert "Traceback" not in result.output
    assert ran == []  # nothing revealed or started after a failure
    assert (paths.data_dir() / "extension" / "chromium" / "old.js").exists()
    set_language("ru")
    ru = runner.invoke(app, ["extension", "path", "-b", "chrome"])
    assert ru.exit_code == 1 and "Не удалось установить расширение" in ru.output


def test_a_failing_zip_does_not_hide_the_installed_folder(bundle, ran, mac_with, monkeypatch):
    mac_with("zen")

    def boom(folder, xpi):
        raise OSError("simulated: read-only")

    monkeypatch.setattr(extension_install, "_zip_xpi", boom)
    result = runner.invoke(app, ["extension", "open", "--unpacked", "-b", "zen"])
    assert result.exit_code == 0, result.output
    folder = paths.data_dir() / "extension" / "firefox"
    assert (folder / "manifest.json").is_file()
    assert "Could not write the .xpi (simulated: read-only)" in result.output
    assert "Install Add-on From File" not in result.output
    assert "Load Temporary Add-on" in result.output
    path = runner.invoke(app, ["extension", "path", "-b", "zen"])
    assert path.exit_code == 0 and path.output.strip() == str(folder)


def test_reveal_and_launch_per_os():
    calls: list[list[str] | str] = []

    def run(command):
        calls.append(command if isinstance(command, str) else list(command))
        return True

    folder = Path("/x/extension/chromium")
    chrome = browsers.Browser("chrome", "Google Chrome", "chromium", Path("/Apps/Chrome.app"))
    extension_install.reveal(folder, system="Darwin", run=run)
    extension_install.reveal(folder, system="Windows", run=run)
    extension_install.reveal(folder, system="Linux", run=run)
    extension_install.launch_browser(chrome, system="Darwin", run=run)
    extension_install.launch_browser(chrome, system="Linux", run=run)
    assert calls == [
        ["open", "-R", str(folder)],
        f'explorer /select,"{folder}"',
        ["xdg-open", str(folder)],
        ["open", "-a", str(chrome.app_path)],
        [str(chrome.app_path)],
    ]
    assert not extension_install.launch_browser(
        browsers.Browser("arc", "Arc", "chromium", None), system="Darwin", run=run
    )
    spaced = Path("/Users/Alex Example/AppData/Local/pleed/extension/chromium")
    calls.clear()
    extension_install.reveal(spaced, system="Windows", run=run)
    assert calls == [f'explorer /select,"{spaced}"']  # quoted inside, not as a whole


def test_run_command_reports_a_program_that_does_not_exist():
    assert extension_install.run_command(["/no/such/program-pleed"]) is False


def test_the_wheel_includes_the_bundled_extension():
    """uv_build packs everything under src/pleed unless told otherwise: nothing in pyproject may
    exclude extension_dist. The bundle is committed (a git install runs no Node build), so git must not
    ignore it; extension/tests/bundle.test.ts checks it matches a fresh build."""
    root = Path(__file__).resolve().parents[1]
    pyproject = tomllib.loads((root / "pyproject.toml").read_text())
    tool = pyproject.get("tool", {}).get("uv", {}).get("build-backend", {})
    assert pyproject["build-system"]["build-backend"] == "uv_build"
    for key in ("source-exclude", "wheel-exclude"):
        for pattern in tool.get(key, []):
            assert "extension_dist" not in pattern, f"{key} would drop the bundled extension: {pattern}"
    module_root = root / pyproject.get("tool", {}).get("uv", {}).get("build-backend", {}).get(
        "module-root", "src"
    )
    committed = module_root / "pleed" / "extension_dist"
    for needed in (
        "VERSION",
        "chrome/manifest.json",
        "firefox/manifest.json",
        "chrome/background.js",
        "chrome/BUILD",
    ):
        assert (committed / needed).is_file(), f"the committed bundle lacks {needed}"
    from pleed import extension_builds

    assert set(extension_builds.bundled(committed)) == {"chrome", "firefox"}  # doctor compares with these
    gitignore = (root.parent / ".gitignore").read_text().splitlines()
    assert not any("extension_dist" in line and not line.startswith("#") for line in gitignore)
    workflow = (root.parent / ".github" / "workflows" / "ci.yml").read_text()
    assert "scripts/bundle.mjs" in workflow


def test_refresh_rewrites_every_family_an_earlier_install_left(tmp_path):
    bundle = tmp_path / "bundle"
    for target in ("chrome", "firefox"):
        (bundle / target).mkdir(parents=True)
        (bundle / target / "manifest.json").write_text('{"v": 2}')
    (bundle / "VERSION").write_text("0.2.0")
    root = tmp_path / "extension"
    (root / "firefox").mkdir(parents=True)
    (root / "firefox" / "manifest.json").write_text('{"v": 1}')
    (root / extension_install.XPI_NAME).write_bytes(b"old")
    done = extension_install.refresh_installed(bundle=bundle, destination=root)
    assert [item.family for item in done] == ["firefox"]  # chromium was never installed here
    assert (root / "firefox" / "manifest.json").read_text() == '{"v": 2}'
    with zipfile.ZipFile(root / extension_install.XPI_NAME) as xpi:
        assert xpi.read("manifest.json") == b'{"v": 2}'
    assert not (root / "chromium").exists()


def test_refresh_does_nothing_without_an_earlier_install(tmp_path):
    assert extension_install.refresh_installed(bundle=tmp_path, destination=tmp_path / "none") == []


def test_the_file_dialog_hint_follows_the_system(tmp_path):
    chrome = browsers.by_id("chrome")
    installed = extension_install.Installed("chromium", tmp_path / "chromium", "1.0", None)
    for system, wanted in (("Darwin", "Cmd+Shift+G"), ("Windows", "Ctrl+L"), ("Linux", "Ctrl+L")):
        for lang in ("en", "ru"):
            text = "\n".join(extension_install.steps(chrome, installed, lang, system=system))
            assert wanted in text, (system, lang)
    windows = "\n".join(extension_install.steps(chrome, installed, "en", system="Windows"))
    assert "Cmd" not in windows and "AppData" in windows
