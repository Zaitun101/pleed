"""The ten steps of ``pleed setup``, in order. Each asks its questions (``ask``), then does its
work (``act``); ``wizard.run`` handles failures, retries and Ctrl-C around them."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from rich.markup import escape

import pleed
from pleed import config, engines, paths, secrets
from pleed.browsers import Browser
from pleed.outputs.naming import render_filename
from pleed.server.auth import CODE_TTL_S
from pleed.wizard_base import (
    CLOUD_PROVIDERS,
    DEFAULT_FILENAME,
    DEFAULT_FORMATS,
    DOWNLOAD_HEADROOM_BYTES,
    ENGINE_ORDER,
    FORMAT_LABELS,
    LANGUAGE_CODE,
    LOW_DISK_BYTES,
    MODELS,
    PLATFORM_LABELS,
    STEPS,
    SUPPORTED_PLATFORMS,
    TRANSCRIPT_LANGUAGES,
    Context,
    EngineStatus,
    ModelInfo,
    Outcome,
    Phase,
    Quit,
    SetupError,
    Step,
    catalog_model,
    chain_with_first,
    default_model,
    home_short,
    interruptible,
    model_labels,
    normal_dir,
    one_line,
    resolve_model,
    sample_transcript,
    size_text,
    when_text,
)
from pleed.wizard_ui import Choice, PollResult, Status

DAEMON_CHECK_POLLS = 10  # while waiting for the pairing, check every ~10 s that the daemon still runs

# ---- 1. welcome --------------------------------------------------------------------------------


class Welcome(Step):
    id = "welcome"

    def act(self, ctx: Context, answers: dict[str, Any]) -> Outcome:
        t = ctx.t
        if ctx.opt.express:  # what happens without a question, and where the choices are; no pause
            ctx.ui.intro(
                t("welcome.heading"),
                [t("welcome.lead"), "", t("express.what"), t("express.later"), "", t("welcome.privacy")],
            )
            return "ok"
        ctx.ui.intro(
            t("welcome.heading"),
            [
                t("welcome.lead"),
                "",
                t("welcome.item_engine"),
                t("welcome.item_outputs"),
                t("welcome.item_calendar"),
                t("welcome.item_service"),
                t("welcome.item_extension"),
                "",
                t("welcome.privacy"),
                t("welcome.time"),
            ],
        )
        if ctx.opt.interactive:
            ctx.ui.pause(t("welcome.start"))
        return "ok"


# ---- 2. system check ---------------------------------------------------------------------------


class SystemCheck(Step):
    id = "system"

    def __init__(self, settings_error: Exception | None) -> None:
        self._settings_error = settings_error

    def act(self, ctx: Context, answers: dict[str, Any]) -> Outcome:
        t, ui, m = ctx.t, ctx.ui, ctx.machine
        if self._settings_error is not None:
            try:  # the user may have fixed the file before «try again»
                ctx.settings = ctx.system.read_settings()
                self._settings_error = None
            except Exception as exc:
                raise SetupError(
                    t("system.config_invalid", error=exc),
                    t("system.config_fix", path=config.path()),
                    fatal=True,
                ) from None
        os_text = f"{m.os_name} {m.os_version}".strip()
        lines: list[tuple[Status, str, str]] = [
            ("ok", t("system.os", os=os_text, arch=m.arch), ""),
            ("ok", t("system.python", version=m.python), ""),
        ]
        if m.platform == "darwin-arm64":
            gpu = short_gpu = t("system.gpu_apple")
        elif m.nvidia:
            gpu = short_gpu = t("system.gpu_nvidia")
        else:
            gpu, short_gpu = t("system.gpu_none"), t("system.gpu_none_short")
        memory = t("system.ram", gb=round(m.ram_bytes / 1024**3)) if m.ram_bytes else t("system.ram_unknown")
        lines.append(("ok", f"{memory} · {gpu}", ""))
        free_gb = f"{m.free_disk / 1024**3:.0f}"
        if m.free_disk < LOW_DISK_BYTES:
            lines.append(("warn", t("system.disk_low", gb=free_gb), t("system.disk_fix")))
        else:
            lines.append(("ok", t("system.disk", gb=free_gb), ""))
        port = ctx.settings.server.port
        taken = None
        if ctx.system.daemon_health() is not None:  # our own background program holds it
            lines.append(("ok", t("system.port_ours", port=port), ""))
        else:
            port_check = ctx.system.port_check(port)
            if port_check.ok:
                lines.append(("ok", t("system.port", port=port), ""))
            else:
                taken = SetupError(t("system.port_taken", detail=port_check.message), port_check.fix)
        fine = taken is None and all(kind == "ok" for kind, _, _ in lines)
        if ctx.opt.express and fine:  # one line; the details only when something needs attention
            ui.status("ok", t("system.ready", os=os_text, gpu=short_gpu, gb=free_gb))
        else:
            for kind, text, fix in lines:
                ui.status(kind, text, fix)
        if taken is not None:
            raise taken
        if ctx.mode is None:
            self._pick_mode(ctx)
        return "ok"

    def _pick_mode(self, ctx: Context) -> None:
        t, ui, existing = ctx.t, ctx.ui, ctx.existing
        if not existing.installed:
            ctx.mode = "fresh"
            ctx.progress = {"completed": ["welcome"], "finished": False}
            return
        parts = []
        if existing.config_exists:
            parts.append(t("system.existing_settings"))
        if existing.service in ("running", "stopped"):
            parts.append(t(f"system.existing_service_{existing.service}"))
        if existing.paired:
            parts.append(t("system.existing_paired", count=existing.paired))
        ui.status("info", t("system.existing", details=", ".join(parts)))
        progress = existing.progress or {}
        done = [s for s in progress.get("completed", []) if s in STEPS]
        unfinished = bool(done) and not progress.get("finished")
        # Only a settings file (another command wrote the defaults): nothing to keep yet.
        set_up = bool(progress) or existing.service in ("running", "stopped") or existing.paired > 0
        default = "continue" if unfinished else "keep" if set_up else "review"
        choices = []
        if unfinished:
            next_step = next(s for s in STEPS if s not in done)
            number = STEPS.index(next_step) + 1
            choices.append(Choice("continue", t("system.mode_continue", number=number), recommended=True))
        choices += [
            Choice("keep", t("system.mode_keep"), t("system.mode_keep_note"), recommended=default == "keep"),
            Choice(
                "review",
                t("system.mode_review"),
                t("system.mode_review_note"),
                recommended=default == "review",
            ),
        ]
        # Express and non-interactive take the default a person would get here, without the question:
        # continue an unfinished run, keep a finished one, go through every step (with quiet answers)
        # when only a settings file exists.
        asks = ctx.opt.interactive and not ctx.opt.express
        mode = ctx.choose(t("system.mode_q"), choices, default) if asks else default
        ctx.mode = mode  # type: ignore[assignment]
        if ctx.opt.express:
            ui.status("info", t("system.express_keep"))
        if mode == "continue":
            ctx.finished_before = frozenset(done)
            ctx.progress = {"completed": list(done), "finished": False}
        elif mode == "review":
            ctx.progress = {"completed": ["welcome"], "finished": False}


# ---- 3. transcription --------------------------------------------------------------------------


class Transcription(Step):
    id = "transcription"
    has_questions = True

    @staticmethod
    def _configured(ctx: Context) -> str:
        """The engine the settings run first (the recommendation for «auto» or an unknown name)."""
        configured = (ctx.settings.transcription.engines or ["auto"])[0]
        current = ctx.auto_means() if configured == "auto" else configured
        if current not in engines.registry:  # a name this version does not know: offer the recommendation
            current = ctx.auto_means()
        return current

    @classmethod
    def flag_engine(cls, ctx: Context) -> str | None:
        """The engine ``--model`` applies to, when it is known before any question: ``--engine``, or in
        a non-interactive run the configured engine. None: the person picks it in step 3."""
        if ctx.opt.engine is not None:
            return ctx.auto_means() if ctx.opt.engine == "auto" else ctx.opt.engine
        if ctx.opt.interactive and not ctx.opt.express:
            return None
        known, _ = cls._chain_engine(ctx)
        return known or ctx.auto_means()

    @staticmethod
    def _chain_engine(ctx: Context) -> tuple[str | None, list[str]]:
        """The first engine of the configured list this version has («auto» resolved), and the names
        before it that it lacks (a newer pleed's engine, an engine package not installed, a typo)."""
        unknown = []
        for name in ctx.settings.transcription.engines or ["auto"]:
            resolved = ctx.auto_means() if name == "auto" else name
            if resolved in engines.registry:
                return resolved, unknown
            unknown.append(name)
        return None, unknown

    def ask(self, ctx: Context) -> dict[str, Any]:
        t, ui, opt = ctx.t, ctx.ui, ctx.opt
        quiet = ctx.quiet(self.id)
        current = self._configured(ctx)
        if current in ctx.unavailable:  # it failed to run or install: preselect the next engine
            current = next((n for n in self._names() if n not in ctx.unavailable), current)
        preset = None if opt.engine is None else ctx.auto_means() if opt.engine == "auto" else opt.engine
        # Nobody answers: the configured list stays exactly as it is (never reordered or prepended);
        # the first engine in it this version has is the one prepared.
        keep_chain = quiet and preset is None and ctx.preserving
        if keep_chain:
            known, unknown = self._chain_engine(ctx)
            names = ", ".join(unknown)
            if known is None:
                raise SetupError(
                    t("transcription.no_known_engine", names=names),
                    t("transcription.no_known_engine_fix"),
                    suggest="change",
                )
            if unknown:
                ui.status("warn", t("transcription.unknown_engines", names=names, engine=known))
            current = known
        recommended = t("transcription.recommended", engine=ctx.rec.engine, reason=t(ctx.rec.reason))
        if self._installable(ctx, ctx.rec.engine):
            recommended += " " + t("transcription.rec_not_installed")
        ui.status("info", recommended)
        while True:
            if preset is not None or quiet:
                engine = preset or current
            else:
                engine = ctx.choose(t("transcription.engine_q"), self._engine_choices(ctx), current)
            info = engines.registry[engine].info
            if info.kind != "cloud":
                for code in info.notes:  # what to know before using it (GigaAM: Russian only, size, weights)
                    ui.status("warn", t(f"engine.note.{code}"))
                return {"engine": engine, "model": self._model(ctx, engine, quiet), "keep_chain": keep_chain}
            provider = CLOUD_PROVIDERS.get(engine, engine)
            if preset is not None:  # chosen by a flag: no question, but still said plainly
                ui.status("warn", t("transcription.privacy_note", provider=provider))
            elif not quiet:
                ui.panel(t("transcription.privacy_title"), [t("transcription.privacy", provider=provider)])
                if not ui.confirm(t("transcription.privacy_q", provider=provider), False):
                    continue
            model = resolve_model(engine, opt.model) if opt.model else None  # no list: passed through
            key = self._key(ctx, engine, provider, quiet)
            return {"engine": engine, "model": model, "keep_chain": keep_chain, **key}

    @staticmethod
    def _names() -> list[str]:
        def position(name: str) -> tuple[bool, int, str]:  # local first, then the fixed order, then by name
            known = ENGINE_ORDER.index(name) if name in ENGINE_ORDER else len(ENGINE_ORDER)
            return engines.registry[name].info.kind == "cloud", known, name

        return sorted((n for n in engines.registry if n != "fake"), key=position)

    @staticmethod
    def _installable(ctx: Context, engine: str) -> bool:
        """The engine is missing here, and setup knows the command that installs it."""
        if engines.registry[engine].info.kind == "cloud":
            return False
        status = ctx.system.engine_status(engine, {})
        return not status.available and ctx.system.install_plan(engine) is not None

    def _engine_choices(self, ctx: Context) -> list[Choice]:
        t = ctx.t
        choices = []
        for name in self._names():
            info = engines.registry[name].info
            status = ctx.system.engine_status(name, self._options(ctx, name, None))
            if info.kind == "cloud":
                note = t("transcription.note_cloud", provider=CLOUD_PROVIDERS.get(name, name))
            else:
                note = t("transcription.note_local")
                if "russian_only" in info.notes:
                    note += " · " + t("transcription.note_russian_only")
            if not status.available and info.kind != "cloud":
                missing = ctx.system.install_plan(name) is not None
                note += " · " + (t("transcription.note_not_installed") if missing else status.reason)
            choices.append(Choice(name, name, note, recommended=name == ctx.rec.engine))
        return choices

    def _model(self, ctx: Context, engine: str, quiet: bool) -> str | None:
        t = ctx.t
        current = ctx.settings.transcription.options.get(engine, {}).get("model")
        suggested = default_model(engine, ctx.machine)
        flag = resolve_model(engine, ctx.opt.model) if ctx.opt.model else None
        if ctx.opt.model and flag is None:  # not for this engine: say so and ask (or recommend)
            ctx.ui.status("warn", unknown_model_text(t, engine, ctx.opt.model))
        default = flag or current or suggested
        # Keeping a finished setup: never add a model the user did not set (None: the engine's default).
        # A step that never finished (a failed download) still gets the model recommended here.
        saved = bool(ctx.settings.transcription.options.get(engine))
        keeping = ctx.mode == "keep" or self.id in ctx.finished_before or saved
        if quiet and keeping and not flag:
            return current
        if flag or quiet or not MODELS.get(engine):
            return default
        choices = []
        if current and catalog_model(engine, current) is None:
            choices.append(Choice(current, t("transcription.model_current", model=current)))
        for info in MODELS[engine]:
            cached = ctx.system.engine_status(engine, {"model": info.value}).cached
            note = t("transcription.model_note", size=size_text(info.size_mb, t), speed=info.speed)
            if cached:
                note += " · " + t("transcription.model_cached")
            choices.append(Choice(info.value, info.label, note, recommended=info.value == suggested))
        ctx.ui.line(t("transcription.model_hint"), dim=True)
        return ctx.choose(t("transcription.model_q"), choices, default or choices[0].value)

    def _key(self, ctx: Context, engine: str, provider: str, quiet: bool) -> dict[str, Any]:
        """Ask for (or keep) the API key, store it in the keychain, and ask whether to check it."""
        t, ui = ctx.t, ctx.ui
        key_name = engines.registry[engine].info.needs_key
        if key_name is None:
            return {}
        stored = bool(ctx.system.get_secret(key_name))
        if not ctx.opt.interactive:
            return {"missing_key": key_name} if not stored else {}
        replace = not stored
        if stored and not quiet:
            default = "new" if engine in ctx.rejected_keys else "keep"
            choices = [
                Choice("keep", t("transcription.key_keep"), recommended=default == "keep"),
                Choice("new", t("transcription.key_new"), recommended=default == "new"),
            ]
            question = t("transcription.key_q_stored", provider=provider)
            replace = ctx.choose(question, choices, default) == "new"
        if replace:
            value = ui.ask(
                t("transcription.key_q", provider=provider),
                secret=True,
                validate=lambda v: None if v.strip() else t("transcription.key_empty"),
            )
            ctx.system.set_secret(key_name, value.strip())
            ctx.rejected_keys.discard(engine)
            ui.status("ok", t("transcription.key_saved", where=f"{secrets.SERVICE}/{key_name}"))
        verify = (not quiet) and ui.confirm(t("transcription.verify_q", provider=provider), False)
        return {"verify": verify}

    def _options(self, ctx: Context, engine: str, model: str | None) -> dict[str, Any]:
        """The engine's options to save: the user's own; for an engine without any yet (and not in a
        keep run), the recommendation's extras (the CUDA device)."""
        saved = ctx.settings.transcription.options.get(engine, {})
        fresh = not saved and ctx.mode != "keep" and engine == ctx.rec.engine
        options = {**(ctx.rec.options if fresh else {}), **saved}
        if model:
            options["model"] = model
        return options

    def act(self, ctx: Context, answers: dict[str, Any]) -> Outcome:
        t, ui = ctx.t, ctx.ui
        engine, model = answers["engine"], answers["model"]
        info = engines.registry[engine].info
        provider = CLOUD_PROVIDERS.get(engine, engine)
        if answers.get("missing_key"):
            raise SetupError(
                t("transcription.no_key", provider=provider), t("transcription.no_key_fix", engine=engine)
            )
        options = self._options(ctx, engine, model)
        status = ctx.system.engine_status(engine, options)
        if not status.available and info.kind != "cloud":
            status = self._install(ctx, engine, options, status)
        elif not status.available:
            raise SetupError(
                t("transcription.unavailable", engine=engine, reason=status.reason),
                t("transcription.unavailable_fix"),
            )
        ctx.unavailable.discard(engine)
        outcome: Outcome = "ok"
        shown = model or _engine_default_model(engine)  # keep mode with no model saved: the engine's own
        model_info = catalog_model(engine, shown)
        label = model_info.label if model_info else (shown or engine)
        if info.kind == "cloud":
            if answers.get("verify"):
                try:
                    interruptible(lambda: ctx.system.verify_engine(engine, options), lambda: None)
                except (KeyboardInterrupt, Quit):
                    raise
                except Exception as exc:
                    ctx.rejected_keys.add(engine)
                    raise SetupError(
                        short_error(ctx, "transcription.verify_failed", exc, provider=provider),
                        t("transcription.verify_fix"),
                    ) from None
                ui.status("ok", t("transcription.verified", provider=provider))
            else:
                ui.status("info", t("transcription.not_verified", engine=engine))
        elif status.cached:
            ready = "transcription.model_present" if ctx.opt.express else "transcription.model_ready"
            ui.status("ok", t(ready, model=label))
        else:
            outcome = self._download(ctx, answers, engine, options, label, model_info)
            if outcome == "failed":  # not started (no room): nothing saved, a re-run picks it up
                return outcome
        keep_chain = bool(answers.get("keep_chain"))
        ctx.update(lambda s: self._save(ctx, s, engine, options, keep_chain))
        ui.status("ok", t("transcription.saved", engine=engine, model=label))
        return outcome

    def _install(
        self, ctx: Context, engine: str, options: dict[str, Any], status: EngineStatus
    ) -> EngineStatus:
        """Make a missing local engine available: find it installed meanwhile (checked in a fresh
        process), or offer to run the install command for this kind of install. Raises ``SetupError``
        with the exact command when it stays missing."""
        t, ui, system = ctx.t, ctx.ui, ctx.system
        if system.engine_importable(engine):  # installed in another terminal since this run started
            return self._after_install(ctx, engine, options)
        plan = system.install_plan(engine)
        if plan is None:  # not installable here (a platform it does not run on): say why
            ctx.unavailable.add(engine)
            raise SetupError(
                t("transcription.unavailable", engine=engine, reason=status.reason),
                t("transcription.unavailable_fix"),
                suggest="change",
            )
        command = plan.display()
        ui.status("warn", t("transcription.not_installed", engine=engine))
        ui.line(t("transcription.install_command", command=command), dim=True)
        if not ctx.opt.interactive:
            wanted = ctx.opt.yes
        else:
            wanted = ctx.opt.yes or ui.confirm(t("transcription.install_q", engine=engine), True)
        if not wanted:
            ctx.unavailable.add(engine)
            fix = "transcription.install_fix" if ctx.opt.interactive else "transcription.install_fix_auto"
            raise SetupError(t("transcription.not_installed", engine=engine), t(fix, command=command))
        ui.line(t("transcription.installing", engine=engine))
        # `uv tool install --force` rebuilds pleed's own environment: cut midway, nothing is left.
        rebuilds = plan.method == "uv-tool"

        def interrupted(presses: int) -> bool:
            if rebuilds and presses == 1:
                ui.status("warn", t("transcription.install_must_finish"))
                return False
            if rebuilds:
                ui.status("warn", t("transcription.install_stopped", command=command))
            return True

        code = system.run_install(plan, lambda text: ui.line("  " + text, dim=True), interrupted)
        if code != 0 and rebuilds and not system.install_intact():
            ctx.unavailable.add(engine)
            raise SetupError(
                t("transcription.install_broke", engine=engine, code=code),
                t("transcription.install_broke_fix", command=command),
                suggest="change",
            )
        if code != 0:
            ctx.unavailable.add(engine)
            raise SetupError(
                t("transcription.install_failed", engine=engine, code=code),
                t("transcription.install_fix", command=command),
                suggest="change",
            )
        if not system.engine_importable(engine):
            ctx.unavailable.add(engine)
            raise SetupError(
                t("transcription.install_still_missing", engine=engine),
                t("transcription.install_fix", command=command),
                suggest="change",
            )
        ui.status("ok", t("transcription.installed", engine=engine))
        return self._after_install(ctx, engine, options)

    @staticmethod
    def _after_install(ctx: Context, engine: str, options: dict[str, Any]) -> EngineStatus:
        """The engine's status once a fresh process imports it. This process may still miss it (an
        install that replaced the environment): the model download does not need the module."""
        status = ctx.system.engine_status(engine, options)
        return status if status.available else EngineStatus(True, "", None)

    def _download(
        self,
        ctx: Context,
        answers: dict[str, Any],
        engine: str,
        options: dict[str, Any],
        label: str,
        model_info: ModelInfo | None,
    ) -> Outcome:
        t, ui = ctx.t, ctx.ui
        size = size_text(model_info.size_mb, t) if model_info else "?"
        if ctx.opt.express and model_info:  # nobody confirms the download: do not start what cannot fit
            needed = model_info.size_mb * 1_000_000 + DOWNLOAD_HEADROOM_BYTES
            if ctx.machine.free_disk < needed:
                missing = size_text(max(1, -(-(needed - ctx.machine.free_disk) // 1_000_000)), t)
                free = size_text(ctx.machine.free_disk // 1_000_000, t)
                ui.status(
                    "fail",
                    t("transcription.disk_short", model=label, size=size, free=free, missing=missing),
                    t("transcription.disk_short_fix", engine=engine),
                )
                return "failed"
        if model_info and ctx.machine.free_disk < model_info.size_mb * 1_000_000 + LOW_DISK_BYTES // 2:
            ui.status("warn", t("transcription.disk_tight", size=size))
        wanted = True
        asked = answers.get("download") is not None  # «try again» after a failure does not ask twice
        if ctx.opt.interactive and not ctx.quiet(self.id) and not ctx.opt.yes and not asked:
            wanted = ui.confirm(t("transcription.download_q", model=label, size=size), True)
            answers["download"] = wanted
        if not wanted:
            ui.status("warn", t("transcription.download_later"), f"pleed engines test {engine}")
            return "warn"
        if ctx.opt.express:  # not asked: say what downloads and how big before it starts
            ui.status("info", t("transcription.download_express", model=label, size=size))
        try:
            with ui.download(t("transcription.downloading", model=label)) as progress:
                interruptible(
                    lambda: ctx.system.prepare_engine(engine, options, progress), ctx.system.cancel_download
                )
        except (KeyboardInterrupt, Quit):
            raise
        except Exception as exc:
            raise SetupError(
                short_error(ctx, "transcription.download_failed", exc), t("transcription.download_fix")
            ) from None
        ui.status("ok", t("transcription.model_ready", model=label))
        return "ok"

    def _save(
        self,
        ctx: Context,
        settings: config.Settings,
        engine: str,
        options: dict[str, Any],
        keep_chain: bool = False,
    ) -> None:
        tr = settings.transcription
        chain = tr.engines or ["auto"]
        first = ctx.auto_means() if chain[0] == "auto" else chain[0]
        if first != engine and not keep_chain:  # «auto» that already means this engine stays «auto»
            tr.engines = chain_with_first(chain, engine, ctx.auto_means())
        if options:
            tr.options = {**tr.options, engine: options}


def unknown_model_text(t: Any, engine: str, model: str) -> str:
    return t(
        "transcription.model_unknown", model=model, engine=engine, choices=", ".join(model_labels(engine))
    )


def short_error(ctx: Context, key: str, error: BaseException, **values: Any) -> str:
    """``key`` with the error's first line, fitted to one screen line; the full text goes to the log."""
    ctx.system.log(f"{key}: {type(error).__name__}: {error}")
    room = ctx.ui.width() - 6 - len(ctx.t(key, error="", **values))
    return ctx.t(key, error=one_line(error, room), **values)


# ---- 4. language and names ---------------------------------------------------------------------


class Language(Step):
    id = "language"
    has_questions = True

    def ask(self, ctx: Context) -> dict[str, Any]:
        t, ui, general = ctx.t, ctx.ui, ctx.settings.general
        if ctx.quiet(self.id):
            return {"language": general.language, "name": general.own_name}
        choices = [Choice("auto", t("language.auto"), recommended=True)]
        choices += [Choice(code, name) for code, name in TRANSCRIPT_LANGUAGES]
        if general.language not in {c.value for c in choices}:
            choices.append(Choice(general.language, general.language))
        choices.append(Choice("other", t("language.other")))
        language = ctx.choose(t("language.q"), choices, general.language)
        if language == "other":
            language = ui.ask(
                t("language.code_q"),
                validate=lambda v: None if LANGUAGE_CODE.match(v) else t("language.code_bad"),
            )
        ui.line(t("language.name_hint"), dim=True)
        default_name = general.own_name or (ctx.system.user_full_name() if ctx.mode != "review" else "")
        name = ui.ask(t("language.name_q"), default_name)
        return {"language": language, "name": "" if name == "-" else name}

    def act(self, ctx: Context, answers: dict[str, Any]) -> Outcome:
        t = ctx.t

        def save(settings: config.Settings) -> None:
            settings.general.language = answers["language"]
            settings.general.own_name = answers["name"]

        ctx.update(save)
        language = t("language.auto") if answers["language"] == "auto" else answers["language"]
        ctx.ui.status("ok", t("language.saved_language", language=language))
        ctx.ui.status("ok", t("language.saved_name", name=answers["name"] or t("language.no_name")))
        return "ok"


# ---- 5. outputs --------------------------------------------------------------------------------


class Outputs(Step):
    id = "outputs"
    has_questions = True

    def ask(self, ctx: Context) -> dict[str, Any]:
        t, ui, opt = ctx.t, ctx.ui, ctx.opt
        outs = ctx.settings.outputs
        uniform = len({o.dir for o in outs}) <= 1 and len({o.filename for o in outs}) <= 1
        folder = outs[0].dir if outs else str(paths.default_output_dir())
        template = outs[0].filename if outs else DEFAULT_FILENAME
        quiet = ctx.quiet(self.id)
        # No outputs at all is a choice the settings page offers (a webhook-only setup): it stays.
        off = not outs and quiet and ctx.preserving and opt.formats is None
        types = [] if off else [o.type for o in outs] or list(DEFAULT_FORMATS)
        if off:
            folder = None
        sample = sample_transcript(t("outputs.sample_title"))
        if not uniform:  # different folders or names per format: only the settings page edits them
            template = None
            if opt.output_dir is None:
                ui.status("warn", t("outputs.mixed"))
                folder = None
        elif not quiet:
            if opt.output_dir is None:
                folder = normal_dir(
                    ui.ask(
                        t("outputs.folder_q"),
                        folder,
                        validate=lambda v: None if v.strip() else t("outputs.folder_empty"),
                        shown_default=home_short(folder),
                    )
                )
            ui.line(t("outputs.template_hint"), dim=True)
            ui.line(t("outputs.example", name=render_filename(template, sample, "md")), dim=True)
            template = ui.ask(
                t("outputs.template_q"), template, validate=lambda v: self._template_problem(ctx, v)
            )
        if opt.output_dir is not None:
            folder = opt.output_dir
        if opt.formats is not None:
            types = list(opt.formats)
        elif not quiet:
            choices = [
                Choice(kind, FORMAT_LABELS.get(kind, kind), t(f"outputs.format_{kind}"))
                for kind in config.OUTPUT_TYPES
            ]
            while True:
                types = ui.checklist(t("outputs.formats_q"), choices, types, t("outputs.formats_hint"))
                if types:
                    break
                ui.status("warn", t("outputs.formats_none"))
        return {"folder": folder, "template": template, "types": types}

    @staticmethod
    def _template_problem(ctx: Context, template: str) -> str | None:
        try:
            render_filename(template, sample_transcript("x"), "md")
        except ValueError as exc:
            return str(exc)
        return None

    def act(self, ctx: Context, answers: dict[str, Any]) -> Outcome:
        t, ui = ctx.t, ctx.ui
        folder, template, types = answers["folder"], answers["template"], answers["types"]
        if folder is not None:
            try:
                ctx.system.ensure_dir(Path(folder).expanduser())
            except OSError as exc:
                raise SetupError(
                    t("outputs.folder_failed", folder=folder, error=exc), t("outputs.folder_fix")
                ) from None

        def save(settings: config.Settings) -> None:
            changes = {k: v for k, v in (("dir", folder), ("filename", template)) if v is not None}
            kept = [o.model_copy(update=changes) for o in settings.outputs if o.type in types]
            have = {o.type for o in kept}
            base_dir = folder or (
                settings.outputs[0].dir if settings.outputs else str(paths.default_output_dir())
            )
            base_name = template or (settings.outputs[0].filename if settings.outputs else DEFAULT_FILENAME)
            added = [
                config.OutputSettings(type=k, dir=base_dir, filename=base_name)
                for k in types
                if k not in have
            ]
            settings.outputs = kept + added

        ctx.update(save)
        if not ctx.settings.outputs:
            ui.status("ok", t("outputs.off"))
            return "ok"
        shown_folder = (
            home_short(folder) if folder else ", ".join(dict.fromkeys(o.dir for o in ctx.settings.outputs))
        )
        ui.status("ok", t("outputs.saved_folder", folder=shown_folder))
        sample = sample_transcript(t("outputs.sample_title"))
        names = [
            render_filename(o.filename, sample, _EXTENSIONS.get(o.type, o.type)) for o in ctx.settings.outputs
        ]
        ui.status("ok", t("outputs.saved_files", names=", ".join(dict.fromkeys(names))))
        return "ok"


_EXTENSIONS = {"markdown": "md"}


# ---- 6. recording ------------------------------------------------------------------------------


class Recording(Step):
    id = "recording"
    has_questions = True

    def _mode(self, platform: config.PlatformSettings) -> str:
        return platform.start if platform.enabled else "off"

    def ask(self, ctx: Context) -> dict[str, Any]:
        t, ui = ctx.t, ctx.ui
        platforms = ctx.settings.platforms
        if ctx.quiet(self.id):
            return {"modes": None}
        for mode in ("ask", "always", "manual"):
            ui.line(t(f"recording.explain_{mode}"), dim=True)
        rows = []
        for name, platform in platforms.items():
            soon = "" if name in SUPPORTED_PLATFORMS else t("recording.soon")
            rows.append((PLATFORM_LABELS.get(name, name), t(f"recording.mode_{self._mode(platform)}"), soon))
        ui.table([t("recording.col_platform"), t("recording.col_mode"), ""], rows)
        if ui.confirm(t("recording.keep_q"), True):
            return {"modes": None}
        modes = {}
        for name, platform in platforms.items():
            choices = [
                Choice("ask", t("recording.mode_ask"), recommended=True),
                Choice("always", t("recording.mode_always")),
                Choice("manual", t("recording.mode_manual")),
                Choice("off", t("recording.mode_off")),
            ]
            label = PLATFORM_LABELS.get(name, name)
            modes[name] = ctx.choose(t("recording.platform_q", platform=label), choices, self._mode(platform))
        return {"modes": modes}

    def act(self, ctx: Context, answers: dict[str, Any]) -> Outcome:
        modes = answers["modes"]
        if modes:

            def save(settings: config.Settings) -> None:
                for name, mode in modes.items():
                    platform = settings.platforms[name]
                    platform.enabled = mode != "off"
                    if mode != "off":
                        platform.start = mode

            ctx.update(save)
        summary = " · ".join(
            f"{PLATFORM_LABELS.get(n, n)}: {ctx.t('recording.mode_' + self._mode(p))}"
            for n, p in ctx.settings.platforms.items()
        )
        ctx.ui.status("ok", summary)
        return "ok"


# ---- 7. calendar -------------------------------------------------------------------------------


class Calendar(Step):
    id = "calendar"
    has_questions = True
    PROVIDERS = ("google", "yandex", "outlook", "other")

    def ask(self, ctx: Context) -> dict[str, Any]:
        t, ui = ctx.t, ctx.ui
        for cal in ctx.settings.calendars:
            ui.status("ok", t("calendar.existing", label=cal.label or cal.id))
        if ctx.opt.calendar_url:
            return {"url": ctx.opt.calendar_url}
        if ctx.quiet(self.id):
            return {"url": None}
        ui.line(t("calendar.lead"))
        choices = [Choice("skip", t("calendar.skip"), recommended=True)]
        choices += [Choice(p, t(f"calendar.{p}"), t("calendar.ical")) for p in self.PROVIDERS]
        provider = ctx.choose(t("calendar.q"), choices, "skip")
        if provider == "skip":
            return {"url": None}
        ui.panel(t(f"calendar.{provider}"), t(f"calendar.{provider}_steps").split("\n"))
        url = ui.ask(
            t("calendar.url_q"),
            secret=True,
            validate=lambda v: None if v.strip() else t("calendar.url_empty"),
        )
        return {"url": url.strip()}

    def act(self, ctx: Context, answers: dict[str, Any]) -> Outcome:
        t, ui = ctx.t, ctx.ui
        if not answers["url"]:
            if ctx.settings.calendars:
                return "ok"
            ui.status("skip", t("calendar.skipped"), "pleed calendar add")
            return "skipped"
        try:
            label, upcoming = ctx.system.add_calendar(answers["url"])
        except SetupError as exc:
            raise SetupError(t("calendar.failed", error=exc), t("calendar.failed_fix")) from None
        ctx.settings = ctx.system.read_settings()
        ui.status("ok", t("calendar.added", label=label))
        if upcoming:
            event = next((e for e in upcoming if e.get("has_call_link")), upcoming[0])
            link = t("calendar.with_link") if event.get("has_call_link") else ""
            title = event.get("title") or t("calendar.untitled")
            ui.status("info", t("calendar.next", when=when_text(event["start"]), title=title, link=link))
        else:
            ui.status("info", t("calendar.no_events"))
        return "ok"


# ---- 8. background service ---------------------------------------------------------------------


class Service(Step):
    id = "service"
    has_questions = True

    def ask(self, ctx: Context) -> dict[str, Any]:
        if not ctx.opt.service:
            return {"install": False}
        registered = ctx.existing.service in ("running", "stopped", "unsupported")
        finished = ctx.mode == "continue" and self.id in ctx.finished_before and self.id not in ctx.ask_again
        if ctx.mode == "keep" or finished:
            if registered:  # update: re-register it with this version, without a question
                return {"install": True}
            if finished:  # answered no in the run being continued
                return {"install": False}
            # keep mode with no service: doctor sends people here to install it, so do (or ask)
        if not ctx.opt.interactive or ctx.opt.yes or ctx.opt.express:
            return {"install": True}
        ctx.ui.line(ctx.t("service.lead"), dim=True)
        return {"install": ctx.ui.confirm(ctx.t("service.q"), True)}

    def act(self, ctx: Context, answers: dict[str, Any]) -> Outcome:
        t, ui = ctx.t, ctx.ui
        if not answers["install"]:
            ui.status("skip", t("service.skipped"), "pleed serve")
            return "skipped"
        if not ctx.system.install_service():
            ui.status("warn", t("service.unsupported"), "pleed serve")
            return "warn"
        ui.status("ok", t("service.installed"))
        health = ctx.system.wait_for_daemon()
        port = ctx.settings.server.port
        if health is None:
            raise SetupError(
                t("service.no_answer", port=port),
                t("service.no_answer_fix", log=paths.data_dir() / "daemon.log"),
            )
        version = str(health.get("version", "?"))
        if version != pleed.__version__:
            ui.status(
                "warn",
                t("service.version", running=version, installed=pleed.__version__),
                t("service.version_fix"),
            )
            return "warn"
        ui.status("ok", t("service.healthy", port=port, version=version))
        return "ok"


# ---- 9. browser extension ----------------------------------------------------------------------


class Extension(Step):
    id = "extension"

    def ask(self, ctx: Context) -> dict[str, Any]:
        if not ctx.opt.extension:
            return {"skip": True}
        paired = ctx.system.paired_count()
        if paired:
            # A pairing outlives an extension removed from the browser: check the browser itself.
            shown = pick_browser(ctx.system.detect_browsers(), ctx.system.default_browser())
            if shown is not None and ctx.system.extension_installed(shown) is False:
                return {"missing": shown.name}
            another = not ctx.quiet(self.id) and ctx.ui.confirm(
                ctx.t("extension.another_q", count=paired), False
            )
            if not another:
                return {"already": paired}
        return {}

    def act(self, ctx: Context, answers: dict[str, Any]) -> Outcome:
        t, ui, system = ctx.t, ctx.ui, ctx.system
        if answers.get("skip"):
            ui.status("skip", t("extension.skipped"), "pleed extension open")
            return "skipped"
        if answers.get("missing"):
            ui.status("warn", t("extension.missing", name=answers["missing"]))
        if answers.get("already"):
            ui.status("ok", t("extension.paired_before", count=answers["already"]))
            refreshed = system.refresh_extensions(ctx.t.lang)  # an upgrade brings a new build
            if refreshed:
                ui.status("ok", t("extension.refreshed"), "\n".join(refreshed))
            return "ok"
        if "chosen" not in answers and ctx.opt.express:  # no question: the browser this person uses
            found = system.detect_browsers()
            shown = pick_browser(found, system.default_browser())
            answers["chosen"] = [shown] if shown else []
            answers["others"] = [b for b in found if b is not shown]
        if "chosen" not in answers:
            found = system.detect_browsers()
            if not found:
                raise SetupError(t("extension.no_browser"), t("extension.no_browser_fix"))
            preferred = system.default_browser()
            selected = [preferred if preferred in {b.id for b in found} else found[0].id]
            if ctx.opt.interactive:  # only reached when a browser must be paired: worth asking
                choices = [Choice(b.id, b.name, t(f"extension.family_{b.family}")) for b in found]
                selected = ui.checklist(
                    t("extension.browsers_q"), choices, selected, t("extension.browsers_hint")
                )
            if not selected:
                ui.status("skip", t("extension.skipped"), "pleed extension open")
                return "skipped"
            answers["chosen"] = [b for b in found if b.id in selected]
        chosen: list[Browser] = answers["chosen"]
        if not answers.get("opened"):
            for browser in chosen:
                ui.panel(browser.name, system.open_extension(browser, ctx.t.lang))
            if ctx.opt.express and not chosen:  # none recognised: it may be one setup does not know
                ui.status("warn", t("extension.none_found"))
                for family, lines in system.generic_extension_steps(ctx.t.lang):
                    ui.panel(t(f"extension.generic_{family}"), lines)
            others = answers.get("others") or []
            if others:  # one line: the command names the browser, or each name shows its id
                if len(others) == 1:
                    names, target = others[0].name, others[0].id
                else:
                    names, target = ", ".join(f"{b.name} ({b.id})" for b in others), "<name>"
                ui.status(
                    "info", t("extension.others", names=names), f"pleed extension open --browser {target}"
                )
            answers["opened"] = True
            if ctx.opt.interactive and not ctx.opt.express:  # express: the pairing wait proves it loaded
                ui.pause(t("extension.loaded_q"))
        port = ctx.settings.server.port
        if system.daemon_health() is None:  # nothing could pair: fail now instead of a 10-minute wait
            raise SetupError(t("extension.daemon_down", port=port), t("extension.daemon_fix"))
        before = system.paired_count()
        code = system.new_pairing_code()
        ui.line(t("extension.enter_code"))
        labels = {
            "title": t("extension.code_title"),
            "subtitle": t("extension.code_subtitle"),
            "waiting": t("extension.waiting", left="{left}"),
            "hint": t("extension.hint"),
        }
        polls = 0

        def poll() -> PollResult:
            nonlocal polls
            if system.paired_count() > before:
                return "paired"
            polls += 1
            if polls % DAEMON_CHECK_POLLS == 0 and system.daemon_health() is None:
                return "down"
            return None

        result = ui.pairing(code, CODE_TTL_S, poll, system.clock, system.sleep, labels)
        if result == "stopped":  # Ctrl-C while waiting: skip pairing, setup goes on to the summary
            ui.status("skip", t("extension.pair_stopped"), "pleed pair")
            return "skipped"
        if result == "down":
            raise SetupError(t("extension.daemon_gone"), t("extension.daemon_fix"))
        if result == "expired":
            raise SetupError(t("extension.expired"), t("extension.expired_fix"))
        if ctx.opt.express:  # the code may have been typed into another browser than the one shown
            ui.status("ok", t("extension.paired_any"))
        else:
            ui.status("ok", t("extension.paired", browsers=", ".join(b.name for b in chosen)))
        return "ok"


def pick_browser(found: list[Browser], preferred: str | None) -> Browser | None:
    """The browser express shows the steps for: the system default when it is supported and installed,
    else the first one found; None when no supported browser was found."""
    return next((b for b in found if b.id == preferred), found[0] if found else None)


def _engine_default_model(engine: str) -> str | None:
    try:
        model = getattr(engines.registry[engine]({}), "model", None)
    except Exception:  # an engine that cannot even be built without its options: no name to show
        return None
    return str(model) if model else None


# ---- 10. summary -------------------------------------------------------------------------------


class Summary(Step):
    id = "summary"

    def act(self, ctx: Context, answers: dict[str, Any]) -> Outcome:
        t, ui = ctx.t, ctx.ui
        for check in ctx.system.doctor(ctx.t.lang):
            kind = "fail" if not check.ok else "warn" if check.warn else "ok"
            ui.status(kind, check.message, "" if kind == "ok" else check.fix)
        folder = ctx.settings.outputs[0].dir if ctx.settings.outputs else str(paths.default_output_dir())
        tips = [
            t("summary.tip_call"),
            t("summary.tip_sessions"),
            t("summary.tip_folder", folder=escape(home_short(folder))),  # intro reads markup
        ]
        if not ctx.opt.express:  # express ends on its own line about the settings page
            tips.append(t("summary.tip_settings"))
        ui.intro(t("summary.tip_title"), tips)
        failed = [t(f"{step}.title") for step, outcome in ctx.results.items() if outcome == "failed"]
        if failed:
            ui.status("warn", t("summary.unfinished", steps=", ".join(failed)), t("summary.rerun"))
        else:
            ui.status("ok", t("summary.done"))
        self._record(ctx, bool(failed))
        if ctx.opt.express:
            self._express_end(ctx)
        return "ok"

    @staticmethod
    def _express_end(ctx: Context) -> None:
        """Where everything express did not ask about is changed, and that page opened in the browser:
        only in a terminal run, with a screen, and with a daemon that can serve it."""
        t, ui, system = ctx.t, ctx.ui, ctx.system
        if ctx.existing.paired and ctx.results.get("extension") == "ok":
            ui.status("info", t("summary.pair_more"), "pleed pair")
        can_open = ctx.opt.interactive and system.daemon_health() is not None
        opened = can_open and system.open_settings()
        fix = t("summary.settings_opened") if opened else t("summary.settings_open")
        ui.status("info", t("summary.settings_page"), fix)

    @staticmethod
    def _record(ctx: Context, failed: bool) -> None:
        """Remember how the run ended: a later ``pleed setup`` offers to continue an unfinished one."""
        if ctx.mode is None:
            return
        if ctx.mode == "keep":
            if failed:
                return  # a repair that did not finish leaves the record of the last full run
            progress: dict[str, Any] = {"completed": list(STEPS), "finished": True}
        else:
            progress = ctx.progress
            progress["finished"] = not failed
        progress["version"] = pleed.__version__
        ctx.system.save_progress(progress)


def phases(steps: list[Step], express: bool) -> list[Phase]:
    """How ``steps`` show on screen. The full wizard: one numbered step each. Express: the welcome
    without a header, and the four steps it answers with defaults (language, outputs, recording,
    calendar) under one «Settings» header, so six numbered steps."""
    if not express:
        return [Phase(f"{step.id}.title", [step]) for step in steps]
    by_id = {step.id: step for step in steps}

    def one(step_id: str) -> Phase:
        return Phase(f"{step_id}.title", [by_id[step_id]])

    defaults = [by_id[i] for i in ("language", "outputs", "recording", "calendar")]
    return [
        Phase(None, [by_id["welcome"]]),
        one("system"),
        one("transcription"),
        Phase("express.settings_title", defaults, "express.settings_lead"),
        one("service"),
        one("extension"),
        one("summary"),
    ]


def all_steps(settings_error: Exception | None) -> list[Step]:
    """The steps in order; ``settings_error`` is why the settings could not be read (None: they could)."""
    return [
        Welcome(),
        SystemCheck(settings_error),
        Transcription(),
        Language(),
        Outputs(),
        Recording(),
        Calendar(),
        Service(),
        Extension(),
        Summary(),
    ]
