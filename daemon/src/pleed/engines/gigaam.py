"""GigaAM (Sber's open Russian speech recognition) on this machine, through the ``gigaam`` package.

Russian only, and only when the call's spoken language is set to Russian: with ``auto`` (the
language reaches the engine as None) or anything else it refuses with a ``PermanentEngineError``.
The pipeline keeps one engine chain per call, so that drops GigaAM for that call alone, the next
engine takes over, and other calls (a Russian one) use GigaAM again.

The package is not an extra of pleed (its PyPI release is stale, see
``install_method.ENGINE_REQUIREMENTS``). It takes a WAV file and reads it through the ``ffmpeg``
command; a file longer than 30 s is refused, so an utterance over 25 s is cut at its pauses (the
pipeline's own Silero VAD) into windows of at most 25 s and the pieces are joined.
"""

from __future__ import annotations

import math
import re
import shutil
import tempfile
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import numpy as np

from pleed import install_method
from pleed._proc import no_window
from pleed.engines import _whisper
from pleed.engines._cloud import wav_bytes
from pleed.engines.base import EngineInfo, PermanentEngineError, Progress

__all__ = [
    "CACHE_DIR",
    "MAX_WINDOW_S",
    "GigaAMEngine",
    "is_russian",
    "module_available",
    "pack_regions",
    "russian_reaction",
]

DEFAULT_MODEL = "v4_rnnt"  # ~490 MB; two heads: punctuated text ("e2e") and raw words
CACHE_DIR = Path.home() / ".cache" / "gigaam"  # where gigaam.load_model keeps checkpoints
MAX_WINDOW_S = 25.0  # the package refuses more than 30 s per call
SAMPLE_RATE = 16_000
LANGUAGE = "ru"
NO_FFMPEG = (
    "ffmpeg is not on PATH (GigaAM reads audio through it): "
    "brew install ffmpeg, apt install ffmpeg or winget install ffmpeg"
)

module_available = _whisper.module_available
_FFMPEG_LOCK = threading.Lock()


@contextmanager
def _quiet_ffmpeg() -> Iterator[None]:
    """Keep GigaAM's decoder and hide only its FFmpeg child on Windows.

    The pinned package imports `subprocess.run` directly into its preprocessing module.
    Scope the override to that binding and to this inference, leaving the rest of the
    process and the public GigaAM transcription API alone.
    """
    flags = no_window()
    if not flags:
        yield
        return

    import gigaam

    with _FFMPEG_LOCK:
        preprocess = getattr(gigaam, "preprocess", None)
        original = getattr(preprocess, "run", None)
        if not callable(original):
            # A different GigaAM release may read audio without this runner.
            yield
            return
        def _run(*args: Any, **kwargs: Any) -> Any:
            return original(*args, **{**flags, **kwargs})

        preprocess.run = _run
        try:
            yield
        finally:
            preprocess.run = original


# GigaAM v4 knows English, and a Russian «угу» sounds like «mm-hmm» to it. An utterance made only of
# these is a Russian reaction, written in Russian; inside a sentence they are left alone.
ENGLISH_REACTIONS = {
    "mm-hmm": "Угу",
    "mhm": "Угу",
    "uh-huh": "Угу",
    "hmm": "Хм",
    "okay": "Окей",
    "ok": "Окей",
    "yeah": "Ага",
    "yes": "Да",
    "no": "Нет",
}
_WORD = re.compile(r"[A-Za-z]+(?:-[A-Za-z]+)*")


def russian_reaction(text: str) -> str:
    """«Mm-hmm.» -> «Угу.», «Okay. Okay.» -> «Окей. Окей.»: only when every word is such a reaction."""
    words = _WORD.findall(text)
    if not words or re.sub(r"[A-Za-z]+(?:-[A-Za-z]+)*|[\s.,!?…]", "", text):
        return text
    if not all(w.lower() in ENGLISH_REACTIONS for w in words):
        return text
    return " ".join(ENGLISH_REACTIONS[w.lower()] + "." for w in words)


class _NotAsked:
    """Default of ``available``'s ``language``: the caller did not say which language it has."""


NOT_ASKED = _NotAsked()


def is_russian(language: str | None) -> bool:
    """``ru``, ``ru-RU``, ``ru_RU`` in any case; None (``auto``) and every other language is not."""
    return language is not None and re.split(r"[-_]", language.strip().lower())[0] == LANGUAGE


def _refusal(language: str | None) -> str:
    spoken = "auto" if language is None else repr(language)
    return (
        f"GigaAM transcribes Russian only and the spoken language is {spoken}: "
        "set the spoken language to Russian to use GigaAM"
    )


def _speech_regions(audio: np.ndarray) -> list[tuple[int, int]]:
    from pleed.pipeline import vad  # imports onnxruntime: only when a long utterance needs it

    return vad.speech_regions(audio)


def _equal_pieces(start: int, end: int, limit: int) -> list[tuple[int, int]]:
    """``[start, end)`` in the fewest equal pieces of at most ``limit`` samples."""
    count = max(1, math.ceil((end - start) / limit))
    bounds = [start + round((end - start) * i / count) for i in range(count + 1)]
    return list(zip(bounds, bounds[1:], strict=False))


def pack_regions(regions: list[tuple[int, int]], total: int, limit: int) -> list[tuple[int, int]]:
    """Windows (sample ranges) of at most ``limit`` samples that hold every speech region.

    A window grows over the next region while it still fits; a region longer than ``limit`` is cut
    in equal pieces; no regions at all means the whole signal in equal pieces. Silence between
    windows is dropped."""
    pieces: list[tuple[int, int]] = []
    for start, end in regions or [(0, total)]:
        pieces += _equal_pieces(start, end, limit) if end - start > limit else [(start, end)]
    windows: list[tuple[int, int]] = []
    for start, end in pieces:
        if windows and end - windows[-1][0] <= limit:
            windows[-1] = (windows[-1][0], end)
        else:
            windows.append((start, end))
    return windows


class GigaAMEngine:
    """Options: ``model`` (default ``v4_rnnt``; ``v4_ctc`` and ``v3_e2e_rnnt`` also work),
    ``device`` (``cpu``, ``cuda``, ``mps``; the package picks CUDA when there is one) and
    ``download_root`` (default ``~/.cache/gigaam``).

    The language must be Russian (see the module docstring): ``auto`` is refused, not guessed.
    ``test_language`` is what the «Test» buttons and ``pleed engines test`` pass."""

    info = EngineInfo(
        name="gigaam",
        kind="local",
        languages=[LANGUAGE],
        platforms=["any"],
        notes=["russian_only", "heavy_install", "unverified_weights"],
    )

    test_language = LANGUAGE

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        options = options or {}
        self.model = str(options.get("model") or DEFAULT_MODEL)
        self._device = str(options["device"]) if options.get("device") else None
        self._root = (
            Path(str(options["download_root"])).expanduser() if options.get("download_root") else None
        )
        self._loaded: Any = None
        self._lock = threading.Lock()

    def available(self, language: str | None | _NotAsked = NOT_ASKED) -> tuple[bool, str]:
        """(usable now, reason when not). ``language``: the spoken language of the call about to be
        transcribed (None for ``auto``); left out when the caller does not know it."""
        if not module_available("gigaam"):
            return False, "gigaam is not installed: " + install_method.requirement_hint("gigaam")
        if shutil.which("ffmpeg") is None:
            return False, NO_FFMPEG
        if not isinstance(language, _NotAsked) and (why := self.language_reason(language)):
            return False, why
        return True, ""

    def language_reason(self, language: str | None) -> str | None:
        """Why this engine will not take a call spoken in ``language`` (None is ``auto``)."""
        return None if is_russian(language) else _refusal(language)

    def model_cached(self) -> bool:
        return ((self._root or CACHE_DIR) / f"{self.model}.ckpt").is_file()

    def prepare(self, progress: Progress) -> None:
        """Download the checkpoint if it is missing (the package does it, without byte counts) and load it."""
        self._load(progress)

    def _load(self, progress: Progress) -> Any:
        with self._lock:
            if self._loaded is None:
                try:
                    import gigaam
                except ImportError as exc:  # installed without PyTorch, or broken
                    raise PermanentEngineError(f"gigaam: cannot import it: {exc}") from exc

                if not self.model_cached():
                    progress(None, None, f"downloading the GigaAM {self.model} model")
                progress(None, None, f"loading {self.model}")
                kwargs: dict[str, Any] = {}
                if self._device:
                    kwargs["device"] = self._device
                if self._root:
                    kwargs["download_root"] = str(self._root)
                try:
                    self._loaded = gigaam.load_model(self.model, **kwargs)
                except ValueError as exc:  # the package's answer to a model name it does not know
                    raise PermanentEngineError(f"gigaam: unknown model {self.model!r}: {exc}") from exc
                except Exception as exc:  # a failed or interrupted download, a bad file: may pass
                    raise RuntimeError(f"gigaam: could not load the model {self.model!r}: {exc}") from exc
            return self._loaded

    def transcribe(self, audio: np.ndarray, language: str | None) -> str:
        if len(audio) == 0:
            return ""
        if not is_russian(language):
            raise PermanentEngineError(f"gigaam: {_refusal(language)}")
        model = self._load(lambda *_: None)
        limit = int(MAX_WINDOW_S * SAMPLE_RATE)
        if len(audio) <= limit:
            windows = [(0, len(audio))]
        else:
            windows = pack_regions(_speech_regions(audio), len(audio), limit)
        texts = []
        with tempfile.TemporaryDirectory(prefix="pleed-gigaam-") as tmp, _quiet_ffmpeg():
            for i, (start, end) in enumerate(windows):
                path = Path(tmp) / f"{i}.wav"
                path.write_bytes(wav_bytes(audio[start:end]))
                texts.append(self._text(model.transcribe(str(path))))
        return russian_reaction(_whisper.join(texts))

    @staticmethod
    def _text(result: Any) -> str:
        """The punctuated (``e2e``) text of a two-head model's result, or of a single head's."""
        head = (
            (result.get("e2e") or next(iter(result.values()), None)) if isinstance(result, dict) else result
        )
        text = getattr(head, "text", None)
        if not isinstance(text, str):
            raise RuntimeError("gigaam: unexpected result from the model")
        return text.strip()
