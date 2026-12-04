"""Whisper through CTranslate2 (faster-whisper): CPU everywhere, CUDA on Windows and Linux."""

from __future__ import annotations

import logging
import threading
from collections.abc import Mapping
from typing import Any

import numpy as np

from pleed import install_method
from pleed.engines import _hf, _whisper
from pleed.engines.base import EngineInfo, Progress

__all__ = ["FasterWhisperEngine"]

log = logging.getLogger(__name__)

DEFAULT_MODEL = "large-v3-turbo"
# What faster-whisper itself downloads of a model repo.
_PATTERNS = ["config.json", "preprocessor_config.json", "model.bin", "tokenizer.json", "vocabulary.*"]
_REQUIRED = (("config.json",), ("model.bin",))
# Words in CTranslate2's errors when the GPU cannot be used after all: no CUDA 12 driver, cuBLAS or
# cuDNN missing (the Windows wheels do not bring them), out of GPU memory.
_GPU_FAILURES = ("cuda", "cublas", "cudnn", "gpu")
CPU_COMPUTE_TYPE = "int8"


class FasterWhisperEngine:
    """Options: ``model`` (size name, Hugging Face repo id or local directory), ``device``
    and ``compute_type`` (both ``auto`` by default)."""

    info = EngineInfo(name="faster-whisper", kind="local", languages="*", platforms=["any"])

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        options = options or {}
        self.model = _whisper.expand_model(str(options.get("model") or DEFAULT_MODEL))
        self._device = str(options.get("device") or "auto")
        self._compute_type = str(options.get("compute_type") or "auto")
        self._loaded: Any = None
        self._path: str | None = None
        self._lock = threading.Lock()

    def available(self) -> tuple[bool, str]:
        if not _whisper.module_available("faster_whisper"):
            return False, "faster-whisper is not installed: " + install_method.install_hint("faster")
        return True, ""

    def _repo(self) -> str:
        # a repo id or a path (Windows: C:\models\x or a relative .\x)
        if "/" in self.model or "\\" in self.model or self.model.startswith("."):
            return self.model
        try:
            from faster_whisper.utils import _MODELS  # size name -> repo id; not public API

            known = _MODELS.get(self.model)
        except ImportError:
            known = None
        return known or f"Systran/faster-whisper-{self.model}"

    def model_cached(self) -> bool:
        return _hf.model_cached(self._repo(), allow_patterns=_PATTERNS, required=_REQUIRED)

    def prepare(self, progress: Progress) -> None:
        """Download the model if it is missing and load it."""
        self._load(progress)

    def _load(self, progress: Progress) -> Any:
        with self._lock:
            if self._loaded is None:
                from faster_whisper import WhisperModel

                path = _hf.fetch(self._repo(), _PATTERNS, progress, _REQUIRED)
                progress(None, None, f"loading {self.model}")
                self._path = path
                try:
                    self._loaded = WhisperModel(path, device=self._device, compute_type=self._compute_type)
                except (RuntimeError, ValueError, OSError) as exc:
                    if not self._gpu_failure(exc):
                        raise
                    self._loaded = self._cpu_model(exc)
            return self._loaded

    def _gpu_failure(self, exc: BaseException) -> bool:
        return self._device != "cpu" and any(word in str(exc).lower() for word in _GPU_FAILURES)

    def _cpu_model(self, exc: BaseException) -> Any:
        """The same model on the CPU, for good: the GPU failed (see ``_GPU_FAILURES``)."""
        from faster_whisper import WhisperModel

        log.warning("faster-whisper cannot use the GPU (%s); transcribing on the CPU", exc)
        self._device, self._compute_type = "cpu", CPU_COMPUTE_TYPE
        return WhisperModel(self._path, device="cpu", compute_type=CPU_COMPUTE_TYPE)

    def transcribe(self, audio: np.ndarray, language: str | None) -> str:
        # Not safe for concurrent calls (one shared model): the pipeline is sequential, one job
        # per process.
        if len(audio) == 0:
            return ""
        model = self._load(lambda *_: None)
        try:
            return self._transcribe(model, audio, language)
        except (RuntimeError, OSError) as exc:  # cuBLAS/cuDNN are loaded at the first use, not on load
            if not self._gpu_failure(exc):
                raise
            with self._lock:
                self._loaded = self._cpu_model(exc)
            return self._transcribe(self._loaded, audio, language)

    @staticmethod
    def _transcribe(model: Any, audio: np.ndarray, language: str | None) -> str:
        segments, _info = model.transcribe(
            np.ascontiguousarray(audio, dtype=np.float32),
            language=language,
            beam_size=5,
            temperature=list(_whisper.TEMPERATURES),
            condition_on_previous_text=False,
            no_speech_threshold=_whisper.NO_SPEECH_THRESHOLD,
            vad_filter=False,  # the pipeline already cut the speech
        )
        return _whisper.join(
            seg.text
            for seg in segments  # a generator: decoding happens here
            if _whisper.keep_segment(seg.text, no_speech_prob=seg.no_speech_prob, avg_logprob=seg.avg_logprob)
        )
