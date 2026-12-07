"""Install the extension for a selected browser, or locate its bundled files."""

from __future__ import annotations

from typing import Annotated

import typer

from pleed import browser_profiles, browsers, extension_install
from pleed.cli_common import _fail, _load_settings
from pleed.cli_i18n import pick_language

# Replaced in tests; the real one starts programs.
_RUN: extension_install.Runner = extension_install.run_command

extension_app = typer.Typer(
    name="extension",
    help="Install the pleed browser extension.",
    invoke_without_command=True,
)

BrowserOpt = Annotated[
    str | None,
    typer.Option(
        "--browser",
        "-b",
        help="Browser: "
        + ", ".join(browsers.known_ids())
        + ". Default: the default browser when supported, else the first one found.",
    ),
]


def _pick(given: str | None) -> browsers.Browser:
    found = browsers.detect()
    if given:
        wanted = browsers.by_id(given)
        if wanted is None:
            raise _fail(f"unknown browser {given!r}; use one of: {', '.join(browsers.known_ids())}")
        return next((b for b in found if b.id == wanted.id), wanted)  # the installed copy when there is one
    if not found:
        raise _fail(
            f"no supported browser found; name one with --browser ({', '.join(browsers.known_ids())})"
        )
    preferred = browsers.default_browser_id()  # the browser the user actually uses, like setup does
    return next((b for b in found if b.id == preferred), found[0])


def _install(browser: browsers.Browser, lang: str) -> extension_install.Installed:
    try:
        return extension_install.install(
            browser.family, make_xpi=browser.unsigned_permanent, signed=browser.family == "firefox"
        )
    except extension_install.BundleMissing:
        raise _fail(extension_install.bundle_missing_message(lang)) from None
    except OSError as exc:
        raise _fail(extension_install.install_failed_message(exc, lang)) from None


@extension_app.callback()
def extension_default(ctx: typer.Context, browser: BrowserOpt = None) -> None:
    """With no subcommand: the same as `open`."""
    if ctx.invoked_subcommand is None:
        extension_open(browser)


@extension_app.command("open")
def extension_open(
    browser: BrowserOpt = None,
    unpacked: Annotated[bool, typer.Option("--unpacked", help="Use the bundled extension files.")] = False,
) -> None:
    """Open the installation link or guide installation from the bundled files."""
    lang = pick_language(_load_settings().general.ui_language)
    chosen = _pick(browser)
    if not unpacked:
        lines = extension_install.online_steps(chosen, lang, run=_RUN)
        if lines is not None:
            for line in lines:
                typer.echo(line)
            return
    installed = _install(chosen, lang)
    system = browsers.current_system()
    # The browser opens the signed file and asks «Add pleed?»; never over an installed copy
    # (a second install of the same add-on can end with none). No folder to show then.
    fresh = browser_profiles.pleed_installed(chosen.id) is not True
    signed = installed.signed_xpi if fresh else None
    revealed = signed is None and extension_install.reveal(installed.folder, system=system, run=_RUN)
    launched = extension_install.launch_browser(chosen, system=system, run=_RUN, target=signed)
    for line in extension_install.steps(chosen, installed, lang, revealed=revealed, launched=launched):
        typer.echo(line)


@extension_app.command("path")
def extension_path(browser: BrowserOpt = None) -> None:
    """Copy the extension to its stable folder and print only the path (and the .xpi where one is offered)."""
    lang = pick_language(_load_settings().general.ui_language)
    installed = _install(_pick(browser), lang)
    typer.echo(str(installed.folder))
    xpi = installed.signed_xpi or installed.xpi  # the signed build is the one to install when there is one
    if xpi is not None:
        typer.echo(str(xpi))
