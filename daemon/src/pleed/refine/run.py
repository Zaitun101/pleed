"""Refine one stored session: the LLM pass over ``transcript.json``, then the outputs and hooks, once.

With refine on, the pipeline stops after writing ``transcript.json`` (every segment with its
recognised hypotheses); this module finishes the session. Segments go to the provider in chunks of
``prompt.CHUNK``, in time order; each answer passes the guard segment by segment. Speakers and times
are never read from an answer: only the text of a segment the guard accepts changes.

- **Resume.** Each answered chunk is appended to ``refine.partial.jsonl`` (``{"i", "t", "h"}`` per
  segment: its index, the model's raw text or null for a line it left out, and a digest of the
  hypotheses it answered), and a later run asks only for chunks not all there. A restart, «Улучшить»
  after a cap and «Улучшить снова» after an undo all reuse it; a full re-transcription drops it (the
  queue does; the digest also refuses answers given for other text).
- **Failures.** A permanent provider error (missing CLI, logged out, bad key, quota) stops at once; any
  other error is retried once, then that chunk stays as recognised. Three chunks in a row failing
  stops too. The whole pass has one cap (``refine.timeout_s``): past it the answered chunks are kept.
  Whatever happens, the session gets outputs: ``refined`` (all chunks answered), ``partial`` (some),
  ``fallback`` (none, with the reason). Refine never fails a session.
- **Modes.** ``refine`` asks the model; ``plain`` writes the recognised text with status ``fallback``
  (refine turned off, or given up); ``revert`` writes the recognised text with status ``reverted``
  (the user's «Вернуть без ИИ»; the edit count stays so the UI can offer «Улучшить снова»). Neither
  needs audio or a provider.

Run as ``python -m pleed.refine.run <session_dir> [--mode refine|plain|revert] [--reason TEXT]``: the
last stdout line is the pipeline's result line plus ``"refine": {"status", "edits", "reason"}``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pleed import config, hooks
from pleed.config import Settings
from pleed.model import RefineInfo, Segment, Transcript
from pleed.outputs.base import display_names
from pleed.pipeline.run import (
    TRANSCRIPT_FILENAME,
    _stdout_to_stderr,
    record_hook_results,
    write_outputs,
    write_transcript,
)
from pleed.refine import suggestions
from pleed.refine.glossary import call_context, vocabulary
from pleed.refine.guard import judge
from pleed.refine.prompt import CHUNK, WHISPER_FAMILY, Line, build_prompt, parse_answer
from pleed.refine.providers import CodexProvider, Provider, ProviderError, make_provider, resolve_codex_model

__all__ = [
    "CHUNK_TIMEOUT_S",
    "PARTIAL_FILE",
    "PENDING_FILE",
    "Mode",
    "main",
    "model_of",
    "refine_session",
]

log = logging.getLogger("pleed.refine")

Mode = Literal["refine", "plain", "revert"]

PENDING_FILE = "refine.pending"  # the session waits for its refine pass (written by the queue)
PARTIAL_FILE = "refine.partial.jsonl"  # answered chunks, for resuming
CHUNK_TIMEOUT_S = 300.0  # one request; the bench answered a chunk in ~40 s
MAX_FAILED_CHUNKS_IN_A_ROW = 3  # past this the provider is down, not unlucky: stop asking
TIME_LIMIT = {"ru": "лимит времени", "en": "time limit"}
# What the transcript says when the model could not help, by ``ProviderError.code``: a few plain words
# (the CLI's or the server's own text goes only to the log). ``{name}`` is the provider's label.
REASONS: dict[str, tuple[str, str]] = {
    "not_logged_in": ("{name} не залогинен", "{name} is not logged in"),
    "auth": ("ключ отклонён", "key rejected"),
    "quota": ("лимит исчерпан", "usage limit reached"),
    "not_found": ("программа или адрес не найдены", "program or address not found"),
    "network": ("нет связи", "no connection"),
    "timeout": ("не ответил вовремя", "did not answer in time"),
    "bad_output": ("непонятный ответ", "unreadable answer"),
}
GENERIC_REASON = ("ошибка ИИ", "AI error")
# The provider's name before one exists (it could not be made, or was never needed).
_PROVIDER_LABELS = {"claude-code": "Claude Code", "codex": "Codex"}


# --- hypotheses --------------------------------------------------------------------------------


def _main_key(transcript: Transcript) -> str:
    return transcript.engine or "main"


def _texts(seg: Segment, transcript: Transcript) -> tuple[str, str | None]:
    """``(main, second)`` as recognised. ``second`` is None when the call has no usable second
    engine (an empty second key is then ignored). The main text comes from ``hypotheses`` when there
    are any: ``text`` may already hold an earlier refinement."""
    if seg.hypotheses is None:
        return seg.text, None
    main = seg.hypotheses.get(_main_key(transcript), seg.text)
    if not transcript.second_engine:
        return main, None
    return main, seg.hypotheses.get(transcript.second_engine, "")


def _unrefined(main: str, second: str | None) -> str:
    """What a segment shows without the model: the main text, else what the second engine heard."""
    return main if main.strip() else (second or "")


def _digest(main: str, second: str | None) -> str:
    """Ties a cached answer to the text it answered."""
    raw = json.dumps([main, second], ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _second_first(transcript: Transcript) -> bool:
    """Whether the prompt shows the second engine's text as A: the prompt's rules expect a Whisper A
    and a literal B, whichever of the two is the main engine."""
    main, second = transcript.engine, transcript.second_engine
    return bool(second) and second in WHISPER_FAMILY and main not in WHISPER_FAMILY


# --- the cache of answered chunks ---------------------------------------------------------------


def _read_partial(path: Path) -> dict[int, tuple[str | None, str]]:
    """Segment index -> (answer text or None, digest). Unreadable lines (a write torn by a crash)
    are skipped: their chunk is simply asked again."""
    cached: dict[int, tuple[str | None, str]] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return cached
    for line in lines:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if not isinstance(item, dict):
            continue
        i, text, digest = item.get("i"), item.get("t"), item.get("h")
        valid_i = isinstance(i, int) and not isinstance(i, bool) and i >= 0
        if valid_i and isinstance(digest, str) and (text is None or isinstance(text, str)):
            cached[i] = (text, digest)
    return cached


def _append_partial(path: Path, entries: list[dict[str, Any]]) -> None:
    """Add one chunk's answers in one write; a torn last line from a crash is closed first, so the
    new lines stay readable."""
    data = "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries)
    try:
        with path.open("ab+") as f:
            if f.tell() > 0:
                f.seek(-1, 2)
                if f.read(1) != b"\n":
                    data = "\n" + data
            f.write(data.encode("utf-8"))
    except OSError as exc:  # the answers are still used for this run, only a resume loses them
        log.warning("cannot save refine progress: %s", exc)


# --- the pass ----------------------------------------------------------------------------------


@dataclass
class _Pass:
    answers: dict[int, str | None] = field(default_factory=dict)  # segment index -> raw answer
    chunks: int = 0
    done: int = 0
    reason: str | None = None


def model_of(provider: Provider) -> str:
    """The model as the transcript names it: Claude's alias, Codex's resolved slug with its effort,
    the server's model id; empty for a command (the model is part of it)."""
    if isinstance(provider, CodexProvider):
        slug = resolve_codex_model(provider.model, codex_path=provider.path)
        return f"{slug} ({provider.effort})" if provider.effort else slug
    return str(getattr(provider, "model", "") or "")


class _Asker:
    """One request per chunk, retried once; ``stop`` says why no more chunks should be asked."""

    def __init__(self, provider: Provider | None, settings: Settings, clock: Callable[[], float]) -> None:
        self._provider = provider
        self._settings = settings
        self._clock = clock
        self.deadline = clock() + settings.refine.timeout_s
        self.stop: Literal["cap", "permanent", "failures"] | None = None
        self.first_error: str | None = None  # the code of the first error a chunk was lost to
        self._failed_in_a_row = 0

    @property
    def made(self) -> Provider | None:
        """The provider, if one was given or had to be made (None: every chunk came from the cache)."""
        return self._provider

    def _give_up(self, code: str) -> None:
        self.first_error = self.first_error or code

    def ask(self, prompt: str, ids: list[int]) -> dict[int, str] | None:
        """The parsed answer, or None (the chunk stays as recognised, ``stop`` may be set)."""
        if self._provider is None:
            try:
                self._provider = make_provider(self._settings.refine)
            except ProviderError as exc:  # nothing to ask: no program, no address, no model
                log.warning("refine provider unusable (%s): %s", exc.code, exc.message)
                self._give_up(exc.code)
                self.stop = "permanent"
                return None
            except Exception:  # a bug in the settings handling must not cost the session its outputs
                log.exception("refine provider cannot be made")
                self._give_up("failed")
                self.stop = "permanent"
                return None
        code = "failed"
        for _attempt in range(2):
            remaining = self.deadline - self._clock()
            if remaining <= 0:
                self.stop = "cap"
                return None
            try:
                raw = self._provider.complete(prompt, min(CHUNK_TIMEOUT_S, remaining))
                answer = parse_answer(raw, ids)
            except ProviderError as exc:
                if self._clock() >= self.deadline:  # it ran out of time because the cap came
                    self.stop = "cap"
                    return None
                log.warning("refine request failed (%s): %s", exc.code, exc.message)
                code = exc.code
                if exc.permanent:
                    self._give_up(code)
                    self.stop = "permanent"
                    return None
            except Exception:  # a provider bug must not cost the session its outputs
                log.exception("refine request failed")
                code = "failed"
            else:
                self._failed_in_a_row = 0
                return answer
        # Only an error the chunk was lost to names the reason: one a retry got past does not.
        self._give_up(code)
        self._failed_in_a_row += 1
        if self._failed_in_a_row >= MAX_FAILED_CHUNKS_IN_A_ROW:
            self.stop = "failures"
        return None


def _ask_all(
    session_dir: Path,
    transcript: Transcript,
    settings: Settings,
    asker: _Asker,
    texts: list[tuple[str, str | None]],
    context: list[str],
) -> _Pass:
    order = sorted(range(len(transcript.segments)), key=lambda i: (transcript.segments[i].start_ms, i))
    chunks = [order[k : k + CHUNK] for k in range(0, len(order), CHUNK)]
    digests = [_digest(*t) for t in texts]
    partial = session_dir / PARTIAL_FILE
    cached = {
        i: text for i, (text, h) in _read_partial(partial).items() if i < len(texts) and h == digests[i]
    }

    swap = _second_first(transcript)
    engines = (
        [transcript.engine, transcript.second_engine] if transcript.second_engine else [transcript.engine]
    )
    if swap:
        engines.reverse()
    names = display_names(transcript, settings.aliases)

    result = _Pass(chunks=len(chunks))
    for chunk in chunks:
        if all(i in cached for i in chunk):
            result.answers.update({i: cached[i] for i in chunk})
            result.done += 1
            continue
        if asker.stop:
            continue
        lines = []
        for i in chunk:
            main, second = texts[i]
            hyps = [main] if second is None else ([second, main] if swap else [main, second])
            seg = transcript.segments[i]
            lines.append(Line(i, names.get(seg.speaker_id, seg.speaker_id), hyps))
        prompt = build_prompt(lines, engines, transcript.language, settings.glossary, context)
        answer = asker.ask(prompt, chunk)
        if answer is None:
            continue
        got = {i: answer.get(i) for i in chunk}
        _append_partial(partial, [{"i": i, "t": got[i], "h": digests[i]} for i in chunk])
        result.answers.update(got)
        result.done += 1

    if result.done < result.chunks:
        ru = (transcript.language or "").lower().startswith("ru")
        if asker.first_error is not None:
            name = asker.made.label if asker.made else _PROVIDER_LABELS.get(settings.refine.provider, "AI")
            ru_text, en_text = REASONS.get(asker.first_error, GENERIC_REASON)
            result.reason = (ru_text if ru else en_text).format(name=name)
        elif asker.stop == "cap":
            result.reason = TIME_LIMIT["ru" if ru else "en"]
    return result


def _refine(
    session_dir: Path,
    transcript: Transcript,
    settings: Settings,
    provider: Provider | None,
    clock: Callable[[], float],
) -> tuple[list[Segment], RefineInfo, set[str]]:
    texts = [_texts(seg, transcript) for seg in transcript.segments]
    context = call_context(transcript, settings)
    asker = _Asker(provider, settings, clock)
    result = _ask_all(session_dir, transcript, settings, asker, texts, context)
    vocab = vocabulary(settings.glossary, context)

    segments: list[Segment] = []
    edits = guarded = 0
    terms: set[str] = set()
    for i, seg in enumerate(transcript.segments):
        main, second = texts[i]
        final, changed = _unrefined(main, second), False
        if i in result.answers:
            verdict = judge([main] if second is None else [main, second], result.answers[i], vocab)
            if verdict.accepted:
                final = verdict.text
                changed = final != main
                terms |= suggestions.terms_of(verdict.text, verdict.novel)
            else:
                guarded += 1
        edits += changed
        segments.append(_with_text(seg, transcript, final, changed))

    status: Literal["refined", "partial", "fallback"] = (
        "refined" if result.done == result.chunks else "partial" if result.done else "fallback"
    )
    made = asker.made
    previous = transcript.refine
    label = made.label if made else (previous.provider if previous else "")
    try:
        model = model_of(made) if made else (previous.model if previous else "")
    except Exception:  # the pass is done: an unknown model name must not cost it the outputs
        log.exception("cannot name the refine model")
        model = ""
    info = RefineInfo(
        status=status,
        provider=label,
        model=model,
        edits=edits,
        guarded=guarded,
        chunks=result.chunks,
        chunks_done=result.done,
        reason=result.reason,
    )
    return segments, info, terms


def _with_text(seg: Segment, transcript: Transcript, text: str, refined: bool) -> Segment:
    """The segment with its final text. A segment that had no ``hypotheses`` keeps its recognised
    text there now, so the refinement can be undone."""
    hypotheses = seg.hypotheses if seg.hypotheses is not None else {_main_key(transcript): seg.text}
    return seg.model_copy(update={"text": text, "refined": refined, "hypotheses": hypotheses})


def _unrefine(transcript: Transcript, mode: Mode, reason: str | None) -> tuple[list[Segment], RefineInfo]:
    segments = []
    for seg in transcript.segments:
        main, second = _texts(seg, transcript)
        segments.append(_with_text(seg, transcript, _unrefined(main, second), False))
    previous = transcript.refine
    if mode == "revert" and previous is not None:
        info = previous.model_copy(update={"status": "reverted", "reason": reason})
    else:
        info = RefineInfo(
            status="reverted" if mode == "revert" else "fallback", provider="", model="", reason=reason
        )
    return segments, info


def refine_session(
    session_dir: Path,
    settings: Settings,
    mode: Mode,
    *,
    provider: Provider | None = None,
    clock: Callable[[], float] = time.monotonic,
    reason: str | None = None,
) -> tuple[Transcript, list[Path], list[hooks.HookResult]]:
    """Finish the session from its ``transcript.json``: ``(transcript, written files, hook results)``.

    ``provider`` defaults to the one ``settings.refine`` names, made only when a chunk has to be
    asked. ``reason`` is the fallback's reason in ``plain`` mode. Raises only when the transcript
    cannot be read or the outputs cannot be written (``outputs.failed`` is left for the retry, and
    ``refine.pending`` stays); hook failures come back as results, as in the pipeline.
    """
    session_dir = Path(session_dir)
    transcript = Transcript.model_validate_json(
        (session_dir / TRANSCRIPT_FILENAME).read_text(encoding="utf-8")
    )
    terms: set[str] = set()
    if mode == "refine":
        segments, info, terms = _refine(session_dir, transcript, settings, provider, clock)
    elif mode in ("plain", "revert"):
        segments, info = _unrefine(transcript, mode, reason)
    else:
        raise ValueError(f"unknown refine mode {mode!r}")
    transcript = transcript.model_copy(update={"segments": segments, "refine": info})
    log.info(
        "refine %s: %s, %d edits, %d guarded, %d/%d chunks%s",
        session_dir.name, info.status, info.edits, info.guarded, info.chunks_done, info.chunks,
        f" ({info.reason})" if info.reason else "",
    )  # fmt: skip
    write_transcript(session_dir, transcript)
    if terms:
        try:
            suggestions.record(transcript.session_id, terms)
        except Exception:  # a hint for the settings page, never worth the session
            log.exception("cannot record glossary suggestions")

    # A failure leaves ``outputs.failed`` (the pipeline's retry rewrites the outputs from the refined
    # transcript.json) and ``refine.pending``.
    written = write_outputs(session_dir, transcript, settings)
    (session_dir / PENDING_FILE).unlink(missing_ok=True)

    results = hooks.run_all(transcript, written, settings, pid_file=session_dir / hooks.COMMAND_PID_FILE)
    record_hook_results(session_dir, results)
    return transcript, written, results


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise SystemExit(f"usage: python -m pleed.refine.run <session_dir> [--mode ...]: {message}")


def main(argv: list[str] | None = None) -> int:
    args_in = sys.argv[1:] if argv is None else argv
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    parser = _Parser(prog="python -m pleed.refine.run", add_help=False)
    parser.add_argument("session_dir")
    parser.add_argument("--mode", choices=["refine", "plain", "revert"], default="refine")
    parser.add_argument("--reason", default=None)
    result: dict[str, Any]
    try:
        args = parser.parse_args(args_in)
        session_dir = Path(args.session_dir).absolute()
        with _stdout_to_stderr():
            transcript, written, hook_results = refine_session(
                session_dir, config.load(), args.mode, reason=args.reason
            )
        info = transcript.refine
        result = {
            "outputs": [str(p) for p in written],
            "error": None,
            "hook_errors": hooks.errors_of(hook_results),
            "refine": {
                "status": info.status if info else None,
                "edits": info.edits if info else 0,
                "reason": info.reason if info else None,
            },
        }
        status = 0
    except (Exception, SystemExit) as exc:
        log.exception("refine failed")
        result, status = {"outputs": [], "error": str(exc) or type(exc).__name__}, 1
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return status


if __name__ == "__main__":
    sys.exit(main())
