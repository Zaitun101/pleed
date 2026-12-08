"""Transcript outputs: every configured output is rendered, named safely and written atomically.

``write_all`` writes all of them; a failure of one never stops the others, the failures are
reported together in one ``OutputError`` afterwards. Re-processing a session overwrites the files
it wrote before instead of creating `` (2)`` copies: a manifest remembers each file's path, size and
SHA-256, and a file is overwritten only while it still has exactly that content (or is gone), so
a file of another session or one the user edited is never touched.
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Any

from pleed.config import OutputSettings, Settings
from pleed.model import Transcript
from pleed.outputs.base import (
    OutputError,
    Writer,
    atomic_replace,
    encode,
    publish_new,
)
from pleed.outputs.json_out import JsonWriter
from pleed.outputs.markdown import MarkdownWriter
from pleed.outputs.naming import render_filename
from pleed.outputs.srt import SrtWriter
from pleed.outputs.txt import TxtWriter
from pleed.outputs.vtt import VttWriter

__all__ = ["OutputError", "write_all"]

log = logging.getLogger("pleed.outputs")

WRITERS: dict[str, type[Writer]] = {
    "markdown": MarkdownWriter,
    "json": JsonWriter,
    "srt": SrtWriter,
    "vtt": VttWriter,
    "txt": TxtWriter,
}


def _load_manifest(path: Path | None) -> dict[str, dict[str, Any]]:
    if path is None:
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        entries = {k: v for k, v in data.items() if isinstance(v, dict) and isinstance(v.get("path"), str)}
    except (OSError, ValueError, AttributeError):
        return {}  # missing or damaged: the files are then treated as someone else's
    return entries


def _save_manifest(path: Path, entries: dict[str, dict[str, Any]]) -> None:
    try:
        atomic_replace(path, encode(json.dumps(entries, indent=2, ensure_ascii=False) + "\n"))
    except OSError as exc:
        log.warning("cannot write %s: %s", path, exc)


def _expand(output: OutputSettings) -> Path:
    if not output.dir.strip():
        raise OSError("no output directory is set")
    return Path(output.dir).expanduser().absolute()


def _digest(path: Path) -> tuple[str, int]:
    data = path.read_bytes()
    return hashlib.sha256(data).hexdigest(), len(data)


def _previous(
    entry: dict[str, Any] | None, directory: Path, ext: str, taken: set[Path]
) -> tuple[Path | None, bool]:
    """What this output wrote last time: ``(path, still_ours)``.

    ``still_ours`` is true when the file exists with the recorded content (overwrite it). A missing
    file gives ``(path, False)``: its name is preferred again. Anything else (another content, a
    path outside the directory, a name that is not ``*.<ext>`` or is hidden) gives ``(None, False)``.
    """
    if not entry:
        return None, False
    path = Path(entry["path"])
    if path.parent != directory or path.name.startswith(".") or not path.name.endswith(f".{ext}"):
        return None, False
    if path in taken:
        return None, False
    if not path.exists():
        return path, False
    try:
        if path.is_file() and _digest(path) == (entry.get("sha256"), entry.get("size")):
            return path, True
    except OSError:
        pass
    return None, False


def _write_one(
    transcript: Transcript,
    output: OutputSettings,
    aliases: dict[str, str],
    entry: dict[str, Any] | None,
    taken: set[Path],
) -> tuple[Path, dict[str, Any]]:
    writer = WRITERS.get(output.type.lower())
    if writer is None:
        raise OutputError(f"unknown output type {output.type!r} (use: {', '.join(WRITERS)})")
    data = encode(writer().render(transcript, output, aliases))
    directory = _expand(output)
    directory.mkdir(parents=True, exist_ok=True)
    previous, ours = _previous(entry, directory, writer.ext, taken)
    if previous is not None and ours:
        atomic_replace(previous, data)  # written by an earlier run of this session
        target = previous
    else:
        if previous is not None:
            name = previous.name
        else:
            try:
                name = render_filename(output.filename, transcript, writer.ext)
            except ValueError as exc:
                raise OutputError(f"filename {output.filename!r}: {exc}") from exc
        target = publish_new(directory, name, data, taken)
    return target, {"path": str(target), "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}


def _where(output: OutputSettings) -> str:
    try:
        return str(_expand(output)) if output.dir.strip() else "(not set)"
    except Exception:
        return output.dir


def write_all(
    transcript: Transcript,
    settings: Settings,
    manifest_path: Path | None = None,
) -> list[Path]:
    """Write every configured output; returns the absolute paths in settings order.

    ``manifest_path`` (``<session_dir>/outputs.json``) remembers which file each output wrote, so a
    second run over the same session overwrites those files. A name that collides with any other
    file gets `` (2)``, `` (3)`` ... Segments with empty ``text`` are left out of every output.
    """
    # A segment without text (only the second engine heard words, the refine pass did not fill it
    # in) has nothing to show: no empty speaker blocks, no empty cues.
    transcript = transcript.model_copy(update={"segments": [seg for seg in transcript.segments if seg.text]})
    previous = _load_manifest(manifest_path)
    entries: dict[str, dict[str, Any]] = {}
    written: list[Path] = []
    failures: list[tuple[str, str, str]] = []
    taken: set[Path] = set()
    keys = [f"{i}:{o.type.lower()}" for i, o in enumerate(settings.outputs)]
    for key, output in zip(keys, settings.outputs, strict=True):
        try:
            target, entry = _write_one(transcript, output, settings.aliases, previous.get(key), taken)
        except OutputError as exc:
            failures.append((output.type, output.template or _where(output), str(exc)))
        except OSError as exc:
            failures.append((output.type, _where(output), exc.strerror or str(exc)))
        except Exception as exc:  # a bad value in one output must not skip the others or the manifest
            log.exception("output %s failed", key)
            failures.append((output.type, _where(output), f"{type(exc).__name__}: {exc}"))
        else:
            taken.add(target)
            written.append(target)
            entries[key] = entry
    if manifest_path is not None and (entries or previous):
        kept = {k: v for k, v in previous.items() if k in keys and k not in entries}  # failed this time
        _save_manifest(manifest_path, {**kept, **entries})
    if failures:
        raise OutputError(failures=failures, written=written)
    return written
