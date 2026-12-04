"""The terminal face of the setup wizard: one visual language (step header, ✓ ! ✗ status lines, numbered
choices with the recommended one marked) drawn with rich.

``RichUI`` holds no wizard logic: it shows what it is given and reads answers, either from the keyboard
(click prompts, so typer's test runner and hidden input work) or, in tests, from a script whose answers
are echoed into the console as if typed.
"""

from __future__ import annotations

import contextlib
import math
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

import click
from rich.align import Align
from rich.console import Console, Group
from rich.live import Live
from rich.padding import Padding
from rich.panel import Panel
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    TextColumn,
    TimeRemainingColumn,
    TransferSpeedColumn,
)
from rich.rule import Rule
from rich.table import Table
from rich.text import Text

__all__ = ["Choice", "PairingResult", "PollResult", "RichUI", "Status", "UI", "big_code", "spaced_code"]

Status = Literal["ok", "warn", "fail", "info", "skip"]
DownloadProgress = Callable[[int | None, int | None, str], None]
PollResult = Literal["paired", "down"] | None  # None: keep waiting
PairingResult = Literal["paired", "down", "expired", "stopped"]

_MARKS: dict[str, tuple[str, str]] = {
    "ok": ("✓", "green"),
    "warn": ("!", "yellow"),
    "fail": ("✗", "red"),
    "info": ("›", "cyan"),
    "skip": ("–", "dim"),
}
ACCENT = "cyan"
BIG_CODE_MIN_WIDTH = 56  # narrower terminals get the spaced code only
NUMBER_PROMPT = "Type a number"  # what a numbered menu's input line says; the wizard passes its translation


@dataclass(frozen=True)
class Choice:
    value: str
    label: str
    note: str = ""
    recommended: bool = False


class UI(Protocol):
    """What the wizard needs from a screen. Prompts are only called when an answer is really wanted."""

    def header(self, counter: str, title: str) -> None: ...
    def intro(self, title: str, lines: Sequence[str]) -> None: ...
    def panel(self, title: str, lines: Sequence[str]) -> None: ...
    def line(self, text: str = "", *, dim: bool = False) -> None: ...
    def status(self, kind: Status, text: str, fix: str = "") -> None: ...
    def table(self, headers: Sequence[str], rows: Sequence[Sequence[str]]) -> None: ...
    def choose(
        self, prompt: str, choices: Sequence[Choice], default: str, number_prompt: str = ...
    ) -> str: ...
    def checklist(
        self, prompt: str, choices: Sequence[Choice], selected: Sequence[str], hint: str
    ) -> list[str]: ...
    def ask(
        self,
        prompt: str,
        default: str = "",
        *,
        secret: bool = False,
        validate: Callable[[str], str | None] | None = None,
        shown_default: str | None = None,
    ) -> str: ...
    def confirm(self, prompt: str, default: bool) -> bool: ...
    def pause(self, prompt: str) -> None: ...
    def width(self) -> int: ...
    def download(self, label: str) -> contextlib.AbstractContextManager[DownloadProgress]: ...
    def pairing(
        self,
        code: str,
        seconds: int,
        poll: Callable[[], PollResult],
        clock: Callable[[], float],
        sleep: Callable[[float], None],
        labels: dict[str, str],
    ) -> PairingResult: ...


# 3x5 digits; every cell is drawn two characters wide.
_DIGITS = {
    "0": ("███", "█ █", "█ █", "█ █", "███"),
    "1": (" █ ", "██ ", " █ ", " █ ", "███"),
    "2": ("███", "  █", "███", "█  ", "███"),
    "3": ("███", "  █", " ██", "  █", "███"),
    "4": ("█ █", "█ █", "███", "  █", "  █"),
    "5": ("███", "█  ", "███", "  █", "███"),
    "6": ("███", "█  ", "███", "█ █", "███"),
    "7": ("███", "  █", " █ ", " █ ", " █ "),
    "8": ("███", "█ █", "███", "█ █", "███"),
    "9": ("███", "█ █", "███", "  █", "███"),
}


def spaced_code(code: str) -> str:
    """``482917`` -> ``482 917``: easier to read and type."""
    return f"{code[:3]} {code[3:]}" if len(code) == 6 else code


def big_code(code: str) -> str:
    """The code in block digits, five lines high, a wider gap between the two halves."""
    rows = []
    for row in range(5):
        parts = []
        for index, digit in enumerate(code):
            cells = "".join(ch * 2 for ch in _DIGITS[digit][row])
            gap = "    " if index == 3 else "  " if index else ""
            parts.append(gap + cells)
        rows.append("".join(parts))
    return "\n".join(rows)


def _clock_text(seconds: float) -> str:
    seconds = max(0, int(seconds + 0.999))
    return f"{seconds // 60}:{seconds % 60:02d}"


class RichUI:
    def __init__(self, console: Console, *, script: list[str] | None = None) -> None:
        self.console = console
        self._script = script

    # ---- output ----------------------------------------------------------------------------

    def header(self, counter: str, title: str) -> None:
        """``counter`` is the translated «Step 3/10»."""
        self.console.print()
        heading = Text.assemble((f" {counter} ", "dim"), ("· ", "dim"), (f"{title} ", f"bold {ACCENT}"))
        self.console.print(Rule(heading, align="left", style=ACCENT))

    def intro(self, title: str, lines: Sequence[str]) -> None:
        body = Text("\n").join(Text.from_markup(line) for line in lines)
        self.console.print(
            Panel(body, title=Text(title, style=f"bold {ACCENT}"), border_style=ACCENT, padding=(1, 2))
        )

    def panel(self, title: str, lines: Sequence[str]) -> None:
        body = Text("\n").join(Text(line) for line in lines)
        self.console.print(Panel(body, title=title, title_align="left", border_style="dim", padding=(0, 1)))

    def line(self, text: str = "", *, dim: bool = False) -> None:
        self.console.print(Padding(Text(text, style="dim" if dim else ""), (0, 0, 0, 2)))

    def status(self, kind: Status, text: str, fix: str = "") -> None:
        """``✓ text``; a long text wraps under itself, the fix goes dim below it."""
        mark, colour = _MARKS[kind]
        grid = Table.grid(padding=(0, 1))
        grid.add_column(width=3, justify="right")
        grid.add_column()
        grid.add_row(Text(mark, style=f"bold {colour}"), Text(text))
        if fix:
            grid.add_row("", Text(fix, style="dim"))
        self.console.print(grid)

    def table(self, headers: Sequence[str], rows: Sequence[Sequence[str]]) -> None:
        table = Table(show_edge=False, box=None, padding=(0, 2), header_style="dim")
        for heading in headers:
            table.add_column(heading)
        for row in rows:
            table.add_row(*row)
        self.console.print(table)

    # ---- input -----------------------------------------------------------------------------

    def _read(self, prompt: str, *, secret: bool = False) -> str:
        """One line of input after ``prompt``. Ctrl-C and a closed input end the wizard (the caller
        catches ``KeyboardInterrupt``)."""
        if self._script is not None:
            if not self._script:
                raise KeyboardInterrupt  # the script ran out: like a user who stopped answering
            answer = self._script.pop(0)
            shown = "•" * min(len(answer), 12) if secret else answer
            self.console.print(Text.from_markup(prompt) + Text(shown, style="bold"))
            return answer
        self.console.print(Text.from_markup(prompt), end="")
        try:
            return click.prompt("", prompt_suffix="", default="", show_default=False, hide_input=secret)
        except click.exceptions.Abort:
            self.console.print()
            raise KeyboardInterrupt from None

    def _options(self, choices: Sequence[Choice]) -> None:
        """Numbered lines, all drawn alike: nothing that looks like a cursor, since the arrow keys do
        not move one. The recommended choice has a ★ after its label; the default is the number the
        prompt shows."""
        for number, choice in enumerate(choices, start=1):
            label = Text.assemble((f"    {number}. ", ACCENT), choice.label)
            if choice.recommended:
                label.append("  ★", style="green")
            if choice.note:
                label.append(f"  {choice.note}", style="dim")
            self.console.print(label)

    def choose(
        self, prompt: str, choices: Sequence[Choice], default: str, number_prompt: str = NUMBER_PROMPT
    ) -> str:
        """``prompt`` is the question, shown above the choices; the input line says ``number_prompt``
        (the translated «Type a number») with the default's number."""
        self.console.print(Text.assemble("  ", (prompt, "bold")))
        self._options(choices)
        default_number = next((i for i, c in enumerate(choices, start=1) if c.value == default), 1)
        while True:
            answer = self._read(f"  {number_prompt} [dim]\\[{default_number}][/dim] ").strip()
            if not answer:
                return default
            picked = _match(answer, choices)
            if picked is not None:
                return picked
            self.status("warn", f"{answer!r}?  1–{len(choices)}")

    def checklist(
        self, prompt: str, choices: Sequence[Choice], selected: Sequence[str], hint: str
    ) -> list[str]:
        for number, choice in enumerate(choices, start=1):
            box = "[x]" if choice.value in selected else "[ ]"
            label = Text.assemble((f"    {box} {number}. ", ACCENT), choice.label)
            if choice.note:
                label.append(f"  {choice.note}", style="dim")
            self.console.print(label)
        self.console.print(Text(f"    {hint}", style="dim"))
        while True:
            answer = self._read(f"  {prompt} ").strip()
            if not answer:
                return [c.value for c in choices if c.value in selected]
            picked = [_match(part, choices) for part in answer.replace(",", " ").split()]
            if picked and None not in picked:
                wanted = set(picked)
                return [c.value for c in choices if c.value in wanted]
            self.status("warn", f"{answer!r}?  1–{len(choices)}")

    def ask(
        self,
        prompt: str,
        default: str = "",
        *,
        secret: bool = False,
        validate: Callable[[str], str | None] | None = None,
        shown_default: str | None = None,
    ) -> str:
        """``shown_default``: how the default is displayed (a long path as ``~/…``); Enter still gives
        ``default``."""
        display = shown_default or default
        shown = f" [dim]\\[{_escape(display)}][/dim]" if display and not secret else ""
        while True:
            answer = self._read(f"  {prompt}{shown} ", secret=secret).strip() or default
            problem = validate(answer) if validate else None
            if problem is None:
                return answer
            self.status("warn", problem)

    def confirm(self, prompt: str, default: bool) -> bool:
        hint = "Y/n" if default else "y/N"
        while True:
            answer = self._read(f"  {prompt} [dim]\\[{hint}][/dim] ").strip().lower()
            if not answer:
                return default
            if answer in ("y", "yes", "д", "да"):
                return True
            if answer in ("n", "no", "н", "нет"):
                return False

    def pause(self, prompt: str) -> None:
        self._read(f"  [dim]{prompt}[/dim] ")

    def width(self) -> int:
        return self.console.width

    # ---- long operations -----------------------------------------------------------------------

    @contextlib.contextmanager
    def download(self, label: str) -> Iterator[DownloadProgress]:
        """A byte progress bar; messages without byte counts are printed as dim lines above it. Not on a
        terminal (a log, a pipe) only the messages are printed: a bar cannot redraw there."""
        if not self.console.is_terminal:

            def note(done: int | None, total: int | None, message: str) -> None:
                if not total:
                    self.console.print(Text("    " + message, style="dim"))

            yield note
            return
        progress = Progress(
            TextColumn("  [progress.description]{task.description}"),
            BarColumn(bar_width=28),
            DownloadColumn(),
            TransferSpeedColumn(),
            TimeRemainingColumn(),
            console=self.console,
            transient=True,  # the bar goes once done; a ✓ or ✗ line follows
        )
        task = progress.add_task(label, total=None)

        def update(done: int | None, total: int | None, message: str) -> None:
            if total:
                progress.update(task, total=total, completed=done or 0)
            else:
                progress.console.print(Text("    " + message, style="dim"))

        with progress:
            yield update

    def pairing(
        self,
        code: str,
        seconds: int,
        poll: Callable[[], PollResult],
        clock: Callable[[], float],
        sleep: Callable[[float], None],
        labels: dict[str, str],
    ) -> PairingResult:
        """Show the code large and wait until ``poll`` reports the pairing (``paired``) or a daemon that
        went away (``down``), or the code expires (``expired``). Ctrl-C stops waiting (``stopped``)
        instead of ending setup. On a terminal the countdown updates in place; elsewhere a line is
        printed every minute."""
        deadline = clock() + seconds

        def view(remaining: float) -> Group:
            big = self.console.width >= BIG_CODE_MIN_WIDTH
            # One left-aligned block centred as a whole: centring line by line would shift the rows
            # that end in blanks.
            code_text = Align.center(
                Text(big_code(code) if big else spaced_code(code), style=f"bold {ACCENT}")
            )
            body = Group(code_text, Text(""), Text(spaced_code(code), style="bold", justify="center"))
            card = Panel(
                body, title=labels["title"], subtitle=labels["subtitle"], border_style=ACCENT, padding=(1, 4)
            )
            wait = Text.assemble(
                ("  ⧗ ", ACCENT),
                labels["waiting"].format(left=_clock_text(remaining)),
                ("  ·  " + labels["hint"], "dim"),
            )
            return Group(card, wait)

        def wait(update: Callable[[float], None]) -> PairingResult:
            while True:
                result = poll()
                if result is not None:
                    return result
                remaining = deadline - clock()
                if remaining <= 0:
                    return "expired"
                update(remaining)
                sleep(1.0)

        try:
            if self.console.is_terminal:
                with Live(view(seconds), console=self.console, refresh_per_second=4, transient=False) as live:
                    return wait(lambda remaining: live.update(view(remaining)))
            self.console.print(view(seconds))
            shown = [math.ceil(seconds / 60)]

            def minute_line(remaining: float) -> None:
                minutes = math.ceil(remaining / 60)
                if minutes < shown[0]:  # a minute boundary passed: one line, never a flood
                    shown[0] = minutes
                    left = labels["waiting"].format(left=_clock_text(remaining))
                    self.console.print(Text("  ⧗ " + left, style="dim"))

            return wait(minute_line)
        except KeyboardInterrupt:
            self.console.print()
            return "stopped"


def _escape(text: str) -> str:
    return text.replace("[", "\\[")


def _match(answer: str, choices: Sequence[Choice]) -> str | None:
    """A choice by its number, its value, its label as shown, or a unique start of its value."""
    if answer.isdigit() and 1 <= int(answer) <= len(choices):
        return choices[int(answer) - 1].value
    lowered = answer.lower()
    for choice in choices:
        if choice.value.lower() == lowered:
            return choice.value
    for choice in choices:
        if choice.label.lower() == lowered:
            return choice.value
    starts = [c.value for c in choices if c.value.lower().startswith(lowered)]
    return starts[0] if len(starts) == 1 else None
