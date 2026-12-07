"""Put the bundled extension where the user can load it, and say how.

The package carries the built extension (``extension_dist/``, made by ``extension/scripts/bundle.mjs``
and committed, so a git install has it without a Node.js build).
``install`` copies the right build to a stable folder under the data directory, so the path never
changes between upgrades and a browser pointed at it keeps working. Nothing here writes into a
browser profile: loading the extension is the user's step, and ``steps`` lists it.
"""

from __future__ import annotations

import contextlib
import io
import json
import shlex
import shutil
import subprocess
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

import httpx

from pleed import CHROME_STORE_EXTENSION_ID, _fs, browser_profiles, paths
from pleed import browsers as _browsers
from pleed import reveal as reveal_cmd
from pleed.browsers import Browser, Family

__all__ = [
    "CHROME_STORE_URL",
    "online_steps",
    "BundleMissing",
    "Installed",
    "Runner",
    "bundle_dir",
    "bundle_missing_message",
    "install_failed_message",
    "install",
    "launch_browser",
    "reveal",
    "run_command",
    "steps",
]

CHROME_STORE_URL = f"https://chromewebstore.google.com/detail/pleed/{CHROME_STORE_EXTENSION_ID}"
XPI_NAME = "pleed.xpi"
# The Firefox build signed by Mozilla (the addons.mozilla.org listing), published with every release:
# release Firefox keeps only signed extensions across restarts. Downloaded next to the folder.
SIGNED_XPI_NAME = "pleed-signed.xpi"
RELEASES_URL = "https://github.com/Zaitun101/pleed/releases/download"
GECKO_ID = "extension@pleed"
AMO_ADDON_URL = "https://addons.mozilla.org/api/v5/addons/addon/extension%40pleed/"
_SIGNED_MAX_BYTES = 32 * 1024 * 1024
_SIGNATURES = ("META-INF/mozilla.rsa", "META-INF/cose.sig")

# An argument list, or (Windows explorer only) one command line passed to CreateProcess as it is.
Runner = Callable[[Sequence[str] | str], bool]


class BundleMissing(Exception):
    """This copy of pleed has no built extension in it (deleted from a checkout, or a broken install)."""


@dataclass(frozen=True)
class Installed:
    family: Family
    folder: Path  # the unpacked build: load this one (Chromium) or its manifest.json (Firefox)
    version: str
    xpi: Path | None  # the same build zipped (only asked for where a permanent unsigned install works)
    xpi_error: str | None = None  # why the .xpi could not be made; the folder install still succeeded
    signed_xpi: Path | None = None  # Mozilla-signed .xpi of exactly this build (Firefox, when published)
    signed_note: str | None = None  # why there is none, when one was asked for (a "signed_notes" key)


def bundle_dir() -> Path:
    """Where the packaged build lives inside the installed ``pleed``."""
    return Path(str(resources.files("pleed").joinpath("extension_dist")))


def _checkout_root(bundle: Path) -> Path | None:
    """The repository folder when this pleed runs from a source checkout (``uv run``, an editable
    install), found by the bundling script next to the package; None for an installed package."""
    for parent in bundle.parents:
        if (parent / "extension" / "scripts" / "bundle.mjs").is_file():
            return parent
    return None


def _repair_command() -> str | None:
    """The command that reinstalls this pleed from where it came from: a uv tool from the source in
    its receipt, a pipx install with ``pipx reinstall``; None for anything else (no exact command)."""
    from pleed import install_method

    try:
        found = install_method.current_plan(None)
    except Exception:  # an odd environment must never break an error message
        return None
    if found.method == "uv-tool":
        return found.display()
    if found.method == "pipx":
        return "pipx reinstall pleed"
    return None


def bundle_missing_message(
    lang: str,
    *,
    bundle: Path | None = None,
    repair: Callable[[], str | None] | None = None,
) -> str:
    """What to do when the built extension is missing, for the way this copy was installed: rebuild it
    in a checkout, reinstall an installed package."""
    bundle = bundle if bundle is not None else bundle_dir()
    repair = repair if repair is not None else _repair_command
    root = _checkout_root(bundle)
    if root is not None:
        command = f"cd {shlex.quote(str(root / 'extension'))} && npm ci && node scripts/bundle.mjs"
        if lang == "ru":
            return (
                "В этой копии исходников pleed нет собранного расширения "
                f"(папка {bundle} удалена или не полная). Верните её из git или соберите заново:\n"
                f"  {command}\n(нужен Node.js; `npm ci` ставит зависимости сборки)."
            )
        return (
            "This pleed checkout has no built extension "
            f"(the folder {bundle} is missing or incomplete). Restore it from git or rebuild it:\n"
            f"  {command}\n(needs Node.js; `npm ci` installs the build dependencies)."
        )
    command = repair()
    if lang == "ru":
        how = f"Переустановите его:\n  {command}" if command else "Переустановите его так же, как ставили."
        return f"В установленном pleed нет файлов расширения (установка повреждена). {how}"
    how = f"Reinstall it:\n  {command}" if command else "Reinstall it the same way you installed it."
    return f"This installed pleed is missing its extension files (a broken install). {how}"


def _target(family: Family) -> str:
    return "chrome" if family == "chromium" else "firefox"


_rename = _fs.replace  # replaced in tests to force a failing step


def install_failed_message(error: Exception, lang: str) -> str:
    if lang == "ru":
        return f"Не удалось установить расширение: {error}. Закройте программы, держащие папку, и повторите."
    return f"Could not install the extension: {error}. Close whatever holds the folder and run it again."


def signed_xpi_url(version: str) -> str:
    """Where the release of ``version`` publishes the signed Firefox build."""
    return f"{RELEASES_URL}/v{version}/pleed-firefox-{version}.xpi"


def _http_get(
    url: str, *, transport: httpx.BaseTransport | None = None, timeout: float = 20.0
) -> bytes | None:
    """The body at ``url``, or None when nothing is published there (404). Raises on network trouble,
    another error status, or a body over the size limit. ``transport``: tests."""
    with (
        httpx.Client(transport=transport, follow_redirects=True, timeout=timeout) as http,
        http.stream("GET", url) as response,
    ):
        if response.status_code == 404:
            return None
        response.raise_for_status()
        body = bytearray()
        for chunk in response.iter_bytes():
            body += chunk
            if len(body) > _SIGNED_MAX_BYTES:
                raise ValueError(f"more than {_SIGNED_MAX_BYTES} bytes")
        return bytes(body)


_download = _http_get  # replaced in tests: no test reaches GitHub


def _signed_problem(data: bytes, build: str) -> str | None:
    """Why ``data`` is not the signed .xpi of ``build``, as a ``signed_notes`` key (None when it is).
    Firefox checks the signature itself on install; this only makes sure it is the build this daemon
    expects."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = set(archive.namelist())
            if not any(name in names for name in _SIGNATURES):
                return "not_signed"
            if "BUILD" not in names or archive.read("BUILD").decode("utf-8", "replace").strip() != build:
                return "other_build"
            manifest = json.loads(archive.read("manifest.json"))
        gecko = manifest.get("browser_specific_settings", {}).get("gecko", {})
        extension_id = gecko.get("id")
    except Exception:  # any broken file (bad zip, bad JSON, odd shapes) is just not this extension
        return "not_extension"
    if extension_id != GECKO_ID:
        return "other_extension"
    return None


def _valid_signed(path: Path, build: str) -> bool:
    try:
        return path.is_file() and _signed_problem(path.read_bytes(), build) is None
    except OSError:
        return False


def _remove(path: Path) -> None:
    with contextlib.suppress(OSError):  # held open (Windows): the next run replaces or removes it
        path.unlink(missing_ok=True)


def _fetch_signed(version: str, build: str, target: Path) -> tuple[Path | None, str | None]:
    """The signed build of ``version`` at ``target``: kept when it already is ``build``, else
    downloaded; when there is none, a stale ``target`` is removed and the reason returned. Never
    raises: no signed file only means the unsigned paths are shown."""
    if _valid_signed(target, build):
        return target, None
    url = signed_xpi_url(version)
    try:
        data = _download(url)
    except (OSError, httpx.HTTPError, ValueError):
        data, note = None, "download_failed"
    else:
        note = None if data is not None else "not_published"
    if data is not None:
        note = _signed_problem(data, build)
    if note is not None:
        _remove(target)
        return None, note
    assert data is not None
    tmp = target.with_suffix(".xpi.tmp")
    try:
        tmp.write_bytes(data)
        tmp.replace(target)
    except OSError:
        _remove(tmp)
        return None, "save_failed"
    return target, None


def install(
    family: Family,
    *,
    make_xpi: bool = False,
    signed: bool = False,
    bundle: Path | None = None,
    destination: Path | None = None,
) -> Installed:
    """Copy the build for ``family`` to ``<data>/extension/<family>/`` (replacing the old one).

    The old copy is never deleted before the new one is in place: the new build is copied next to
    it, the old folder is renamed aside, the new one renamed in, and only then is the old one
    removed. A failing step puts the old copy back and raises ``OSError``. ``make_xpi`` also zips the
    Firefox build; a zip that fails does not undo the install (``Installed.xpi_error`` says why).
    ``signed`` (Firefox family) also downloads the Mozilla-signed .xpi of this build from the release
    of this version; when there is none, ``Installed.signed_note`` says why and nothing else changes.
    """
    bundle = bundle if bundle is not None else bundle_dir()
    source = bundle / _target(family)
    if not (source / "manifest.json").is_file():
        raise BundleMissing(str(bundle))
    root = destination if destination is not None else paths.data_dir() / "extension"
    target = root / family
    staging = root / f"{family}.new"
    old = root / f"{family}.old"
    root.mkdir(parents=True, exist_ok=True)
    if old.exists() and not target.exists():  # an earlier run died between its two renames
        _rename(old, target)
    shutil.rmtree(old, ignore_errors=True)
    shutil.rmtree(staging, ignore_errors=True)
    try:
        shutil.copytree(source, staging)
    except OSError:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    had_old = target.exists()
    try:
        if had_old:
            _rename(target, old)
        try:
            _rename(staging, target)
        except OSError:
            if had_old:
                _rename(old, target)
            raise
    except OSError:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    shutil.rmtree(old, ignore_errors=True)  # best effort: a leftover is cleaned by the next run
    version_file = bundle / "VERSION"
    version = version_file.read_text(encoding="utf-8").strip() if version_file.is_file() else "unknown"
    xpi: Path | None = None
    xpi_error: str | None = None
    if make_xpi and family == "firefox":
        try:
            xpi = _zip_xpi(target, root / XPI_NAME)
        except OSError as exc:
            xpi_error = str(exc)
    signed_xpi: Path | None = None
    signed_note: str | None = None
    build_file = source / "BUILD"
    if signed and family == "firefox":
        if build_file.is_file() and version != "unknown":
            build = build_file.read_text(encoding="utf-8").strip()
            signed_xpi, signed_note = _fetch_signed(version, build, root / SIGNED_XPI_NAME)
        else:
            signed_note = "no_build"
    return Installed(family, target, version, xpi, xpi_error, signed_xpi, signed_note)


def refresh_installed(*, bundle: Path | None = None, destination: Path | None = None) -> list[Installed]:
    """Re-copy this version's build over every family already installed under ``<data>/extension/``
    (rewrite ``pleed.xpi`` where one was written before, and fetch the signed Firefox build of this
    version). Nothing installed: nothing done.
    An upgrade calls this so a browser that loads the folder (or the .xpi) gets the new build on reload."""
    root = destination if destination is not None else paths.data_dir() / "extension"
    families: tuple[Family, ...] = ("chromium", "firefox")
    done: list[Installed] = []
    for family in families:
        if not (root / family).is_dir():
            continue
        make_xpi = family == "firefox" and (root / XPI_NAME).exists()
        signed = family == "firefox"  # a Firefox-family install always prefers the signed build
        done.append(install(family, make_xpi=make_xpi, signed=signed, bundle=bundle, destination=root))
    return done


def _zip_xpi(folder: Path, xpi: Path) -> Path:
    """A zip of the Firefox build with manifest.json at its root (what an .xpi is)."""
    files = sorted(p for p in folder.rglob("*") if p.is_file())
    files.sort(key=lambda p: p.name != "manifest.json")  # manifest first, by convention
    tmp = xpi.with_suffix(".xpi.tmp")
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as archive:
            for file in files:
                archive.write(file, file.relative_to(folder).as_posix())
        tmp.replace(xpi)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise
    return xpi


# ---- OS actions, all through one injectable runner --------------------------------------


def run_command(command: Sequence[str] | str) -> bool:
    """Start ``command`` without waiting for it (a browser stays open for hours). True if it started."""
    try:
        subprocess.Popen(  # noqa: S603 - fixed commands built here, never a shell
            command if isinstance(command, str) else list(command),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return False
    return True


def reveal(folder: Path, *, system: str, run: Runner) -> bool:
    """Show ``folder`` in the file manager."""
    if system == "Darwin":
        return run(["open", "-R", str(folder)])
    if system == "Windows":  # one command string: explorer parses its own command line (see reveal.py)
        try:
            return run(reveal_cmd.command(folder, "win32"))
        except reveal_cmd.RevealError:
            return False
    return run(["xdg-open", str(folder)])


def launch_browser(browser: Browser, *, system: str, run: Runner, target: Path | str | None = None) -> bool:
    """Open the browser itself. Its extensions page cannot be opened by URL from outside on most
    browsers (``chrome://`` and ``about:`` are refused), so the user pastes the address.
    ``target`` may be a store URL or a signed .xpi."""
    if browser.app_path is None:
        return False
    extra = [str(target)] if target is not None else []
    if system == "Darwin":
        return run(["open", "-a", str(browser.app_path), *extra])
    return run([str(browser.app_path), *extra])


# ---- the steps the user follows ---------------------------------------------------------

_TEXT = {
    "en": {
        "firefox_link": "Open this link in {name} and choose «Add» to install pleed.",
        "firefox_installed": "pleed is installed in {name}. For another profile, open this link there.",
        "chrome_store": "In Chrome, open the store page and click «Add to Chrome».",
        "chromium": [
            "Open {url} in {name}: paste it into the address bar.",
            "Turn on «Developer mode» (the switch on that page).",
            "Press «Load unpacked» and choose this folder:\n   {folder}\n   {dialog_hint}",
            "Pin pleed: the puzzle icon in the toolbar, then the pin next to pleed.",
        ],
        "firefox_temp": [
            "Open {url} in {name}: paste it into the address bar.",
            "Press «Load Temporary Add-on…» and choose this file:\n   {manifest}\n"
            "   A temporary add-on is gone after the browser restarts; repeat this step then.",
        ],
        "firefox_pref": (
            "For a permanent install, open about:config and set xpinstall.signatures.required to false."
        ),
        "firefox_install": (
            "Open about:addons, press the gear, «Install Add-on From File…» and choose:\n   {xpi}"
        ),
        "firefox_zen": (
            "Zen accepts unsigned extensions, so it can be installed for good: open about:addons, "
            "press the gear, «Install Add-on From File…» and choose:\n   {xpi}"
        ),
        "firefox_signed": (
            "Open about:addons, press the gear, «Install Add-on From File…» and choose:\n   {signed_xpi}\n"
            "   It is signed by Mozilla, so it stays after the browser restarts."
        ),
        "firefox_signed_prompt": (
            "{name} asks «Add pleed?»: press «Add».\n"
            "   No prompt? Open about:addons, press the gear, «Install Add-on From File…» and choose:\n"
            "   {signed_xpi}\n   It is signed by Mozilla, so it stays after the browser restarts."
        ),
        "firefox_release": (
            "{name} keeps an extension for good only if it is signed, and the signed build of this version "
            "is not available ({signed_note}). Zen, LibreWolf, Floorp, Firefox Developer Edition and "
            "Nightly accept unsigned ones."
        ),
        "firefox_try": (
            "Only to try it: open {url}, press «Load Temporary Add-on…» and choose {manifest} "
            "(gone after the browser restarts)."
        ),
        "xpi_failed": "Could not write the .xpi ({error}); the unpacked folder above is installed.",
        "pair": ("Pair: run `pleed pair`, open the pleed icon in the toolbar and enter the 6-digit code."),
        "head": "pleed extension {version} for {name} ({family})",
        "folder": "Folder: {folder}",
        "xpi": "Zipped build (.xpi): {xpi}",
        "revealed": "The folder is open in your file manager.",
        "launched": "{name} was started.",
        "reload": "If the extension was loaded before, reload it in {name} to pick up this version.",
        "families": {"chromium": "Chromium family", "firefox": "Firefox family"},
        "signed_notes": {
            "not_asked": "not looked for",
            "not_published": "this copy of pleed is newer than the last release",
            "download_failed": "could not download it",
            "save_failed": "could not save it",
            "not_signed": "the downloaded file is not signed",
            "other_build": "the release holds another build",
            "not_extension": "the downloaded file is not an extension",
            "other_extension": "the downloaded file is another extension",
            "no_build": "this copy of pleed has no build id",
        },
        # The folder is hidden in the file dialog (Library on a Mac, AppData on Windows): paste it.
        "dialog_hint": {
            "Darwin": "The folder is hidden in the dialog: press Cmd+Shift+G and paste the path.",
            "Windows": "AppData is hidden in the dialog: paste the path into its address bar (Ctrl+L).",
            "Linux": "In the dialog, press Ctrl+L and paste the path.",
        },
    },
    "ru": {
        "firefox_link": "Откройте ссылку в {name} и нажмите «Добавить», чтобы установить pleed.",
        "firefox_installed": "В {name} уже есть pleed. Для другого профиля откройте ссылку в нём.",
        "chrome_store": "Откройте страницу магазина в Chrome и нажмите «Установить».",
        "chromium": [
            "Откройте {url} в {name}: вставьте адрес в адресную строку.",
            "Включите «Режим разработчика» (переключатель на этой странице).",
            "Нажмите «Загрузить распакованное расширение» и выберите папку:\n   {folder}\n   {dialog_hint}",
            "Закрепите pleed: значок пазла на панели браузера, затем булавка рядом с pleed.",
        ],
        "firefox_temp": [
            "Откройте {url} в {name}: вставьте адрес в адресную строку.",
            "Нажмите «Загрузить временное дополнение…» и выберите файл:\n   {manifest}\n"
            "   Временное дополнение пропадает после перезапуска браузера; тогда повторите этот шаг.",
        ],
        "firefox_pref": (
            "Для постоянной установки откройте about:config и поставьте "
            "xpinstall.signatures.required в false."
        ),
        "firefox_install": (
            "Откройте about:addons, нажмите шестерёнку, «Установить дополнение из файла…» "
            "и выберите:\n   {xpi}"
        ),
        "firefox_zen": (
            "Zen принимает неподписанные расширения, поэтому его можно установить насовсем: откройте "
            "about:addons, нажмите шестерёнку, «Установить дополнение из файла…» и выберите:\n   {xpi}"
        ),
        "firefox_signed": (
            "Откройте about:addons, нажмите шестерёнку, «Установить дополнение из файла…» и выберите:\n"
            "   {signed_xpi}\n   Оно подписано Mozilla, поэтому останется после перезапуска браузера."
        ),
        "firefox_signed_prompt": (
            "{name} спросит «Добавить pleed?»: нажмите «Добавить».\n"
            "   Окна нет? Откройте about:addons, нажмите шестерёнку, «Установить дополнение из файла…» "
            "и выберите:\n   {signed_xpi}\n"
            "   Оно подписано Mozilla, поэтому останется после перезапуска браузера."
        ),
        "firefox_release": (
            "{name} хранит расширение постоянно, только если оно подписано, а подписанной сборки этой "
            "версии нет ({signed_note}). Zen, LibreWolf, Floorp, Firefox Developer Edition и Nightly "
            "принимают неподписанные."
        ),
        "firefox_try": (
            "Только попробовать: откройте {url}, нажмите «Загрузить временное дополнение…» и выберите "
            "{manifest} (пропадёт после перезапуска браузера)."
        ),
        "xpi_failed": "Не удалось записать .xpi ({error}); распакованная папка выше установлена.",
        "pair": (
            "Подключите браузер: выполните `pleed pair`, откройте значок pleed на панели "
            "и введите 6-значный код."
        ),
        "head": "Расширение pleed {version} для {name} ({family})",
        "folder": "Папка: {folder}",
        "xpi": "Сборка в архиве (.xpi): {xpi}",
        "revealed": "Папка открыта в файловом менеджере.",
        "launched": "{name} запущен.",
        "reload": (
            "Если расширение уже было загружено, перезагрузите его в {name}, чтобы получить эту версию."
        ),
        "families": {"chromium": "семейство Chromium", "firefox": "семейство Firefox"},
        "signed_notes": {
            "not_asked": "не искали",
            "not_published": "эта копия pleed новее последнего релиза",
            "download_failed": "не удалось скачать",
            "save_failed": "не удалось сохранить",
            "not_signed": "скачанный файл не подписан",
            "other_build": "в релизе другая сборка",
            "not_extension": "скачанный файл не расширение",
            "other_extension": "скачанный файл — другое расширение",
            "no_build": "у этой копии pleed нет метки сборки",
        },
        "dialog_hint": {
            "Darwin": "В окне выбора эта папка скрыта: нажмите Cmd+Shift+G и вставьте путь.",
            "Windows": "AppData в окне выбора скрыта: вставьте путь в адресную строку окна (Ctrl+L).",
            "Linux": "В окне выбора нажмите Ctrl+L и вставьте путь.",
        },
    },
}


def firefox_install_url() -> str:
    """Prefer the public AMO file. The signed self-distributed release also works during review."""
    try:
        data = _download(AMO_ADDON_URL, timeout=3.0)
        if data:
            file = json.loads(data)["current_version"]["file"]
            url = file["url"]
            if file["status"] == "public" and url.startswith(
                "https://addons.mozilla.org/firefox/downloads/file/"
            ):
                return url
    except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return signed_xpi_url("0.1.0")


def online_steps(
    browser: Browser, lang: str, *, run: Runner | None = None, pair_step: bool = True
) -> list[str] | None:
    """Print a usable link even when no browser can be launched. Other Chromium browsers use a folder."""
    text = _TEXT.get(lang, _TEXT["en"])
    if browser.id == "chrome":
        url, message = CHROME_STORE_URL, text["chrome_store"]
    elif browser.family == "firefox":
        url, message = firefox_install_url(), text["firefox_link"].format(name=browser.name)
    else:
        return None

    if run is not None:
        target = url
        if browser.family == "firefox" and browser_profiles.pleed_installed(browser.id) is True:
            # An existing installation may belong to a different profile. Leave the link available.
            target = None
            message = text["firefox_installed"].format(name=browser.name)
        launch_browser(browser, system=_browsers.current_system(), run=run, target=target)
    lines = [message, url]
    if pair_step:
        lines.append(text["pair"])
    return lines


def steps(
    browser: Browser,
    installed: Installed,
    lang: str,
    *,
    revealed: bool = False,
    launched: bool = False,
    pair_step: bool = True,
    system: str | None = None,
) -> list[str]:
    """The text to print: a heading, where the files are, then the numbered steps. ``pair_step``
    False leaves out «run `pleed pair`» (the setup wizard shows the code itself). ``system`` (as
    ``platform.system()`` names it) picks the file-dialog hint; default: this machine."""
    text = _TEXT.get(lang, _TEXT["en"])
    hints = text["dialog_hint"]
    values = {
        "name": browser.name,
        "url": browser.extensions_url,
        "folder": installed.folder,
        "manifest": installed.folder / "manifest.json",
        "xpi": installed.xpi,
        "signed_xpi": installed.signed_xpi,
        "signed_note": text["signed_notes"][installed.signed_note or "not_asked"],
        "version": installed.version,
        "family": text["families"][browser.family],
        "dialog_hint": hints.get(system or _browsers.current_system(), hints["Linux"]),
    }
    lines = [text["head"].format(**values), text["folder"].format(**values)]
    if installed.xpi is not None and installed.signed_xpi is None:
        lines.append(text["xpi"].format(**values))
    if installed.xpi_error is not None:
        lines.append(text["xpi_failed"].format(error=installed.xpi_error))
    if revealed:
        lines.append(text["revealed"])
    if launched:
        lines.append(text["launched"].format(**values))
    lines.append("")
    after: list[str] = []
    if browser.family == "chromium":
        items = [s.format(**values) for s in text["chromium"]]
    elif installed.signed_xpi is not None:
        # one permanent install for every Firefox; a browser started with the file asks by itself
        key = "firefox_signed_prompt" if launched else "firefox_signed"
        items = [text[key].format(**values)]
    elif browser.unsigned_permanent and installed.xpi is not None:
        # a permanent install is the path; the temporary load is only an aside, not a step to do too
        items = [text["firefox_pref"]] if browser.needs_signatures_pref else []
        key = "firefox_install" if browser.needs_signatures_pref else "firefox_zen"
        items.append(text[key].format(**values))
        after.append(text["firefox_try"].format(**values))
    else:
        items = [s.format(**values) for s in text["firefox_temp"]]
        if not browser.unsigned_permanent:
            items.append(text["firefox_release"].format(**values))
    if pair_step:
        items.append(text["pair"])
    lines += [f"{i}. {item}" for i, item in enumerate(items, start=1)]
    lines += ["", *after, text["reload"].format(**values)]
    return lines
