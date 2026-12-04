"""Shared pieces of the output writers: the error type, the writer interface, safe file writes."""

from __future__ import annotations

import errno
import os
import re
import secrets
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any, Protocol

from pleed import _fs
from pleed.config import OutputSettings
from pleed.model import Speaker, Transcript
from pleed.outputs.naming import candidates
from pleed.pipeline.timeline import UNATTRIBUTED_ID

__all__ = [
    "OutputError",
    "Writer",
    "atomic_replace",
    "display_names",
    "encode",
    "is_pseudo",
    "publish_new",
    "scrub",
    "scrub_data",
]

_SURROGATES = re.compile("[\ud800-\udfff]")
# link() answers these where hard links do not exist (FAT, some network and FUSE file systems)
_NO_HARD_LINKS = {errno.EPERM, errno.ENOSYS, errno.EXDEV, errno.ENOTSUP, errno.EOPNOTSUPP}


class OutputError(Exception):
    """Writing one or more outputs failed.

    ``failures`` holds one ``(type, path, reason)`` per failed output, ``written`` the files that
    did get written (a retry overwrites them, it does not duplicate them).
    """

    def __init__(
        self,
        message: str | None = None,
        *,
        failures: list[tuple[str, str, str]] | None = None,
        written: list[Path] | None = None,
    ) -> None:
        self.failures = failures or []
        self.written = written or []
        if message is None:
            message = "; ".join(f"{kind} output {path}: {reason}" for kind, path, reason in self.failures)
        super().__init__(message)


class Writer(Protocol):
    """One output type. ``render`` returns the file's text; the caller names and writes the file."""

    ext: str

    def render(self, transcript: Transcript, settings: OutputSettings, aliases: Mapping[str, str]) -> str: ...


def is_pseudo(speaker: Speaker) -> bool:
    """A speaker that is not a person: an overlap group (it lists ``members``) or the
    ``unattributed`` speech nobody was named for. Participant lists leave these out."""
    return bool(speaker.members) or speaker.id == UNATTRIBUTED_ID


def display_names(transcript: Transcript, aliases: Mapping[str, str]) -> dict[str, str]:
    """Speaker id -> display name, with the user's aliases applied (case-insensitive match).

    An overlap speaker is named after its members' display names (aliases included), joined by
    `` + ``."""
    folded = {" ".join(k.split()).casefold(): " ".join(v.split()) for k, v in aliases.items() if v.strip()}

    def shown(name: str) -> str:
        name = " ".join(name.split())
        return folded.get(name.casefold(), name)

    names = {s.id: shown(s.name or s.id) for s in transcript.speakers if not s.members}
    for speaker in transcript.speakers:
        if speaker.members:
            names[speaker.id] = " + ".join(names.get(m) or shown(m) for m in speaker.members)
    return names


def scrub(text: str) -> str:
    """Lone surrogates cannot be encoded as UTF-8: replace them with U+FFFD."""
    return _SURROGATES.sub("�", text)


def scrub_data(value: Any) -> Any:
    """``scrub`` for every string (and dict key) inside a JSON-like structure."""
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, list):
        return [scrub_data(v) for v in value]
    if isinstance(value, dict):
        return {scrub(k) if isinstance(k, str) else k: scrub_data(v) for k, v in value.items()}
    return value


def encode(text: str) -> bytes:
    """The bytes of a file: UTF-8 with LF line endings."""
    return scrub(text).replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")


def _temp_file(directory: Path, data: bytes) -> Path:
    """A temp file next to the target, written and synced. Short fixed-shape name: a maximal
    target name plus a prefix and suffix would exceed the 255-byte limit."""
    tmp = directory / f".ct-{secrets.token_hex(8)}.tmp"
    try:
        with open(tmp, "xb") as f:  # default mode: the user's umask applies
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return tmp


def atomic_replace(target: Path, data: bytes) -> None:
    """Write ``target`` (overwriting it) by temp file + rename."""
    tmp = _temp_file(target.parent, data)
    try:
        _fs.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def publish_new(directory: Path, name: str, data: bytes, taken: Collection[Path] = ()) -> Path:
    """Create a file that did not exist: ``name``, else `` (2)``, `` (3)`` ... Never overwrites.

    The data goes to a temp file first, which is then hard-linked to the target name: ``link``
    fails if the name exists (also when it appeared a moment ago), so a file made by a sync
    client or the user in between is never clobbered. Where hard links are unsupported it falls
    back to a rename after an existence check.
    """
    tmp = _temp_file(directory, data)
    try:
        for candidate_name in candidates(name):
            target = directory / candidate_name
            if target in taken or target.exists():
                continue
            try:
                os.link(tmp, target)
            except FileExistsError:
                continue
            except OSError as exc:
                if exc.errno not in _NO_HARD_LINKS:
                    raise
                if target.exists():
                    continue
                _fs.replace(tmp, target)
            return target
        raise AssertionError("unreachable")  # candidates() never ends
    finally:
        tmp.unlink(missing_ok=True)
