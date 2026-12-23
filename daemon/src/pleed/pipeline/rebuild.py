"""Transcribe stored calls again into a separate folder, leaving the store and the old files alone.

For trying newer code on older recordings (``pleed rebuild``). Works in a temporary copy of the session
whose audio files are links, so nothing is written next to the recording: not the decode cache, not
the transcript, not the state. No hook runs and no refine pass (nothing leaves the machine because of it
beyond what the chosen engine does). ``pleed process`` is the way that replaces the call's own files.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

from pleed import outputs
from pleed.config import OutputSettings, Settings
from pleed.model import Transcript
from pleed.pipeline.run import process, write_transcript

__all__ = ["rebuild"]

WORK_DIR = ".rebuild"  # in the output folder: transcript.json and the list of written files, per session


def _link(src: Path, dst: Path) -> None:
    try:
        os.symlink(src, dst)
    except OSError:  # Windows without the right to make links
        shutil.copyfile(src, dst)


def _settings(settings: Settings, out: Path) -> Settings:
    """The same settings with every output pointed at ``out`` (two of a kind become one)."""
    wanted: dict[tuple[str, str, str | None], OutputSettings] = {}
    for output in settings.outputs:
        wanted.setdefault(
            (output.type, output.filename, output.template), output.model_copy(update={"dir": str(out)})
        )
    return settings.model_copy(update={"outputs": list(wanted.values())})


def rebuild(session_dir: Path, settings: Settings, out: Path) -> tuple[Transcript, list[Path]]:
    """Transcribe the session with the current code and settings and write its outputs into ``out``.

    Running it again overwrites what it wrote there before.
    """
    session_dir, out = Path(session_dir).absolute(), Path(out).expanduser().absolute()
    with tempfile.TemporaryDirectory(prefix="pleed-rebuild-", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp) / session_dir.name
        (work / "streams").mkdir(parents=True)
        for path in session_dir.iterdir():
            if path.is_file() and path.suffix in (".json", ".jsonl"):
                shutil.copyfile(path, work / path.name)
        for path in (session_dir / "streams").iterdir():
            if path.name.endswith((".webm", ".chunks.jsonl")):
                _link(path, work / "streams" / path.name)
        transcript = process(work, settings)
    kept = out / WORK_DIR / session_dir.name
    kept.mkdir(parents=True, exist_ok=True)
    write_transcript(kept, transcript)
    return transcript, outputs.write_all(transcript, _settings(settings, out), kept / "outputs.json")
