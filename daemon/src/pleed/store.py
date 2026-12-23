"""Crash-safe on-disk session store.

Layout under the store root (one directory per *canonical* session)::

    <root>/aliases.json                      new sid -> canonical sid (rejoins)
    <root>/<sid>/session.json                metadata, replaced atomically (temp file + rename)
    <root>/<sid>/events.jsonl                one protocol event per line, verbatim
    <root>/<sid>/batches.log                 recent batch ids (retry dedupe)
    <root>/<sid>/streams/<stream>.webm       chunks concatenated in seq order
    <root>/<sid>/streams/<stream>.chunks.jsonl   {seq, t, offset, len} per appended chunk
    <root>/<sid>/streams/.pending/<stream>/<seq> chunks that arrived ahead of a gap

Rejoin: the extension makes a new session id on every page load. A ``session_start`` continues a
session of the same platform and meeting code when that one

- ended at most ``REJOIN_WINDOW_S`` ago, or
- is still ``recording`` but has been silent for ``STALLED_AFTER_S``: a reload or crash that never
  sent ``session_end``, or
- is named in the start's ``continues``: the extension was reloaded under the page, and the page went
  on by itself seconds later,

and the new one starts, on the client's clock, at most ``REJOIN_WINDOW_S`` after the older session's
newest timestamp (``QUIET_NO_END_S`` when it never ended: somebody who sees the «recording stopped»
alert reloads the page minutes later). The new id becomes an alias of the old one. Everything sent
under the alias lands in the canonical session; streams of the k-th join (k >= 1) are stored
as ``<stream>~<k>`` (an internal suffix: clients may not send ``~``) so chunk numbers of
different joins never collide, and its events carry ``"join": k``.

Time: the store never reads the wall clock. Every write and ``finished_candidates`` take the
server's ``now_ms`` from the caller, and all quiet decisions use only those server times. Client
timestamps (event ``t``, ``started_at``, chunk ``t``) are compared only with each other (the
rejoin's client-clock continuity), never with server time.

Late writes: data for a ``queued`` session makes it ``ended`` again; data for a ``processing``
or ``done`` session is stored and marks it ``stale`` (the queue runs it once more). A chunk for a
``done`` session whose audio retention already removed is not stored (it would be a stream
without its start); the session is marked ``stale`` all the same.

An excluded session (the pipeline found the call on the exclude list) is final: from the pipeline's
``excluded`` marker file on, late events and chunks for it are dropped and it never becomes ``stale``.
When the queue stores the result (``set_state(..., excluded=True)``) the session is reduced to a bare
``session.json`` (id, platform, state, times, ``excluded``; title and meeting code blanked) and every
other file is deleted: nobody who excludes a meeting wants a trace of it.

Lock order: ``_resolve_lock`` (aliases, meeting index) before a per-session lock; never the
other way round.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import shutil
import struct
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from pleed import _fs, paths
from pleed.protocol import (
    SESSION_ID_RE,
    STREAM_RE,
    Raw,
    SessionEnd,
    SessionStart,
    Title,
    parse_event,
)

__all__ = [
    "EXCLUDED_MARKER",
    "LOST_AUDIO_KIND",
    "REFINE_PARTIAL",
    "REFINE_PENDING",
    "REFINE_PROVIDER_PID",
    "REUSE_MARKERS",
    "QUIET_AFTER_END_S",
    "QUIET_NO_END_S",
    "REJOIN_WINDOW_S",
    "STALLED_AFTER_S",
    "CorruptSession",
    "HookError",
    "SessionInfo",
    "SessionStore",
    "UnknownSession",
    "purge_session_files",
]

log = logging.getLogger("pleed.store")

QUIET_AFTER_END_S = 120
QUIET_NO_END_S = 900
REJOIN_WINDOW_S = 120
# A rejoin's session_start may be this much earlier (client clock) than the newest timestamp of the
# session it continues: chunk times are taken at ``dataavailable``, a little after the moment.
REJOIN_CLOCK_TOLERANCE_MS = 5000
# A live tab writes every 2 s: a recording session silent this long is a reload or a crash.
STALLED_AFTER_S = 10
BATCH_IDS_KEPT = 1000
# Marker files the pipeline leaves so a retry reuses the stored transcript instead of transcribing
# again (``outputs.failed``: the outputs were not written; ``hooks.failed``: a hook failed). Reuse is
# right only while no new material arrived, so late data for a queued session removes them.
REUSE_MARKERS = ("outputs.failed", "hooks.failed")
# Marker file the pipeline writes when it decides a call is on the exclude list, before it deletes
# anything: from then on the store drops the session's late events and chunks, even while the queue
# has not stored the ``excluded`` meta yet. (The pipeline is another process: it never edits
# ``session.json``, which belongs to the store's locks.)
EXCLUDED_MARKER = "excluded"
# The session waits for its refine pass (``pleed.refine.run`` removes it once the outputs are written).
# ``refine`` or ``revert``: the mode the owner asked for, so a restart resumes what was asked; anything
# else (empty, as the pipeline writes it) is the automatic pass.
REFINE_PENDING = "refine.pending"
# The refine pass's answered chunks, for resuming; they belong to one transcript, so a full
# re-transcription drops them.
REFINE_PARTIAL = "refine.partial.jsonl"
# The pid of the AI program a refine pass is waiting on (``claude``, ``codex``, a command): it leads a
# process group of its own, so whoever kills the refine process kills that group too.
REFINE_PROVIDER_PID = "refine-provider.pid"
# ``raw`` event kind the extension sends when it had to drop audio of the session.
LOST_AUDIO_KIND = "lost_audio"

State = Literal["recording", "ended", "queued", "processing", "done", "failed"]
_STATES = frozenset({"recording", "ended", "queued", "processing", "done", "failed"})
_SETTABLE_META = frozenset(
    {
        "error", "outputs", "lost_audio", "incomplete", "title", "done_at", "stale", "hook_errors",
        "excluded", "phase", "refine",
    }
)  # fmt: skip
_PHASES = (None, "stt", "refine")
_BATCH_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}")
_T_HEADER = struct.Struct(">q")  # epoch ms prefixed to a pending chunk file
_INT_KEYS = ("created_at", "joins", "last_write_ms", "last_t")
_META_KEYS = frozenset(
    {
        "id", "platform", "meeting_code", "title", "state", "incomplete", "lost_audio", "error",
        "created_at", "ended_at", "outputs", "joins", "last_write_ms", "last_t",
    }
)  # fmt: skip


class UnknownSession(KeyError):
    """No stored session under this id (events must start with a ``session_start``)."""


class CorruptSession(Exception):
    """``session.json`` of this session is unreadable. The files are left untouched."""

    def __init__(self, sid: str) -> None:
        super().__init__(f"session {sid}: session.json is unreadable")
        self.sid = sid


class HookError(BaseModel):
    """One failed post-transcript hook of the last run (the session itself stays ``done``)."""

    hook: str
    error: str
    at: int  # server epoch ms


class SessionInfo(BaseModel):
    id: str
    platform: str
    meeting_code: str
    title: str
    state: State
    incomplete: bool = False
    lost_audio: bool = False
    error: str | None = None
    created_at: int  # client clock
    ended_at: int | None = None  # client clock
    outputs: list[str] = []
    done_at: int | None = None  # server epoch ms when processing finished; None until then
    # Data arrived while the session was processing or done: the result does not cover all of it.
    stale: bool = False
    hook_errors: list[HookError] = []  # the last run's failed hooks; cleared by a clean re-run
    # The pipeline found the call on the exclude list: audio deleted, nothing written. Never reopened.
    excluded: bool = False
    # What a ``processing`` session is doing: transcribing, or waiting for / in its refine pass (the
    # queue's refine lane; a restart resumes it there). None in every other state.
    phase: Literal["stt", "refine"] | None = None
    # The last refine pass: {status, edits, reason, chunks, chunks_done}; None when refine never ran.
    refine: dict[str, Any] | None = None


def _check_sid(sid: str) -> None:
    if not isinstance(sid, str) or not SESSION_ID_RE.fullmatch(sid):
        raise ValueError(f"invalid session id: {sid!r}")


def _check_stream(stream: str) -> None:
    if not isinstance(stream, str) or not STREAM_RE.fullmatch(stream):
        raise ValueError(f"invalid stream name: {stream!r}")


def _check_now(now_ms: int) -> None:
    if type(now_ms) is not int or now_ms < 0:
        raise ValueError(f"invalid now_ms: {now_ms!r}")


def _ms(value: float) -> int:
    return int(value)


def _atomic_write(path: Path, data: bytes) -> None:
    """Write via ``<name>.tmp`` + rename. A torn temp file is never read and is overwritten
    by the next write."""
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    _fs.replace(tmp, path)


class _Stream:
    """Next expected seq of one stream, recovered from disk after a crash."""

    __slots__ = ("next_seq",)

    def __init__(self, next_seq: int) -> None:
        self.next_seq = next_seq


class _BatchLog:
    """The last ``BATCH_IDS_KEPT`` batch ids of one session, append-only on disk."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.ids: deque[str] = deque()
        self.seen_set: set[str] = set()
        self._appended = 0
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            raw = b""
        lines = raw.split(b"\n")[:-1]  # the last piece is empty or a torn line
        for line in lines[-BATCH_IDS_KEPT:]:
            text = line.decode("utf-8", "replace")
            if _BATCH_ID_RE.fullmatch(text):
                self.ids.append(text)
                self.seen_set.add(text)

    def seen(self, batch_id: str) -> bool:
        return batch_id in self.seen_set

    def add(self, batch_id: str) -> None:
        SessionStore._append_bytes(self.path, batch_id.encode("ascii") + b"\n")
        self.ids.append(batch_id)
        self.seen_set.add(batch_id)
        if len(self.ids) > BATCH_IDS_KEPT:
            self.seen_set.discard(self.ids.popleft())
        self._appended += 1
        if self._appended > BATCH_IDS_KEPT:  # compact the file
            _atomic_write(self.path, ("\n".join(self.ids) + "\n").encode("ascii"))
            self._appended = 0


class SessionStore:
    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root) if root is not None else paths.sessions_dir()
        self._resolve_lock = threading.Lock()
        self._locks_guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}
        self._streams: dict[tuple[str, str], _Stream] = {}
        self._batches: dict[str, _BatchLog] = {}
        self._warned: set[str] = set()
        self._aliases: dict[str, dict[str, Any]] = self._load_aliases()
        # (platform, meeting_code) -> canonical sids; rebuilt from disk once
        self._by_meeting: dict[tuple[str, str], list[str]] = {}
        self._bucket_of: dict[str, tuple[str, str]] = {}  # canonical sid -> its bucket key
        for sid in self._session_dirs():
            meta = self._try_meta(sid)
            if meta is not None:
                self._file_meta(sid, meta)

    # ---- public API ------------------------------------------------------------------------

    def append_events(
        self, sid: str, events: list[dict], *, now_ms: int, batch_id: str | None = None
    ) -> None:
        """Validate and append a batch (all or nothing).

        An id without a stored session needs a ``session_start`` in the batch; it creates the
        session, or joins one it continues (see :meth:`resolve_session`). A ``batch_id`` that
        was already applied to the session makes the call a no-op (retries).
        """
        _check_sid(sid)
        _check_now(now_ms)
        if batch_id is not None and not (isinstance(batch_id, str) and _BATCH_ID_RE.fullmatch(batch_id)):
            raise ValueError(f"invalid batch id: {batch_id!r}")
        parsed = [parse_event(e) for e in events]
        if not events:
            return
        start = next((e for e in parsed if isinstance(e, SessionStart)), None)
        if start is not None and start.session != sid:
            raise ValueError(f"session_start is for {start.session!r}, not {sid!r}")

        canonical, join = self._route(sid)
        if start is not None and not self._exists(canonical):
            self.resolve_session(
                sid,
                start.platform,
                start.meeting_code,
                start.started_at,
                now_ms=now_ms,
                continues=start.continues,
            )
            canonical, join = self._route(sid)
        if start is None and not self._exists(canonical):
            raise UnknownSession(sid)

        lines = []
        for raw in events:
            record = dict(raw)
            record.pop("join", None)  # the store's own tag: a client cannot set it
            if join:
                record["join"] = join
            lines.append(json.dumps(record, ensure_ascii=False, separators=(",", ":"), allow_nan=False))
        payload = ("\n".join(lines) + "\n").encode("utf-8")
        client_t = max(_ms(_event_time(e)) for e in parsed)

        created = False
        with self._lock(canonical):
            meta = self._read_meta(canonical)
            if meta is None:
                if start is None:
                    raise UnknownSession(sid)
                meta = self._create(canonical, start, now_ms)
                self._write_meta(canonical, meta)
                created = True
            if self._is_excluded(canonical, meta):
                return  # the call was excluded: late events are dropped
            batches = self._batch_log(canonical)
            if batch_id is not None and batches.seen(batch_id):
                return
            self._append_bytes(self.root / canonical / "events.jsonl", payload)
            if not created and _note_late_write(meta):
                self._drop_reuse_markers(canonical)
            code_before = meta["meeting_code"]
            for event in parsed:
                self._apply_event(meta, event)
            code_after = meta["meeting_code"]
            meta["last_write_ms"] = max(meta["last_write_ms"], now_ms)
            meta["last_t"] = max(meta["last_t"], client_t)
            self._write_meta(canonical, meta)
            if batch_id is not None:
                batches.add(batch_id)
        # Outside the session lock (see the lock order in the module docstring), so the filing
        # re-reads the session's current code instead of trusting this batch's view of it.
        if created or code_after != code_before:
            self._file_session(canonical)

    def _file_session(self, canonical: str) -> None:
        """Files the session under the (platform, meeting code) it has *now*, in one bucket only.

        Idempotent and order-proof: concurrent batches of one session (the creating one and one that
        brings a late code) may call it in either order and the last call still reads the truth."""
        with self._resolve_lock:
            meta = self._try_meta(canonical)
            if meta is not None:
                self._file_meta(canonical, meta)

    def _file_meta(self, canonical: str, meta: dict[str, Any]) -> None:
        key = (meta["platform"], meta["meeting_code"])
        old = self._bucket_of.get(canonical)
        if old == key:
            return
        if old is not None:
            bucket = self._by_meeting.get(old, [])
            if canonical in bucket:
                bucket.remove(canonical)
        self._by_meeting.setdefault(key, []).append(canonical)
        self._bucket_of[canonical] = key

    def put_chunk(self, sid: str, stream: str, seq: int, t: int, data: bytes, *, now_ms: int) -> bool:
        """Store one chunk. ``False`` = duplicate (already stored or already pending).

        A chunk that arrives ahead of a gap is parked in ``streams/.pending`` and appended as
        soon as the gap is filled. ``stream`` is the client's name (no ``~``); the store adds
        the join suffix of the session's alias itself.
        """
        _check_sid(sid)
        _check_stream(stream)
        _check_now(now_ms)
        if type(seq) is not int or seq < 0:
            raise ValueError(f"invalid seq: {seq!r}")
        if type(t) is not int or t < 0:
            raise ValueError(f"invalid t: {t!r}")
        canonical, join = self._route(sid)
        if not self._exists(canonical):
            raise UnknownSession(sid)
        if join:
            stream = f"{stream}~{join}"

        with self._lock(canonical):
            meta = self._read_meta(canonical)
            if meta is None:
                raise UnknownSession(sid)
            if self._is_excluded(canonical, meta):
                return True  # the call was excluded: late audio is dropped (the client must not retry)
            streams_dir = self.root / canonical / "streams"
            if meta["state"] == "done" and not streams_dir.is_dir():
                # Retention removed the audio: a fragment without the stream's start is useless.
                meta["stale"] = True
                meta["last_write_ms"] = max(meta["last_write_ms"], now_ms)
                self._write_meta(canonical, meta)
                return True
            streams_dir.mkdir(exist_ok=True)
            if _note_late_write(meta):
                self._drop_reuse_markers(canonical)
            state = self._stream_state(canonical, stream)
            pending_dir = streams_dir / ".pending" / stream
            pending_file = pending_dir / str(seq)
            if seq < state.next_seq or pending_file.exists():
                return False
            if seq > state.next_seq:
                pending_dir.mkdir(parents=True, exist_ok=True)
                _atomic_write(pending_file, _T_HEADER.pack(t) + data)
            else:
                self._append_chunk(streams_dir, stream, state, seq, t, data)
                self._drain_pending(streams_dir, stream, state, pending_dir)
            meta["last_write_ms"] = max(meta["last_write_ms"], now_ms)
            meta["last_t"] = max(meta["last_t"], t)
            self._write_meta(canonical, meta)
            return True

    def get(self, sid: str) -> SessionInfo:
        _check_sid(sid)
        canonical, _ = self._route(sid)
        meta = self._read_meta(canonical)
        if meta is None:
            raise UnknownSession(sid)
        return _info(meta)

    def session_dir(self, sid: str) -> Path:
        """Directory of the canonical session ``sid`` belongs to (an alias resolves to the
        session it continues). Raises ``UnknownSession`` when nothing is stored for it."""
        _check_sid(sid)
        canonical, _ = self._route(sid)
        if not self._exists(canonical):
            raise UnknownSession(sid)
        return self.root / canonical

    def list(self, limit: int) -> list[SessionInfo]:
        """Newest first (by ``created_at``). Sessions with an unreadable ``session.json`` are
        skipped."""
        if limit <= 0:
            return []
        infos = []
        for sid in self._session_dirs():
            meta = self._try_meta(sid)
            if meta is not None:
                infos.append(_info(meta))
        infos.sort(key=lambda i: (i.created_at, i.id), reverse=True)
        return infos[:limit]

    def finished_candidates(self, now_ms: int) -> list[str]:
        """Sessions ready for processing, oldest first.

        ``ended`` and quiet for more than ``QUIET_AFTER_END_S``; or still ``recording`` but
        quiet for ``QUIET_NO_END_S`` (no ``session_end`` ever came): those are marked
        ``incomplete`` and ``ended`` first. Quiet = server time since the last write. A
        candidate with an unfilled chunk gap is marked ``lost_audio`` (so is a session whose
        events carry the extension's ``raw`` ``lost_audio`` marker).
        """
        _check_now(now_ms)
        found: list[tuple[int, str]] = []
        for sid in self._session_dirs():
            meta = self._try_meta(sid)
            if meta is None or meta["state"] not in ("recording", "ended"):
                continue
            quiet_s = (now_ms - meta["last_write_ms"]) / 1000
            if meta["state"] == "recording" and quiet_s >= QUIET_NO_END_S:
                with self._lock(sid):
                    meta = self._try_meta(sid)
                    if meta is None or meta["state"] != "recording":
                        continue
                    meta.update(state="ended", incomplete=True, ended_at=meta["last_t"])
                    self._write_meta(sid, meta)
            elif not (meta["state"] == "ended" and quiet_s > QUIET_AFTER_END_S):
                continue
            with self._lock(sid):
                meta = self._try_meta(sid)
                if meta is None:
                    continue
                self._settle(sid)
                if not meta["lost_audio"] and self._has_pending(sid):
                    meta["lost_audio"] = True
                    self._write_meta(sid, meta)
            found.append((meta["created_at"], sid))
        return [sid for _, sid in sorted(found)]

    def set_state(self, sid: str, state: str, *, expect: str | None = None, **meta: Any) -> bool:
        """Set the state and optionally ``error``, ``outputs``, ``lost_audio``, ``incomplete``,
        ``title``, ``stale``, ``hook_errors`` (list of ``{hook, error, at}``; ``[]`` clears it),
        ``done_at`` (server epoch ms, or ``None`` to clear it), ``phase`` (``stt`` / ``refine``; any
        state but ``processing`` clears it), ``refine`` (a dict, or ``None``).

        With ``expect`` the change is a compare-and-set under the session lock: when the
        current state is not ``expect`` nothing changes and the result is ``False``.
        """
        _check_sid(sid)
        if state not in _STATES:
            raise ValueError(f"invalid state: {state!r}")
        if expect is not None and expect not in _STATES:
            raise ValueError(f"invalid expected state: {expect!r}")
        unknown = set(meta) - _SETTABLE_META
        if unknown:
            raise ValueError(f"cannot set {sorted(unknown)}")
        if meta.get("done_at") is not None:
            _check_now(meta["done_at"])
        if meta.get("phase") not in _PHASES:
            raise ValueError(f"invalid phase: {meta['phase']!r}")
        if not isinstance(meta.get("refine"), (dict, type(None))):
            raise ValueError(f"invalid refine: {meta['refine']!r}")
        if "hook_errors" in meta:
            meta["hook_errors"] = [HookError.model_validate(e).model_dump() for e in meta["hook_errors"]]
        canonical, _ = self._route(sid)
        if not self._exists(canonical):
            raise UnknownSession(sid)
        with self._lock(canonical):
            current = self._read_meta(canonical)
            if current is None:
                raise UnknownSession(sid)
            if expect is not None and current["state"] != expect:
                return False
            current["state"] = state
            current.update(meta)
            if state != "processing" and "phase" in current:
                current["phase"] = None  # only a running job has a phase
            excluded = meta.get("excluded") is True
            if excluded:
                current.update(
                    title="", meeting_code="", outputs=[], error=None, stale=False, incomplete=False,
                    refine=None,
                )  # fmt: skip
                current["hook_errors"] = []
            self._write_meta(canonical, current)
            if excluded:
                purge_session_files(self.root / canonical)
        if excluded:
            self._file_session(canonical)  # the code is gone: no later call joins this session
        return True

    def resolve_session(
        self,
        sid: str,
        platform: str,
        meeting_code: str,
        started_at: float,
        *,
        now_ms: int,
        continues: str | None = None,
    ) -> str:
        """Map a starting session to its canonical id.

        Returns ``sid`` itself when it is already stored or has no predecessor. A session of
        the same platform and (non-empty) meeting code is continued when it is ``ended`` and its last
        write was at most ``REJOIN_WINDOW_S`` ago, or ``recording`` with no write for at least
        ``STALLED_AFTER_S`` (server time, ``now_ms``). Then ``sid`` becomes its alias, it is
        ``recording`` again and its id is returned. The most recently written candidate wins.
        Idempotent: a retried call for the same ``sid`` returns the same answer without
        another join. On the client clock, ``started_at`` must also lie between 5 s before and
        ``REJOIN_WINDOW_S`` after the candidate's newest client timestamp (see ``_continuable``; a
        ``recording`` one gives ``QUIET_NO_END_S``).

        ``continues`` names the predecessor outright: it is taken without waiting for it to look
        stalled, and without a meeting code, but only from the same platform and call.
        """
        _check_sid(sid)
        _check_now(now_ms)
        with self._resolve_lock:
            alias = self._aliases.get(sid)
            if alias is not None:
                return alias["canonical"]
            if self._exists(sid):
                return sid
            named = self._named_predecessor(continues, platform, meeting_code)
            if not meeting_code and named is None:
                return sid  # a call without a code (new-meeting page) is never a continuation
            best: tuple[int, str] | None = None
            candidates = self._by_meeting.get((platform, meeting_code), []) if meeting_code else []
            for cand in candidates if named is None else [named]:
                meta = self._try_meta(cand)
                newer = best is None or (meta is not None and meta["last_write_ms"] > best[0])
                fits = meta is not None and _continuable(meta, now_ms, started_at, named=named is not None)
                if meta is not None and fits and newer:
                    best = (meta["last_write_ms"], cand)
            if best is None:
                return sid
            canonical = best[1]
            with self._lock(canonical):
                meta = self._try_meta(canonical)
                if meta is None or not _continuable(meta, now_ms, started_at, named=named is not None):
                    return sid
                joins = meta["joins"] + 1
                meta.update(
                    state="recording", ended_at=None, incomplete=False, joins=joins, last_write_ms=now_ms
                )
                self._write_meta(canonical, meta)
            self._aliases[sid] = {"canonical": canonical, "join": joins}
            self._save_aliases()
            return canonical

    def _named_predecessor(self, continues: str | None, platform: str, meeting_code: str) -> str | None:
        """The stored session behind a ``continues`` claim, when it is of the same call. Holds the
        resolve lock already."""
        if not isinstance(continues, str) or not SESSION_ID_RE.fullmatch(continues):
            return None
        alias = self._aliases.get(continues)
        canonical = alias["canonical"] if alias else continues
        meta = self._try_meta(canonical) if self._exists(canonical) else None
        if meta is None or meta["platform"] != platform or self._is_excluded(canonical, meta):
            return None
        codes = {meta["meeting_code"], meeting_code} - {""}
        return canonical if len(codes) <= 1 else None

    # ---- internals: routing, locks, metadata ----------------------------------------------

    def _lock(self, sid: str) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(sid, threading.Lock())

    def _route(self, sid: str) -> tuple[str, int]:
        """(canonical sid, join number) for a validated sid."""
        with self._resolve_lock:
            alias = self._aliases.get(sid)
        if alias is None:
            return sid, 0
        return alias["canonical"], alias["join"]

    def _exists(self, sid: str) -> bool:
        return (self.root / sid / "session.json").is_file()

    def _session_dirs(self) -> list[str]:
        try:
            names = [p.name for p in self.root.iterdir() if p.is_dir()]
        except FileNotFoundError:
            return []
        return sorted(n for n in names if SESSION_ID_RE.fullmatch(n))

    def _read_meta(self, sid: str) -> dict[str, Any] | None:
        """``None`` when the session does not exist; ``CorruptSession`` when its file is bad."""
        try:
            raw = (self.root / sid / "session.json").read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            raise CorruptSession(sid) from exc
        try:
            meta = json.loads(raw)
        except ValueError as exc:
            raise CorruptSession(sid) from exc
        if not (
            isinstance(meta, dict)
            and meta.keys() >= _META_KEYS
            and meta["id"] == sid
            and meta["state"] in _STATES
            and all(type(meta[k]) is int for k in _INT_KEYS)
        ):
            raise CorruptSession(sid)
        return meta

    def _try_meta(self, sid: str) -> dict[str, Any] | None:
        """Like ``_read_meta`` but a corrupt file is logged (once) and reads as missing."""
        try:
            return self._read_meta(sid)
        except CorruptSession:
            if sid not in self._warned:
                self._warned.add(sid)
                log.warning("skipping session %s: session.json is unreadable (left as is)", sid)
            return None

    def _is_excluded(self, canonical: str, meta: dict[str, Any]) -> bool:
        return meta.get("excluded") is True or (self.root / canonical / EXCLUDED_MARKER).exists()

    def _drop_reuse_markers(self, sid: str) -> None:
        for name in REUSE_MARKERS:
            (self.root / sid / name).unlink(missing_ok=True)

    def _write_meta(self, sid: str, meta: dict[str, Any]) -> None:
        _atomic_write(self.root / sid / "session.json", json.dumps(meta, ensure_ascii=False).encode("utf-8"))

    def _create(self, sid: str, start: SessionStart, now_ms: int) -> dict[str, Any]:
        (self.root / sid / "streams").mkdir(parents=True, exist_ok=True)
        return {
            "id": sid,
            "platform": start.platform,
            "meeting_code": start.meeting_code,
            "title": start.title,
            "state": "recording",
            "incomplete": False,
            "lost_audio": False,
            "error": None,
            "created_at": _ms(start.started_at),
            "ended_at": None,
            "outputs": [],
            "joins": 0,
            "last_write_ms": now_ms,  # server clock
            "last_t": _ms(start.started_at),  # newest client timestamp seen
        }

    @staticmethod
    def _apply_event(meta: dict[str, Any], event: Any) -> None:
        if isinstance(event, Title):
            meta["title"] = event.title
            if event.meeting_code and not meta["meeting_code"]:
                meta["meeting_code"] = event.meeting_code  # never replaces a known code
        elif isinstance(event, Raw) and event.kind == LOST_AUDIO_KIND:
            meta["lost_audio"] = True  # the extension had to throw audio away (its buffer was full)
        elif isinstance(event, SessionEnd) and meta["state"] in ("recording", "ended"):
            t = _ms(event.t)
            meta["state"] = "ended"
            meta["ended_at"] = t if meta["ended_at"] is None else max(meta["ended_at"], t)

    def _batch_log(self, sid: str) -> _BatchLog:
        found = self._batches.get(sid)
        if found is None:
            found = self._batches[sid] = _BatchLog(self.root / sid / "batches.log")
        return found

    # ---- internals: aliases ---------------------------------------------------------------

    def _alias_path(self) -> Path:
        return self.root / "aliases.json"

    def _load_aliases(self) -> dict[str, dict[str, Any]]:
        path = self._alias_path()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            data = None
        valid = isinstance(data, dict) and all(
            isinstance(k, str)
            and SESSION_ID_RE.fullmatch(k)
            and isinstance(v, dict)
            and isinstance(v.get("canonical"), str)
            and SESSION_ID_RE.fullmatch(v["canonical"])
            and type(v.get("join")) is int
            and v["join"] >= 1
            for k, v in data.items()
        )
        if valid:
            return data
        stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime())  # a file name, not a decision
        target = path.with_name(f"{path.name}.corrupt-{stamp}")
        n = 1
        while target.exists():
            target = path.with_name(f"{path.name}.corrupt-{stamp}-{n}")
            n += 1
        log.warning("aliases.json is unreadable; moved to %s and starting empty", target.name)
        _fs.replace(path, target)
        return {}

    def _save_aliases(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        _atomic_write(self._alias_path(), json.dumps(self._aliases).encode("utf-8"))

    # ---- internals: files -----------------------------------------------------------------

    @staticmethod
    def _append_bytes(path: Path, data: bytes) -> None:
        """Append, first closing a torn last line left by a crash."""
        with open(path, "a+b") as fh:
            if fh.tell() > 0:
                fh.seek(-1, os.SEEK_END)
                if fh.read(1) != b"\n":
                    data = b"\n" + data
            fh.write(data)
            fh.flush()

    def _stream_state(self, sid: str, stream: str) -> _Stream:
        """Next-seq state of a stream; recovered from disk (and a half finished gap fill
        completed) the first time it is touched."""
        key = (sid, stream)
        state = self._streams.get(key)
        if state is None:
            streams_dir = self.root / sid / "streams"
            state = self._recover_stream(streams_dir, stream)
            self._drain_pending(streams_dir, stream, state, streams_dir / ".pending" / stream)
            self._streams[key] = state
        return state

    @staticmethod
    def _recover_stream(streams_dir: Path, stream: str) -> _Stream:
        """Rebuild the next seq from the index, dropping what a crash left half written: a
        torn last index line, index entries the audio file does not hold (power loss), audio
        bytes without an index line, stale pending files."""
        index_path = streams_dir / f"{stream}.chunks.jsonl"
        data_path = streams_dir / f"{stream}.webm"
        raw = index_path.read_bytes() if index_path.exists() else b""
        good: list[dict[str, Any]] = []
        lengths: list[int] = []
        for line in raw.splitlines(keepends=True):
            try:
                entry = json.loads(line)
                ok = (
                    line.endswith(b"\n")
                    and isinstance(entry, dict)
                    and all(type(entry.get(k)) is int for k in ("seq", "offset", "len"))
                )
            except ValueError:
                ok = False
            if not ok:
                break
            good.append(entry)
            lengths.append(len(line))
        size = data_path.stat().st_size if data_path.exists() else 0
        while good and good[-1]["offset"] + good[-1]["len"] > size:
            good.pop()
            lengths.pop()
        valid_len = sum(lengths)
        if valid_len != len(raw):
            with open(index_path, "r+b") as fh:
                fh.truncate(valid_len)
        data_end = good[-1]["offset"] + good[-1]["len"] if good else 0
        if size > data_end:  # never extends: only shortens
            with open(data_path, "r+b") as fh:
                fh.truncate(data_end)
        next_seq = good[-1]["seq"] + 1 if good else 0
        pending_dir = streams_dir / ".pending" / stream
        if pending_dir.is_dir():
            for f in pending_dir.iterdir():
                if f.name.isdigit() and int(f.name) < next_seq:
                    f.unlink()
        return _Stream(next_seq)

    def _append_chunk(
        self, streams_dir: Path, stream: str, state: _Stream, seq: int, t: int, data: bytes
    ) -> None:
        data_path = streams_dir / f"{stream}.webm"
        with open(data_path, "ab") as fh:
            offset = fh.tell()
            fh.write(data)
            fh.flush()
        entry = json.dumps({"seq": seq, "t": t, "offset": offset, "len": len(data)}, separators=(",", ":"))
        with open(streams_dir / f"{stream}.chunks.jsonl", "ab") as fh:
            fh.write(entry.encode("utf-8") + b"\n")
            fh.flush()
        state.next_seq = seq + 1

    def _drain_pending(self, streams_dir: Path, stream: str, state: _Stream, pending_dir: Path) -> None:
        while True:
            nxt = pending_dir / str(state.next_seq)
            if not nxt.is_file():
                break
            blob = nxt.read_bytes()
            if len(blob) < _T_HEADER.size:  # cannot happen with atomic writes; do not stall
                nxt.unlink()
                break
            (t,) = _T_HEADER.unpack_from(blob)
            self._append_chunk(streams_dir, stream, state, state.next_seq, t, blob[_T_HEADER.size :])
            nxt.unlink()

    def _settle(self, sid: str) -> None:
        """Recover every stream of a session (caller holds its lock), so that a gap fill a
        crash interrupted is finished before the session is processed."""
        streams_dir = self.root / sid / "streams"
        names: set[str] = set()
        if streams_dir.is_dir():
            for p in streams_dir.iterdir():
                if p.name.endswith(".chunks.jsonl"):
                    names.add(p.name[: -len(".chunks.jsonl")])
                elif p.name.endswith(".webm"):
                    names.add(p.name[: -len(".webm")])
            pending_root = streams_dir / ".pending"
            if pending_root.is_dir():
                names.update(d.name for d in pending_root.iterdir() if d.is_dir())
        for name in sorted(names):
            self._stream_state(sid, name)

    def _has_pending(self, sid: str) -> bool:
        pending_root = self.root / sid / "streams" / ".pending"
        if not pending_root.is_dir():
            return False
        return any(f.name.isdigit() for d in pending_root.iterdir() if d.is_dir() for f in d.iterdir())


def purge_session_files(session_dir: Path, keep: tuple[str, ...] = ("session.json",)) -> None:
    """Delete everything in a session directory except the files named in ``keep``."""
    for entry in Path(session_dir).iterdir():
        if entry.name in keep:
            continue
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry, ignore_errors=True)
        else:
            entry.unlink(missing_ok=True)


def _note_late_write(meta: dict[str, Any]) -> bool:
    """New data for a session that already left ``recording``/``ended``: a ``queued`` one is
    ``ended`` again (its quiet time starts over and it is queued anew); a ``processing`` or
    ``done`` one is ``stale`` (the queue runs it again once its job is over)."""
    if meta["state"] == "queued":
        meta["state"] = "ended"
        return True  # back to ended: the caller drops the transcript-reuse markers
    if meta["state"] in ("processing", "done"):
        meta["stale"] = True
    return False


def _continuable(meta: dict[str, Any], now_ms: int, started_at: float, *, named: bool = False) -> bool:
    """Whether a session starting at client time ``started_at`` (server time ``now_ms``) continues
    the session ``meta``: recently written (server clock) and, on the client's own clock, started
    right where that session left off. The second test keeps two calls apart that only arrive
    back to back, as when the extension replays its backlog after the daemon was down. A session that
    never ended waits longer (until it would be closed as finished). ``named``: the new session says
    itself that it goes on with this one, so it need not look stalled."""
    gap_ms = started_at - meta["last_t"]  # both client clock
    window_s = QUIET_NO_END_S if meta["state"] == "recording" else REJOIN_WINDOW_S
    if not -REJOIN_CLOCK_TOLERANCE_MS <= gap_ms <= window_s * 1000:
        return False
    quiet_ms = now_ms - meta["last_write_ms"]
    if meta["state"] == "ended":
        return quiet_ms <= REJOIN_WINDOW_S * 1000
    return meta["state"] == "recording" and (named or quiet_ms >= STALLED_AFTER_S * 1000)


def _event_time(event: Any) -> float:
    if isinstance(event, SessionStart):
        return event.started_at
    t = getattr(event, "t", None)
    if t is None:
        t = (event.model_extra or {}).get("t")
    ok = isinstance(t, (int, float)) and not isinstance(t, bool) and math.isfinite(t) and t >= 0
    return t if ok else 0


def _info(meta: dict[str, Any]) -> SessionInfo:
    return SessionInfo.model_validate({k: v for k, v in meta.items() if k in SessionInfo.model_fields})
