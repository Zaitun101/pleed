"""``pleed refine status|key|set|test`` and ``pleed glossary import|export``.

The settings page can pick a provider, a model and the glossary, but never the program the daemon runs
or the address it sends a call's text to (like the hooks): ``refine set`` is where those are set, and
``refine key`` is where the API key goes, with hidden input, straight to the keychain.
"""

from __future__ import annotations

import os
import shlex
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit

import typer
from pydantic import ValidationError

from pleed import config, secrets
from pleed.cli_common import JsonOpt, _emit, _fail, _load_settings, _prompt_key
from pleed.refine import providers, sample, suggestions
from pleed.refine.providers import ProviderError
from pleed.refine.reasons import plain_fix
from pleed.server import refine_api

__all__ = ["glossary_app", "refine_app"]

refine_app = typer.Typer(
    name="refine", help="AI refine of transcripts: provider, key, check.", no_args_is_help=True
)
glossary_app = typer.Typer(name="glossary", help="Words the AI must write exactly so.", no_args_is_help=True)


def _save_refine(**changes: Any) -> None:
    """Save ``changes`` into ``refine`` of the stored settings, validated like any settings file."""
    with config.WRITE_LOCK:
        settings = _load_settings()
        try:
            refine = config.Refine.model_validate({**settings.refine.model_dump(mode="json"), **changes})
        except ValidationError as exc:
            problems = "; ".join(str(e["loc"][-1]) for e in exc.errors() if e["loc"])
            raise _fail(f"not saved: invalid value ({problems or 'see the settings'})") from None
        settings.refine = refine
        config.save(settings)


@refine_app.command("status")
def refine_status(as_json: JsonOpt = False) -> None:
    """Whether AI refine is on, who would get a call's text, and whether it can run."""
    settings = _load_settings()
    refine = settings.refine
    provider, problem = refine_api.problem_of(refine)
    second = refine.second_engine
    pending = suggestions.pending(settings)
    shown = refine.endpoint()  # the server a key is looked for first: the saved one
    key_host = providers.host_of(shown) if shown else None
    candidates = [h for _, url in config.REFINE_PRESETS.values() if (h := providers.host_of(url))]
    if key_host:
        candidates.append(key_host)
    key_hosts = [h for h in dict.fromkeys(candidates) if secrets.stored(f"{providers.KEY_PREFIX}:{h}")]
    data = {
        "enabled": refine.enabled,
        "provider": refine.provider,
        "model": refine.model,
        "effort": refine.effort,
        "preset": refine.preset,
        "base_url": refine_api.mask_userinfo(refine.base_url),
        "command": refine_api.masked_command(refine.command),
        "claude_path": refine.claude_path,
        "codex_path": refine.codex_path,
        "second_engine": second,
        "key_set": key_host in key_hosts,
        "key_host": key_host,
        "key_hosts": key_hosts,
        "destination": refine_api.destination(provider) if provider else None,
        "problem": problem.message if problem else None,
        "glossary_terms": len(settings.glossary),
        "suggestions": len(pending),
    }
    if as_json:
        _emit(data)
        return
    typer.echo(f"AI refine: {'on' if refine.enabled else 'off'}")
    detail = f" ({refine.model})" if refine.model else ""
    typer.echo(f"provider: {refine.provider}{detail}")
    if data["destination"]:
        dest = data["destination"]
        where = "stays on this computer" if dest["local"] else f"goes to {dest['label']}"
        typer.echo(f"call text: {where}")
    if data["problem"]:
        typer.echo(f"cannot run: {data['problem']}")
    if key_host:
        typer.echo(
            f"API key for {key_host}: {'stored' if data['key_set'] else 'not stored (pleed refine key)'}"
        )
    if key_hosts:
        typer.echo(f"keys stored for: {', '.join(key_hosts)}")
    typer.echo(f"second engine: {second or 'none'}")
    typer.echo(f"glossary: {data['glossary_terms']} term(s), {data['suggestions']} suggested")


def _key_url(target: str | None, refine: config.Refine) -> str:
    """The server address a key is for: a preset id, an address, or (no ``--for``) the saved endpoint."""
    if target is None:
        url = refine.endpoint()
        if not url:
            raise _fail(
                "no server address is saved: say which server the key is for "
                "(--for openai|openrouter|ollama|lmstudio|<url>)"
            )
        return url
    if target in config.REFINE_PRESETS:
        return config.REFINE_PRESETS[target][1]
    if target.startswith(("http://", "https://")):
        return _address(target)
    raise _fail(f"unknown server {target!r}: use a preset ({', '.join(config.REFINE_PRESETS)}) or an address")


@refine_app.command("key")
def refine_key(
    for_: Annotated[
        str | None,
        typer.Option(
            "--for", help="Server the key is for: openai, openrouter, ollama, lmstudio or an address."
        ),
    ] = None,
    delete: Annotated[bool, typer.Option("--delete", help="Remove the stored key.")] = False,
) -> None:
    """Store the API key of an OpenAI-compatible server in the system keychain (hidden input).

    A key is kept for one host (`pleed/refine-api:<host>`) and is sent to that host only. Default: the
    server in the saved settings.
    """
    url = _key_url(for_, _load_settings().refine)
    name, host = providers.key_name(url), providers.host_of(url)
    if not name or not host:  # _address / the presets cannot produce this; stay safe
        raise _fail("cannot tell the host of that address")
    if delete:
        secrets.delete(name)
        typer.echo(f"Key for {host} removed from the system keychain (if there was one).")
        return
    _prompt_key(name, host)


def _executable(raw: str, what: str) -> str:
    path = Path(raw).expanduser()
    if not (path.is_file() and os.access(path, os.X_OK)):
        raise _fail(f"{what} {raw!r} is not an executable file")
    return str(path.absolute())


def _address(raw: str) -> str:
    try:
        parts = urlsplit(raw)
        ok = parts.scheme in ("http", "https") and bool(parts.hostname)
    except ValueError:
        ok = False
    if not ok:
        raise _fail("the address must look like https://host/v1")
    return raw


@refine_app.command("set")
def refine_set(
    command: Annotated[
        str | None,
        typer.Option(
            help="Your own program: the prompt on its stdin, the answer on stdout (e.g. `llm -m x`)."
        ),
    ] = None,
    base_url: Annotated[
        str | None, typer.Option(help="An OpenAI-compatible server, e.g. https://host/v1.")
    ] = None,
    claude_path: Annotated[str | None, typer.Option(help="Where `claude` is, when it is not found.")] = None,
    codex_path: Annotated[str | None, typer.Option(help="Where `codex` is, when it is not found.")] = None,
    clear_command: Annotated[bool, typer.Option("--clear-command", help="Forget the command.")] = False,
    clear_base_url: Annotated[bool, typer.Option("--clear-base-url", help="Forget the address.")] = False,
) -> None:
    """Set what the settings page cannot: a command, a server address, the paths of Claude Code and Codex."""
    if command is not None and clear_command or base_url is not None and clear_base_url:
        raise _fail("give a value or clear it, not both")
    changes: dict[str, Any] = {}
    if command is not None:
        try:
            argv = shlex.split(command)
        except ValueError as exc:
            raise _fail(f"the command does not split into arguments ({exc})") from None
        if not argv:
            raise _fail("the command is empty (use --clear-command to forget it)")
        changes["command"] = argv
    if clear_command:
        changes["command"] = None
    if base_url is not None:
        changes["base_url"] = _address(base_url)
    if clear_base_url:
        changes["base_url"] = None
    if claude_path is not None:
        changes["claude_path"] = _executable(claude_path, "claude path")
    if codex_path is not None:
        changes["codex_path"] = _executable(codex_path, "codex path")
    if not changes:
        raise _fail("nothing to set: see `pleed refine set --help`")
    _save_refine(**changes)
    for name, value in changes.items():
        if name == "command":  # arguments may hold a token: only the program is shown
            typer.echo("command: " + (f"{value[0]} (arguments hidden)" if value else "cleared"))
        elif name == "base_url":
            typer.echo(f"base_url: {refine_api.mask_userinfo(value) or 'cleared'}")
        else:
            typer.echo(f"{name}: {value}")


@refine_app.command("test")
def refine_test() -> None:
    """Run a small built-in sample through the saved provider and show what it changes."""
    refine = _load_settings().refine
    try:
        provider = providers.make_provider(refine)
        lines = sample.run(provider)
    except ProviderError as exc:
        typer.echo(f"pleed: {exc.message}", err=True)
        typer.echo(f"  {plain_fix(exc.code, 'en')}", err=True)
        raise typer.Exit(1) from None
    for line in lines:
        typer.echo(f"{line['before']}  ->  {line['after']}")
    typer.echo(f"ok: {provider.label}")


# ---- glossary -------------------------------------------------------------------------------------


def _split_variants(raw: str) -> list[str]:
    return [v.strip() for v in raw.split(",") if v.strip()]


def _merge_entry(
    glossary: list[config.GlossaryEntry], term: str, variants: list[str]
) -> tuple[str, str | None]:
    """Fold one imported line into ``glossary``: ``(result, why)`` with result ``added``, ``updated`` or
    ``skipped``. A term that is already there (ignoring case) keeps its spelling and gains the variants
    it lacks (ignoring case)."""
    existing = next((e for e in glossary if e.term.casefold() == term.casefold()), None)
    try:
        if existing is None:
            glossary.append(config.GlossaryEntry(term=term, variants=variants))
            return "added", None
        known = {v.casefold() for v in existing.variants}
        fresh: list[str] = []
        for variant in variants:
            if variant.casefold() not in known:
                known.add(variant.casefold())
                fresh.append(variant)
        if not fresh:
            return "skipped", "nothing new"
        merged = config.GlossaryEntry(term=existing.term, variants=[*existing.variants, *fresh])
    except ValidationError:
        return "skipped", "too long or too many variants"
    glossary[glossary.index(existing)] = merged
    return "updated", None


@glossary_app.command("import")
def glossary_import(file: Annotated[Path, typer.Argument(help="Lines `term: variant, variant`.")]) -> None:
    """Add terms from a text file, one per line: `term: how it sounds, other spelling`.

    A term already in the glossary (any case) keeps its spelling and gains the new variants. Blank lines
    and lines starting with # are ignored.
    """
    try:
        lines = file.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise _fail(
            f"cannot read {file}: {exc.strerror if isinstance(exc, OSError) else 'not UTF-8 text'}"
        ) from None
    counts = {"added": 0, "updated": 0, "skipped": 0}
    notes: list[str] = []
    with config.WRITE_LOCK:
        settings = _load_settings()
        for number, line in enumerate(lines, 1):
            text = line.strip()
            if not text or text.startswith("#"):
                continue
            term, _, rest = text.partition(":")
            term = term.strip()
            if not term:
                result, why = "skipped", "no term"
            else:
                result, why = _merge_entry(settings.glossary, term, _split_variants(rest))
            counts[result] += 1
            if result == "skipped":
                notes.append(f"  line {number}: skipped ({why})")
        if counts["added"] or counts["updated"]:
            config.save(settings)
    for note in notes:
        typer.echo(note, err=True)
    typer.echo(f"added {counts['added']}, updated {counts['updated']}, skipped {counts['skipped']}")


@glossary_app.command("export")
def glossary_export(
    file: Annotated[Path | None, typer.Argument(help="Where to write it (default: the screen).")] = None,
) -> None:
    """Write the glossary as `term: variant, variant` lines (what `import` reads; a comma inside a
    variant cannot be told from the separator)."""
    glossary = _load_settings().glossary
    text = "".join(f"{e.term}: {', '.join(e.variants)}\n" if e.variants else f"{e.term}\n" for e in glossary)
    if file is None:
        typer.echo(text, nl=False)
        return
    try:
        file.write_text(text, encoding="utf-8")
    except OSError as exc:
        raise _fail(f"cannot write {file}: {exc.strerror or exc}") from None
    typer.echo(f"{len(glossary)} term(s) written to {file}")
