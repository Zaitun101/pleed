"""The signed Firefox build: downloaded from the release of this version, used only when it is this build."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pleed import browser_profiles, browsers, cli_extension, extension_install, paths
from pleed.cli import app

runner = CliRunner()
BUILD = "firefox-0123456789ab"


@pytest.fixture
def bundle(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "extension_dist"
    for target in ("chrome", "firefox"):
        (root / target).mkdir(parents=True)
        (root / target / "manifest.json").write_text(json.dumps({"name": "pleed"}))
        (root / target / "BUILD").write_text(f"{target}-0123456789ab\n")
    (root / "VERSION").write_text("0.1.0\n")
    monkeypatch.setattr(extension_install, "bundle_dir", lambda: root)
    return root


@pytest.fixture
def mac_with(monkeypatch, tmp_path):
    ran: list = []

    def install(*ids: str) -> None:
        found = [
            browsers.Browser(i, browsers.by_id(i).name, browsers.by_id(i).family, tmp_path / f"{i}.app")
            for i in ids
        ]
        monkeypatch.setattr(browsers, "detect", lambda *a, **k: found)
        monkeypatch.setattr(browsers, "current_system", lambda: "Darwin")
        monkeypatch.setattr(browsers, "default_browser_id", lambda *a, **k: None)

    monkeypatch.setattr(cli_extension, "_RUN", lambda command: ran.append(command) or True)
    install.ran = ran  # type: ignore[attr-defined]
    return install


def signed_xpi(build: str = BUILD, *, signature: bool = True, gecko_id: str = "extension@pleed") -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        gecko = {"browser_specific_settings": {"gecko": {"id": gecko_id}}}
        archive.writestr("manifest.json", json.dumps(gecko))
        archive.writestr("BUILD", f"{build}\n")
        if signature:
            archive.writestr("META-INF/mozilla.rsa", b"sig")
            archive.writestr("META-INF/cose.sig", b"sig")
    return data.getvalue()


@pytest.fixture
def published(monkeypatch):
    """What the release server answers: url -> bytes, or None for 404. Records the urls asked."""
    asked: list[str] = []
    answers: dict[str, bytes | None | Exception] = {}

    def download(url: str) -> bytes | None:
        asked.append(url)
        answer = answers.get(url)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(extension_install, "_download", download)
    return answers, asked


URL = "https://github.com/Zaitun101/pleed/releases/download/v0.1.0/pleed-firefox-0.1.0.xpi"


def test_the_url_is_the_release_of_this_version():
    assert extension_install.signed_xpi_url("0.1.0") == URL


@pytest.mark.parametrize("installed", [True, False])
def test_firefox_link_while_awaiting_review(mac_with, monkeypatch, installed):
    mac_with("firefox")
    monkeypatch.setattr(browser_profiles, "pleed_installed", lambda browser: installed)
    result = runner.invoke(app, ["extension", "open", "-b", "firefox"])
    assert result.exit_code == 0, result.output
    assert URL in result.output and "pleed pair" in result.output
    assert "about:addons" not in result.output and "Load Temporary" not in result.output
    assert not (paths.data_dir() / "extension").exists()
    assert len(mac_with.ran) == 1
    command = mac_with.ran[0]
    assert command[:2] == ["open", "-a"]
    assert (URL in command) is not installed


def test_public_mozilla_file_is_used_once_approved(monkeypatch):
    url = "https://addons.mozilla.org/firefox/downloads/file/12345/pleed.xpi"

    def approved(endpoint, *, timeout):
        assert endpoint == extension_install.AMO_ADDON_URL
        return json.dumps({"current_version": {"file": {"url": url, "status": "public"}}}).encode()

    monkeypatch.setattr(extension_install, "_download", approved)
    assert extension_install.firefox_install_url() == url


def test_release_firefox_gets_the_signed_build_installed_from_file(bundle, mac_with, published):
    answers, asked = published
    answers[URL] = signed_xpi()
    mac_with("firefox")
    result = runner.invoke(app, ["extension", "open", "--unpacked", "-b", "firefox"])

    assert result.exit_code == 0, result.output
    signed = paths.data_dir() / "extension" / extension_install.SIGNED_XPI_NAME
    assert signed.read_bytes() == answers[URL]
    assert asked == [URL]
    out = result.output
    assert str(signed) in out
    # the browser is opened with the signed file: it asks «Add pleed?» itself
    assert any(isinstance(c, list) and c[:2] == ["open", "-a"] and c[-1] == str(signed) for c in mac_with.ran)
    assert not any(isinstance(c, list) and c[:2] == ["open", "-R"] for c in mac_with.ran)  # no Finder window
    assert "1. Firefox asks «Add pleed?»: press «Add»." in out
    assert "Install Add-on From File" in out  # the fallback when no prompt came
    assert "signed by Mozilla" in out
    assert "Load Temporary Add-on" not in out and "about:config" not in out
    assert "only if it is signed" not in out


def test_launch_with_a_file_per_os():
    calls: list = []

    def run(command):
        calls.append(list(command))
        return True

    zen = browsers.Browser("zen", "Zen", "firefox", Path("/Apps/Zen.app"))
    xpi = Path("/data/extension/pleed-signed.xpi")
    assert extension_install.launch_browser(zen, system="Darwin", run=run, target=xpi)
    win = browsers.Browser(
        "firefox", "Firefox", "firefox", Path("C:/Program Files/Mozilla Firefox/firefox.exe")
    )
    assert extension_install.launch_browser(win, system="Windows", run=run, target=xpi)
    assert calls == [["open", "-a", str(zen.app_path), str(xpi)], [str(win.app_path), str(xpi)]]


def test_signed_steps_without_a_started_browser_are_the_file_install(bundle, published):
    answers, _ = published
    answers[URL] = signed_xpi()
    installed = extension_install.install("firefox", signed=True)
    lines = extension_install.steps(browsers.by_id("firefox"), installed, "en", system="Darwin")
    text = "\n".join(lines)
    assert "1. Open about:addons" in text and "asks «Add pleed?»" not in text


def test_zen_also_prefers_the_signed_build(bundle, mac_with, published):
    answers, _ = published
    answers[URL] = signed_xpi()
    mac_with("zen")
    out = runner.invoke(app, ["extension", "open", "--unpacked", "-b", "zen"]).output
    assert "signed by Mozilla" in out
    assert "Zen accepts unsigned" not in out and "Only to try it" not in out


def test_not_published_falls_back_to_the_temporary_load(bundle, mac_with, published):
    mac_with("firefox")  # nothing answers: 404
    result = runner.invoke(app, ["extension", "open", "--unpacked", "-b", "firefox"])
    assert result.exit_code == 0, result.output
    out = result.output
    assert "Load Temporary Add-on" in out
    assert "signed build of this version is not available" in out and "newer than the last release" in out
    assert not (paths.data_dir() / "extension" / extension_install.SIGNED_XPI_NAME).exists()


def test_a_network_error_falls_back_without_a_traceback(bundle, mac_with, published):
    import httpx

    answers, _ = published
    answers[URL] = httpx.ConnectError("offline")
    mac_with("firefox")
    result = runner.invoke(app, ["extension", "open", "--unpacked", "-b", "firefox"])
    assert result.exit_code == 0, result.output
    assert "Traceback" not in result.output
    assert "Load Temporary Add-on" in result.output


@pytest.mark.parametrize(
    ("body", "note"),
    [
        (signed_xpi("firefox-ffffffffffff"), "other_build"),
        (signed_xpi(signature=False), "not_signed"),
        (signed_xpi(gecko_id="someone@else"), "other_extension"),
        (b"not a zip", "not_extension"),
        (None, "not_published"),
    ],
)
def test_a_file_that_is_not_this_signed_build_is_refused_and_a_stale_one_removed(
    bundle, published, body, note
):
    answers, _ = published
    answers[URL] = body
    root = paths.data_dir() / "extension"
    root.mkdir(parents=True)
    stale = root / extension_install.SIGNED_XPI_NAME
    stale.write_bytes(b"old version")
    installed = extension_install.install("firefox", signed=True)
    assert installed.signed_xpi is None
    assert installed.signed_note == note
    assert not stale.exists()


def test_a_valid_signed_build_on_disk_is_kept_without_downloading(bundle, published):
    answers, asked = published
    answers[URL] = signed_xpi()
    first = extension_install.install("firefox", signed=True)
    asked.clear()
    answers[URL] = OSError("offline")
    again = extension_install.install("firefox", signed=True)
    assert asked == []  # nothing asked: the file on disk is this build
    assert again.signed_xpi == first.signed_xpi and again.signed_xpi.is_file()


def test_a_file_that_cannot_be_saved_gives_save_failed(bundle, published, monkeypatch):
    answers, _ = published
    answers[URL] = signed_xpi()

    def refuse(self, data):
        raise PermissionError("read-only")

    monkeypatch.setattr(Path, "write_bytes", refuse)
    installed = extension_install.install("firefox", signed=True)
    assert installed.signed_xpi is None and installed.signed_note == "save_failed"


def test_no_build_id_in_the_bundle_asks_nothing(bundle, published):
    _, asked = published
    (bundle / "firefox" / "BUILD").unlink()
    installed = extension_install.install("firefox", signed=True)
    assert installed.signed_xpi is None and asked == []


def test_chromium_never_asks(bundle, published):
    _, asked = published
    extension_install.install("chromium", signed=True)
    assert asked == []


def test_refresh_downloads_the_signed_build_of_a_new_build(bundle, published):
    answers, asked = published
    answers[URL] = signed_xpi()
    root = paths.data_dir() / "extension"
    extension_install.install("firefox", signed=True)
    (bundle / "firefox" / "BUILD").write_text("firefox-bbbbbbbbbbbb\n")  # an upgrade brought a new build
    answers[URL] = signed_xpi("firefox-bbbbbbbbbbbb")
    asked.clear()
    done = extension_install.refresh_installed()
    assert asked == [URL]
    assert done[0].signed_xpi == root / extension_install.SIGNED_XPI_NAME


def test_refresh_after_a_failed_download_still_tries_next_time(bundle, published):
    answers, asked = published
    extension_install.install("firefox", signed=True)  # offline: no signed file at all
    answers[URL] = signed_xpi()
    asked.clear()
    done = extension_install.refresh_installed()
    assert asked == [URL] and done[0].signed_xpi is not None


# ---- the real download, against a fake server -----------------------------------------------


def _transport(handler):
    import httpx

    return httpx.MockTransport(handler)


def test_http_get_returns_the_body_and_follows_the_redirect():
    import httpx

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "github.com":
            return httpx.Response(302, headers={"location": "https://objects.example/file.xpi"})
        return httpx.Response(200, content=b"xpi bytes")

    assert extension_install._http_get(URL, transport=_transport(handler)) == b"xpi bytes"


def test_http_get_404_is_none_and_other_errors_raise():
    import httpx

    assert extension_install._http_get(URL, transport=_transport(lambda r: httpx.Response(404))) is None
    with pytest.raises(httpx.HTTPStatusError):
        extension_install._http_get(URL, transport=_transport(lambda r: httpx.Response(500)))


def test_http_get_refuses_a_body_over_the_limit(monkeypatch):
    import httpx

    monkeypatch.setattr(extension_install, "_SIGNED_MAX_BYTES", 10)
    with pytest.raises(ValueError):
        extension_install._http_get(
            URL, transport=_transport(lambda r: httpx.Response(200, content=b"x" * 11))
        )


def test_extension_path_prints_the_signed_build(bundle, mac_with, published):
    answers, _ = published
    answers[URL] = signed_xpi()
    mac_with("firefox")
    out = runner.invoke(app, ["extension", "path", "-b", "firefox"]).output
    root = paths.data_dir() / "extension"
    assert out.splitlines() == [str(root / "firefox"), str(root / extension_install.SIGNED_XPI_NAME)]


def test_steps_in_russian(bundle, published):
    answers, _ = published
    answers[URL] = signed_xpi()
    installed = extension_install.install("firefox", signed=True)
    text = "\n".join(extension_install.steps(browsers.by_id("firefox"), installed, "ru", system="Darwin"))
    assert "подписано Mozilla" in text and "Установить дополнение из файла" in text
    prompt = "\n".join(
        extension_install.steps(browsers.by_id("firefox"), installed, "ru", launched=True, system="Darwin")
    )
    assert "«Добавить pleed?»" in prompt and "«Добавить»" in prompt
