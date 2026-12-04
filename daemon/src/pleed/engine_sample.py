"""The settings page's «Test» of an engine: the bundled speech sample through one engine.

The daemon runs it in a child process (``python -m pleed.engine_sample <engine>``, see
``run_in_child``) so a loaded model never stays in the daemon's memory, and a crash or a hung native
library cannot take the daemon down. The child prints one JSON object:

``{"ok": true, "text": "...", "seconds": 1.2, "audio_seconds": 6.0}`` or
``{"ok": false, "error_code": "unavailable" | "model_missing" | "failed", "error": "...", "fix"?: "..."}``.

A missing model is not downloaded here (a download of a gigabyte inside an HTTP request has no
progress to show): the answer says which command downloads it. Whether a cloud engine may be called
at all is decided by the caller (the API asks for a confirmation naming the provider).
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
import wave
from pathlib import Path
from typing import Any

import numpy as np

from pleed import config, engines
from pleed._proc import no_window, python_child_env

__all__ = ["CHILD_TIMEOUT_S", "SAMPLE", "load_sample", "run_in_child", "run_sample"]

SAMPLE = Path(__file__).resolve().parent / "assets" / "sample.wav"  # synthetic speech, 16 kHz mono
SAMPLE_RATE = 16_000
CHILD_TIMEOUT_S = 300.0  # loading a large model from disk is slow on a cold start
ERROR_CHARS = 400


def load_sample() -> np.ndarray:
    """The sample as float32 in -1..1 at 16 kHz."""
    with wave.open(str(SAMPLE), "rb") as w:
        if w.getframerate() != SAMPLE_RATE or w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise ValueError(f"{SAMPLE.name} must be 16 kHz mono 16-bit")
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
    return (pcm.astype(np.float32) / 32768.0).astype(np.float32)


def _short(text: str) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= ERROR_CHARS else text[: ERROR_CHARS - 1] + "…"


def run_sample(name: str, settings: config.Settings) -> dict[str, Any]:
    """Run the sample through engine ``name`` (a registered name, not ``auto``); never raises for an
    engine problem."""
    cls = engines.registry.get(name)
    if cls is None:
        return {"ok": False, "error_code": "unavailable", "error": f"no engine named {name!r}"}
    engine = cls(settings.transcription.options.get(name, {}))
    available, reason = engine.available()
    if not available:
        return {"ok": False, "error_code": "unavailable", "error": reason}
    cached = getattr(engine, "model_cached", None)
    if callable(cached) and cached() is False:
        return {
            "ok": False,
            "error_code": "model_missing",
            "error": f"the {name} model is not downloaded yet",
            "fix": f"pleed engines test {name}",
        }
    audio = load_sample()
    started = time.monotonic()
    try:
        engine.prepare(lambda *_: None)
        # the sample's language is detected, whatever is set (an engine for one language says which)
        text = engine.transcribe(audio, getattr(engine, "test_language", None))
    except Exception as exc:
        return {"ok": False, "error_code": "failed", "error": _short(f"{type(exc).__name__}: {exc}")}
    return {
        "ok": True,
        "text": str(text).strip(),
        "seconds": round(time.monotonic() - started, 2),
        "audio_seconds": round(len(audio) / SAMPLE_RATE, 2),
    }


def _last_json_object(stdout: str) -> dict[str, Any] | None:
    for raw in reversed(stdout.splitlines()):
        line = raw.strip()
        if line.startswith("{"):
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict):
                return value
    return None


def run_in_child(name: str, timeout_s: float = CHILD_TIMEOUT_S) -> dict[str, Any]:
    """``run_sample`` in a child process (argument list, no shell); a crash or a timeout is an answer
    too (``error_code: failed``)."""
    argv = [sys.executable, "-m", "pleed.engine_sample", name]
    try:
        done = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=python_child_env(),
            timeout=timeout_s,
            check=False,
            **no_window(),
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error_code": "failed", "error": f"no answer within {timeout_s:.0f} s"}
    except OSError as exc:
        return {"ok": False, "error_code": "failed", "error": _short(str(exc))}
    answer = _last_json_object(done.stdout or "")
    if answer is not None:
        return answer
    tail = (done.stderr or "").strip().splitlines()[-1:] or [f"exit status {done.returncode}"]
    return {"ok": False, "error_code": "failed", "error": _short(tail[0])}


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: python -m pleed.engine_sample <engine>", file=sys.stderr)
        return 2
    try:
        settings = config.load()
    except Exception as exc:
        result: dict[str, Any] = {"ok": False, "error_code": "failed", "error": _short(f"settings: {exc}")}
    else:
        result = run_sample(argv[0], settings)
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
