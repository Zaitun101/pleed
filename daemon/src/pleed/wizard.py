"""``pleed setup``: the guided first run, from welcome to a passing ``doctor``.

Two ways through the same steps. Express (a plain ``pleed setup``) asks nothing: it keeps whatever the
settings already hold, takes the recommendation for this machine for the rest (engine and model,
language ``auto``, default folder and formats, «ask» before recording, no calendar), downloads the
model, installs the service and shows a pairing code: the person only types it into the extension.
At the end it opens the settings page, where every choice it skipped is made. ``pleed setup
--custom`` is the full ten-step wizard that asks each question. ``--non-interactive`` answers like
express for scripts (no terminal needed, no settings page). Express and non-interactive never change
a value the settings hold: not an empty output list, not the order of the engine list.

The flow is a list of steps over two seams: ``System`` (everything that touches the machine: service,
downloads, keychain, browsers, network) and ``UI`` (the screen, see ``wizard_ui``). Both are injected,
so a test drives the whole wizard offline with scripted answers.

Each step asks its questions (``ask``), then does its work (``act``). When the work fails, the user
can try again, answer differently or skip; nothing in the flow is a dead end and the run always ends
in the ``doctor`` summary. Settings change only when a step succeeds, and each change is a fresh
load-modify-save, so Ctrl-C at any point leaves the settings as the last finished step left them. A
re-run never wipes anything: express repairs and completes it with the kept settings (pairing only
when no browser is paired yet); the full wizard offers to repair, review or continue.
"""

from __future__ import annotations

import traceback
from typing import Any

from pleed import config
from pleed.cli_i18n import pick_language
from pleed.wizard_base import (
    EXIT_FAILED,
    EXIT_INTERRUPTED,
    EXIT_OK,
    EXIT_USAGE,
    MODELS,
    STEPS,
    Context,
    EngineStatus,
    Existing,
    Machine,
    Options,
    Outcome,
    Quit,
    Recommendation,
    SetupError,
    Step,
    System,
    chain_with_first,
    one_line,
    read_progress,
    recommend,
    resolve_model,
    size_text,
    write_progress,
)
from pleed.wizard_steps import Transcription, all_steps, phases, unknown_model_text
from pleed.wizard_text import Texts
from pleed.wizard_ui import UI, Choice

__all__ = [
    "EXIT_FAILED",
    "EXIT_INTERRUPTED",
    "EXIT_OK",
    "EXIT_USAGE",
    "MODELS",
    "STEPS",
    "EngineStatus",
    "Existing",
    "Machine",
    "Options",
    "Recommendation",
    "SetupError",
    "System",
    "Texts",
    "chain_with_first",
    "read_progress",
    "recommend",
    "resolve_model",
    "run",
    "size_text",
    "write_progress",
]


def run(system: System, ui: UI, options: Options) -> int:
    """Run the wizard; the process exit code (0 done, 1 a step failed or could not start, 130 stopped)."""
    options.express = options.express and options.interactive  # express is the terminal way
    existing = system.existing()
    try:
        settings = system.read_settings()
        settings_error = None
    except Exception as exc:  # shown by the system step, which refuses to go on over it
        settings, settings_error = config.Settings(), exc
    t = Texts(options.lang or pick_language(settings.general.ui_language))
    machine = system.machine()
    ctx = Context(system, ui, options, t, machine, recommend(machine), existing, settings)
    if options.model is not None:  # check --model before anything runs: a typo must not download
        engine = Transcription.flag_engine(ctx)
        resolved = resolve_model(engine, options.model) if engine else options.model
        if resolved is None and engine is not None:
            message = unknown_model_text(t, engine, options.model)
            if not options.interactive or options.express:  # nobody would be asked: stop before a download
                ui.status("fail", message)
                return EXIT_USAGE
        elif resolved is not None:
            options.model = resolved
    plan = phases(all_steps(settings_error), options.express)
    total = sum(1 for phase in plan if phase.title)
    number = 0
    try:
        for phase in plan:
            if phase.title:
                number += 1
                ui.header(t("step", number=number, total=total), t(phase.title))
            if phase.lead:
                ui.line(t(phase.lead), dim=True)
            for step in phase.steps:
                outcome = run_step(ctx, step)
                ctx.results[step.id] = outcome
                if outcome != "failed":
                    ctx.mark_done(step.id)
    except KeyboardInterrupt:
        ui.line()
        ui.intro(
            t("paused.title"),
            [t("paused.body", number=max(number, 1), total=total), t("paused.resume")],
        )
        return EXIT_INTERRUPTED
    except Quit:
        ui.status("fail", t("quit.body"), t("quit.fix"))
        return EXIT_FAILED
    return EXIT_FAILED if "failed" in ctx.results.values() else EXIT_OK


def run_step(ctx: Context, step: Step) -> Outcome:
    t, ui = ctx.t, ctx.ui
    answers: dict[str, Any] | None = None
    while True:
        try:
            if answers is None:
                answers = step.ask(ctx)
            return step.act(ctx, answers)
        except SetupError as failure:
            ui.status("fail", str(failure), failure.fix)
            fatal, suggest = failure.fatal, failure.suggest
        except (KeyboardInterrupt, Quit):
            raise
        except Exception as exc:  # a bug or an odd system state must not end the wizard
            ctx.system.log(f"{step.id}: {traceback.format_exc()}")
            text = f"{type(exc).__name__}: {exc}"
            ui.status("fail", one_line(text, ui.width() - 6), t("failed.unexpected"))
            fatal, suggest = False, "retry"
        if not ctx.opt.interactive:
            if fatal:
                raise Quit
            ui.status("skip", t("failed.skipped"))
            return "failed"
        if suggest != "change" or fatal or not step.has_questions:
            suggest = "retry"
        choices = [Choice("retry", t("failed.retry"), recommended=suggest == "retry")]
        if fatal:
            choices.append(Choice("quit", t("failed.quit")))
        else:
            if step.has_questions:
                choices.append(Choice("change", t("failed.change"), recommended=suggest == "change"))
            choices.append(Choice("skip", t("failed.skip")))
        picked = ctx.choose(t("failed.what"), choices, suggest)
        if picked == "quit":
            raise Quit
        if picked == "skip":
            ui.status("skip", t("failed.skipped"))
            return "failed"
        if picked == "change":
            ctx.ask_again.add(step.id)
            answers = None
