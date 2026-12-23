"""Session store: chunk ordering, quiet detection, rejoin routing, crash safety."""

from __future__ import annotations

import json
import logging
import threading

import pytest
from pydantic import ValidationError

from pleed import paths
from pleed.protocol import ProtocolMismatch
from pleed.store import (
    BATCH_IDS_KEPT,
    QUIET_AFTER_END_S,
    QUIET_NO_END_S,
    REJOIN_WINDOW_S,
    STALLED_AFTER_S,
    CorruptSession,
    SessionInfo,
    SessionStore,
    UnknownSession,
)

T0 = 1_796_292_930_000  # client epoch ms
NOW = 1_800_000_000_000  # server epoch ms; deliberately far from the client clock
SID = "meet-20261203T101530-k3x7"
SID2 = "meet-20261203T101830-aaaa"
SID3 = "meet-20261203T102130-bbbb"


def append(store, sid, evs, *, now_ms=NOW, **kw):
    return store.append_events(sid, evs, now_ms=now_ms, **kw)


def put(store, sid, stream, seq, t, data, *, now_ms=NOW):
    return store.put_chunk(sid, stream, seq, t, data, now_ms=now_ms)


def resolve(store, sid, platform, code, *, now_ms=NOW, started_at=None):
    """``started_at`` defaults to a client that starts again a second after the newest client
    timestamp of that meeting's sessions (the rejoin's client-clock check passes); tests of that
    check pass it explicitly."""
    if started_at is None:
        started_at = max((m["last_t"] + 1000 for m in metas(store, platform, code)), default=T0)
    return store.resolve_session(sid, platform, code, started_at, now_ms=now_ms)


def metas(store, platform, code):
    for path in store.root.glob("*/session.json"):
        try:
            meta = json.loads(path.read_text())
        except ValueError:
            continue
        if (meta["platform"], meta["meeting_code"]) == (platform, code):
            yield meta


def start_event(sid=SID, started_at=T0, code="abc-defg-hij", platform="meet", title="Weekly"):
    return {
        "type": "session_start",
        "protocol": 1,
        "session": sid,
        "platform": platform,
        "meeting_code": code,
        "title": title,
        "url": f"https://meet.example.test/{code}",
        "started_at": started_at,
        "ext_version": "0.1.0",
        "browser": "chrome/120",
    }


def end_event(t, reason="left"):
    return {"type": "session_end", "t": t, "reason": reason}


@pytest.fixture
def store(tmp_path) -> SessionStore:
    return SessionStore(tmp_path / "sessions")


@pytest.fixture
def started(store) -> SessionStore:
    append(store, SID, [start_event()])
    return store


def webm(store: SessionStore, sid: str, stream: str) -> bytes:
    return (store.root / sid / "streams" / f"{stream}.webm").read_bytes()


def index(store: SessionStore, sid: str, stream: str) -> list[dict]:
    path = store.root / sid / "streams" / f"{stream}.chunks.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()]


def events(store: SessionStore, sid: str) -> list[dict]:
    path = store.root / sid / "events.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()]


# --- constants, layout --------------------------------------------------------------------


def test_constants():
    assert (QUIET_AFTER_END_S, QUIET_NO_END_S, REJOIN_WINDOW_S) == (120, 900, 120)


def test_default_root_is_the_sessions_dir():
    assert SessionStore().root == paths.sessions_dir()


def test_session_start_creates_layout_and_info(store):
    append(store, SID, [start_event(title="Standup")])
    root = store.root / SID
    assert (root / "session.json").is_file()
    assert (root / "events.jsonl").is_file()
    assert (root / "streams").is_dir()
    info = store.get(SID)
    assert info == SessionInfo(
        id=SID,
        platform="meet",
        meeting_code="abc-defg-hij",
        title="Standup",
        state="recording",
        incomplete=False,
        lost_audio=False,
        error=None,
        created_at=T0,
        ended_at=None,
        outputs=[],
    )


def test_events_are_stored_verbatim_one_per_line(started):
    raw = {"type": "future_thing", "t": T0 + 1, "payload": {"a": [1, 2]}}
    append(started, SID, [raw, {"type": "title", "t": T0 + 2, "title": "Renamed", "x": 1}])
    stored = events(started, SID)
    assert [e["type"] for e in stored] == ["session_start", "future_thing", "title"]
    assert stored[1] == raw
    assert stored[2]["x"] == 1
    assert started.get(SID).title == "Renamed"


def test_title_event_with_a_meeting_code_fills_an_empty_code(store):
    """A call started from the /new page begins without a code; Meet moves to /<code> later."""
    append(store, SID, [start_event(code="")])
    append(store, SID, [{"type": "title", "t": T0 + 1, "title": "Sync", "meeting_code": "abc-defg-hij"}])
    info = store.get(SID)
    assert (info.meeting_code, info.title) == ("abc-defg-hij", "Sync")
    assert events(store, SID)[-1]["meeting_code"] == "abc-defg-hij"  # stored verbatim


def test_title_meeting_code_never_replaces_a_known_code_or_sets_an_empty_one(store):
    append(store, SID, [start_event(code="abc-defg-hij")])
    append(store, SID, [{"type": "title", "t": T0 + 1, "title": "a", "meeting_code": "zzz-zzzz-zzz"}])
    assert store.get(SID).meeting_code == "abc-defg-hij"
    append(store, SID2, [start_event(sid=SID2, code="", started_at=T0 + 5)])
    append(store, SID2, [{"type": "title", "t": T0 + 6, "title": "b", "meeting_code": ""}])
    assert store.get(SID2).meeting_code == ""


def test_a_late_meeting_code_makes_the_session_a_rejoin_candidate(store):
    append(store, SID, [start_event(code="")])
    append(store, SID, [{"type": "title", "t": T0 + 1, "title": "x", "meeting_code": "abc-defg-hij"}])
    append(store, SID, [end_event(T0 + 5000)], now_ms=NOW)
    assert resolve(store, SID2, "meet", "abc-defg-hij", now_ms=NOW + 1000) == SID
    # and the empty-code bucket no longer holds it
    other = "meet-20261203T120000-aaaa"
    assert resolve(store, other, "meet", "", now_ms=NOW + 1000) == other


def test_session_created_with_code_in_the_same_batch(store):
    append(
        store,
        SID,
        [start_event(code=""), {"type": "title", "t": T0 + 1, "title": "x", "meeting_code": "abc-defg-hij"}],
    )
    assert store.get(SID).meeting_code == "abc-defg-hij"


def test_a_session_is_filed_under_one_meeting_code_even_when_the_filing_is_replayed(store):
    """The create and the late-code batches may file the session in either order."""
    append(store, SID, [start_event(code="")])
    append(store, SID, [{"type": "title", "t": T0 + 1, "title": "x", "meeting_code": "abc-defg-hij"}])
    store._file_session(SID)  # a stale filing of the creating batch, replayed late
    holders = [key for key, sids in store._by_meeting.items() if SID in sids]
    assert holders == [("meet", "abc-defg-hij")]


def test_a_call_without_a_meeting_code_is_never_continued(store):
    """Two calls begun on the new-meeting page are two sessions, however close they are."""
    append(store, SID, [start_event(code="")])
    append(store, SID, [end_event(T0 + 5000)], now_ms=NOW)
    append(store, SID2, [start_event(sid=SID2, code="", started_at=T0 + 6000)], now_ms=NOW + 1000)
    assert store.get(SID).state == "ended"
    assert store.get(SID2).id == SID2
    assert store.get(SID2).state == "recording"
    third = "meet-20261203T120000-bbbb"
    assert resolve(store, third, "meet", "", now_ms=NOW + 2000) == third


def test_a_client_sent_join_field_is_not_kept(store):
    """``join`` is the store's own tag for events of a rejoin: a client cannot set it."""
    append(store, SID, [{**start_event(), "join": 3}])
    append(store, SID, [{"type": "title", "t": T0 + 1, "title": "x", "join": 2}])
    assert all("join" not in e for e in events(store, SID))
    append(store, SID, [end_event(T0 + 2)], now_ms=NOW)
    append(store, SID2, [{**start_event(sid=SID2, started_at=T0 + 1000), "join": 7}], now_ms=NOW + 1000)
    assert [e.get("join") for e in events(store, SID)][-1] == 1  # the real join number wins


def test_invalid_event_rejects_whole_batch(started):
    before = (started.root / SID / "events.jsonl").read_text()
    with pytest.raises(ValidationError):
        append(started, SID, [{"type": "title", "t": T0 + 1, "title": "ok"}, {"type": "title"}])
    assert (started.root / SID / "events.jsonl").read_text() == before


def test_protocol_mismatch_propagates(store):
    bad = start_event()
    bad["protocol"] = 2
    with pytest.raises(ProtocolMismatch):
        append(store, SID, [bad])
    assert not (store.root / SID).exists()


def test_events_for_unknown_session_need_a_session_start(store):
    with pytest.raises(UnknownSession):
        append(store, SID, [{"type": "title", "t": T0, "title": "x"}])
    with pytest.raises(UnknownSession):
        put(store, SID, "lane0", 0, T0, b"x")
    with pytest.raises(UnknownSession):
        store.get(SID)
    assert not (store.root / SID).exists()


def test_session_start_for_another_sid_rejected(store):
    with pytest.raises(ValueError):
        append(store, SID, [start_event(sid=SID2)])
    assert not (store.root / SID).exists()


def test_empty_batch_is_a_no_op(started):
    append(started, SID, [])
    assert len(events(started, SID)) == 1


# --- hardening: names that become paths ---------------------------------------------------


@pytest.mark.parametrize(
    "sid",
    [
        "../x",
        "../meet-20261203T101530-k3x7",
        "meet-20261203T101530-k3x7/..",
        "meet-20261203T101530-K3X7",
        "meet-٢٠٢٦١٢٠٣T101530-k3x7",
        "meet-20261203T101530-k3x7\n",
        "",
    ],
)
def test_bad_sid_refused_before_touching_the_filesystem(store, sid):
    calls = [
        lambda: append(store, sid, [start_event()]),
        lambda: put(store, sid, "lane0", 0, T0, b"x"),
        lambda: store.get(sid),
        lambda: store.set_state(sid, "queued"),
        lambda: resolve(store, sid, "meet", "abc"),
    ]
    for call in calls:
        with pytest.raises(ValueError):
            call()
    assert not store.root.exists() or list(store.root.iterdir()) == []


@pytest.mark.parametrize(
    "stream",
    [
        "",
        "../x",
        "Lane0",
        "0lane",
        "lane 0",
        "lane0.webm",
        "a" * 33,
        "lane0~",
        "lane0~1",
        "lane0~1234",
        "lane0~a",
        "lane/0",
        "~1",
        "lane0\n",
    ],
)
def test_bad_stream_name_refused(started, stream):
    with pytest.raises(ValueError):
        put(started, SID, stream, 0, T0, b"x")
    assert list((started.root / SID / "streams").iterdir()) == []


@pytest.mark.parametrize("stream", ["s0", "lane0", "a" * 32, "p_1"])
def test_good_stream_names_accepted(started, stream):
    assert put(started, SID, stream, 0, T0, b"x") is True


def test_tilde_stream_names_refused_in_events_too(started):
    for bad in ("lane0~1", "p-alice", "Lane0"):
        with pytest.raises(ValidationError):
            append(started, SID, [{"type": "stream_removed", "t": T0, "stream": bad}])
    assert len(events(started, SID)) == 1


@pytest.mark.parametrize("call", ["append", "put", "resolve"])
def test_now_ms_is_required(started, call):
    with pytest.raises(TypeError):
        if call == "append":
            started.append_events(SID, [end_event(T0)])
        elif call == "put":
            started.put_chunk(SID, "lane0", 0, T0, b"x")
        else:
            started.resolve_session(SID2, "meet", "abc-defg-hij", T0)


def test_negative_seq_or_t_refused(started):
    with pytest.raises(ValueError):
        put(started, SID, "lane0", -1, T0, b"x")
    with pytest.raises(ValueError):
        put(started, SID, "lane0", 0, -5, b"x")


# --- chunks -------------------------------------------------------------------------------


def test_chunks_append_in_seq_order_and_dedupe(started):
    assert put(started, SID, "lane0", 0, T0 + 0, b"AAA") is True
    assert put(started, SID, "lane0", 1, T0 + 2000, b"BB") is True
    assert put(started, SID, "lane0", 1, T0 + 2000, b"ZZZZ") is False
    assert put(started, SID, "lane0", 2, T0 + 4000, b"C") is True
    assert webm(started, SID, "lane0") == b"AAABBC"
    assert index(started, SID, "lane0") == [
        {"seq": 0, "t": T0, "offset": 0, "len": 3},
        {"seq": 1, "t": T0 + 2000, "offset": 3, "len": 2},
        {"seq": 2, "t": T0 + 4000, "offset": 5, "len": 1},
    ]


def test_out_of_order_chunk_held_until_gap_filled(started):
    pending = started.root / SID / "streams" / ".pending" / "lane0" / "2"
    assert put(started, SID, "lane0", 0, T0, b"A") is True
    assert put(started, SID, "lane0", 2, T0 + 4000, b"C") is True
    assert pending.is_file()
    assert webm(started, SID, "lane0") == b"A"
    assert put(started, SID, "lane0", 2, T0 + 4000, b"C") is False  # pending duplicate
    assert put(started, SID, "lane0", 1, T0 + 2000, b"B") is True
    assert webm(started, SID, "lane0") == b"ABC"
    assert not pending.exists()
    assert [(e["seq"], e["t"]) for e in index(started, SID, "lane0")] == [
        (0, T0),
        (1, T0 + 2000),
        (2, T0 + 4000),
    ]


def test_gap_run_drains_in_order(started):
    for seq in (3, 5, 4, 2, 1):
        assert put(started, SID, "s1", seq, T0 + seq, bytes([65 + seq])) is True
    assert not (started.root / SID / "streams" / "s1.webm").exists()  # nothing before seq 0
    put(started, SID, "s1", 0, T0, b"A")
    assert webm(started, SID, "s1") == b"ABCDEF"


def test_streams_are_independent(started):
    put(started, SID, "s1", 0, T0, b"1")
    put(started, SID, "s2", 0, T0, b"2")
    assert (webm(started, SID, "s1"), webm(started, SID, "s2")) == (b"1", b"2")


def test_chunk_state_survives_a_restart(started):
    put(started, SID, "lane0", 0, T0, b"A")
    put(started, SID, "lane0", 2, T0 + 4000, b"C")
    reopened = SessionStore(started.root)
    assert put(reopened, SID, "lane0", 0, T0, b"A") is False
    assert put(reopened, SID, "lane0", 2, T0 + 4000, b"C") is False
    assert put(reopened, SID, "lane0", 1, T0 + 2000, b"B") is True
    assert webm(reopened, SID, "lane0") == b"ABC"


def test_stale_pending_file_is_dropped_on_recovery(started):
    put(started, SID, "lane0", 0, T0, b"A")
    stale = started.root / SID / "streams" / ".pending" / "lane0" / "0"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"\x00" * 8 + b"A")  # drained into the file, crash before unlink
    reopened = SessionStore(started.root)
    assert put(reopened, SID, "lane0", 1, T0 + 2000, b"B") is True
    assert not stale.exists()
    assert webm(reopened, SID, "lane0") == b"AB"


def test_unknown_event_with_non_finite_time_is_refused_not_crashed(started):
    with pytest.raises(ValueError):
        append(started, SID, [{"type": "future", "t": float("inf")}])


def test_crash_between_data_and_index_does_not_duplicate_audio(started):
    put(started, SID, "lane0", 0, T0, b"AAA")
    # simulate a crash after the data write but before the index line (and a torn index line)
    streams = started.root / SID / "streams"
    with open(streams / "lane0.webm", "ab") as fh:
        fh.write(b"BB")
    with open(streams / "lane0.chunks.jsonl", "ab") as fh:
        fh.write(b'{"seq": 1, "t"')
    reopened = SessionStore(started.root)
    assert put(reopened, SID, "lane0", 1, T0 + 2000, b"BB") is True
    assert webm(reopened, SID, "lane0") == b"AAABB"
    assert [e["seq"] for e in index(reopened, SID, "lane0")] == [0, 1]


def test_concurrent_writers_keep_order_and_count(started):
    errors: list[Exception] = []
    results: list[bool] = []

    def worker(seqs):
        try:
            for seq in seqs:
                results.append(put(started, SID, "lane0", seq, T0 + seq, f"{seq:03d}".encode()))
        except Exception as exc:  # noqa: BLE001  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(range(i, 60, 4),)) for i in range(4)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert not errors
    assert all(results)
    assert webm(started, SID, "lane0") == "".join(f"{i:03d}" for i in range(60)).encode()


# --- quiet detection (server clock only) --------------------------------------------------


def test_end_event_then_quiet_makes_candidate(started):
    append(started, SID, [end_event(T0 + 10_000)], now_ms=NOW + 10_000)
    info = started.get(SID)
    assert (info.state, info.ended_at) == ("ended", T0 + 10_000)
    assert started.finished_candidates(NOW + 10_000 + 119_000) == []
    assert started.finished_candidates(NOW + 10_000 + 120_000) == []  # not yet: must exceed
    assert started.finished_candidates(NOW + 10_000 + 121_000) == [SID]
    assert started.get(SID).incomplete is False


def test_a_late_write_resets_the_quiet_clock(started):
    append(started, SID, [end_event(T0 + 1000)], now_ms=NOW + 1000)
    put(started, SID, "lane0", 0, T0, b"A", now_ms=NOW + 100_000)
    assert started.finished_candidates(NOW + 121_000) == []
    assert started.finished_candidates(NOW + 221_000) == [SID]


def test_client_clock_skew_does_not_matter(store):
    hour = 3_600_000
    skewed = T0 + hour  # the page clock runs one hour ahead of the server
    append(store, SID, [start_event(started_at=skewed)], now_ms=NOW)
    put(store, SID, "lane0", 0, skewed + 2000, b"A", now_ms=NOW + 2000)
    append(store, SID, [end_event(skewed + 3000)], now_ms=NOW + 3000)
    assert store.finished_candidates(NOW + 3000 + 119_000) == []
    assert store.finished_candidates(NOW + 3000 + 121_000) == [SID]

    append(store, SID2, [start_event(sid=SID2, started_at=skewed, code="other")], now_ms=NOW)
    assert store.finished_candidates(NOW + 899_000) == [SID]
    assert store.finished_candidates(NOW + 901_000) == [SID, SID2]
    assert store.get(SID2).incomplete is True


def test_no_end_event_quiet_900s_marks_incomplete(started):
    append(started, SID, [{"type": "title", "t": T0 + 5000, "title": "x"}], now_ms=NOW + 5000)
    assert started.finished_candidates(NOW + 5000 + 899_000) == []
    assert started.get(SID).state == "recording"
    assert started.finished_candidates(NOW + 5000 + 901_000) == [SID]
    info = started.get(SID)
    assert info.incomplete is True
    assert info.state == "ended"
    assert info.ended_at == T0 + 5000  # newest client timestamp, not a server time
    assert started.finished_candidates(NOW + 5000 + 902_000) == [SID]  # stable on repeat


def test_only_recording_or_ended_sessions_are_candidates(started):
    append(started, SID, [end_event(T0)])
    for state in ("queued", "processing", "done", "failed"):
        started.set_state(SID, state)
        assert started.finished_candidates(NOW + 10_000_000) == []


def test_candidates_report_lost_audio_when_a_gap_was_never_filled(started):
    put(started, SID, "lane0", 0, T0, b"A")
    put(started, SID, "lane0", 2, T0 + 4000, b"C")
    append(started, SID, [end_event(T0)])
    assert started.finished_candidates(NOW + 130_000) == [SID]
    assert started.get(SID).lost_audio is True


def test_lost_audio_marker_from_the_extension_flags_the_session(started):
    """The extension's outbox sends ``raw {kind: "lost_audio"}`` when it had to refuse audio."""
    assert started.get(SID).lost_audio is False
    append(started, SID, [{"type": "raw", "t": T0 + 1, "kind": "meet_sync", "data": {}}])
    assert started.get(SID).lost_audio is False  # other raw payloads do not
    marker = {"type": "raw", "t": T0 + 2, "kind": "lost_audio", "data": {"reason": "outbox_full"}}
    append(started, SID, [marker])
    assert started.get(SID).lost_audio is True


def test_candidates_oldest_first(store):
    append(store, SID, [start_event(started_at=T0 + 500, code="b")])
    append(store, SID2, [start_event(sid=SID2, started_at=T0, code="a")])
    assert store.finished_candidates(NOW + 10_000_000) == [SID2, SID]


# --- set_state, list ----------------------------------------------------------------------


# --- late writes (after the session left recording/ended) -----------------------------------


def ended_and(store, state):
    append(store, SID, [start_event()])
    put(store, SID, "lane0", 0, T0, b"A")
    append(store, SID, [end_event(T0 + 2000)])
    store.set_state(SID, state)


def test_a_late_write_to_a_queued_session_reopens_it_as_ended(store):
    ended_and(store, "queued")
    assert put(store, SID, "lane0", 1, T0 + 2000, b"B", now_ms=NOW + 5000) is True
    info = store.get(SID)
    assert info.state == "ended" and not info.stale
    assert store.finished_candidates(NOW + 5000 + QUIET_AFTER_END_S * 1000) == []  # quiet timer re-armed
    assert store.finished_candidates(NOW + 5000 + QUIET_AFTER_END_S * 1000 + 1) == [SID]

    store.set_state(SID, "queued")
    append(store, SID, [{"type": "title", "t": T0 + 3000, "title": "late"}], now_ms=NOW + 9000)
    assert store.get(SID).state == "ended"


@pytest.mark.parametrize("state", ["processing", "done"])
def test_a_late_write_to_a_processing_or_done_session_marks_it_stale(store, state):
    ended_and(store, state)
    assert store.get(SID).stale is False
    assert put(store, SID, "lane0", 1, T0 + 2000, b"B", now_ms=NOW + 5000) is True
    info = store.get(SID)
    assert info.state == state and info.stale is True
    assert webm(store, SID, "lane0") == b"AB"  # the data is kept for the next run


def test_late_events_mark_it_stale_too(store):
    ended_and(store, "processing")
    append(store, SID, [{"type": "title", "t": T0 + 3000, "title": "late"}], now_ms=NOW + 9000)
    assert store.get(SID).stale is True


def test_a_late_chunk_for_a_done_session_whose_audio_is_gone_is_not_written(store):
    import shutil

    ended_and(store, "done")
    shutil.rmtree(store.root / SID / "streams")  # retention removed the audio
    assert put(store, SID, "lane0", 1, T0 + 2000, b"B", now_ms=NOW + 5000) is True
    assert store.get(SID).stale is True
    assert not (store.root / SID / "streams").exists()  # no headless fragment of a stream


def test_set_state_and_meta(started):
    started.set_state(SID, "failed", error="boom", lost_audio=True)
    info = started.get(SID)
    assert (info.state, info.error, info.lost_audio) == ("failed", "boom", True)
    started.set_state(SID, "done", error=None, outputs=["a.md", "a.json"])
    info = started.get(SID)
    assert (info.state, info.error, info.outputs) == ("done", None, ["a.md", "a.json"])


def test_set_state_rejects_unknown_state_or_meta(started):
    with pytest.raises(ValueError):
        started.set_state(SID, "exploded")
    with pytest.raises(ValueError):
        started.set_state(SID, "queued", platform="zoom")
    assert started.get(SID).state == "recording"
    with pytest.raises(UnknownSession):
        started.set_state(SID2, "queued")


def test_list_newest_first_with_limit(store):
    append(store, SID, [start_event(started_at=T0, code="a")])
    append(store, SID2, [start_event(sid=SID2, started_at=T0 + 1000, code="b")])
    append(store, SID3, [start_event(sid=SID3, started_at=T0 + 2000, code="c")])
    assert [s.id for s in store.list(10)] == [SID3, SID2, SID]
    assert [s.id for s in store.list(2)] == [SID3, SID2]
    assert store.list(0) == []


def test_list_on_a_fresh_root_is_empty(tmp_path):
    assert SessionStore(tmp_path / "nothing").list(5) == []


def test_phase_belongs_to_a_processing_session_only(started):
    started.set_state(SID, "processing", phase="refine", refine={"status": "refined", "edits": 1})
    info = started.get(SID)
    assert (info.phase, info.refine) == ("refine", {"status": "refined", "edits": 1})
    started.set_state(SID, "processing", expect="processing")  # no phase given: it stays
    assert started.get(SID).phase == "refine"
    started.set_state(SID, "done", expect="processing")
    info = started.get(SID)
    assert (info.phase, info.refine["edits"]) == (None, 1)  # the summary outlives the job
    with pytest.raises(ValueError):
        started.set_state(SID, "processing", phase="thinking")
    with pytest.raises(ValueError):
        started.set_state(SID, "done", refine="refined")


def test_a_session_without_refine_never_gets_a_phase_key(started):
    started.set_state(SID, "processing")
    started.set_state(SID, "done", expect="processing")
    assert "phase" not in json.loads((started.root / SID / "session.json").read_text())


def test_set_state_expect_is_a_compare_and_set(started):
    append(started, SID, [end_event(T0)])
    assert started.set_state(SID, "queued", expect="recording") is False
    assert started.get(SID).state == "ended"
    assert started.set_state(SID, "queued", expect="ended", error="x") is True
    info = started.get(SID)
    assert (info.state, info.error) == ("queued", "x")
    assert started.set_state(SID, "processing", expect="ended") is False
    assert started.set_state(SID, "processing") is True  # no expectation: unconditional
    with pytest.raises(ValueError):
        started.set_state(SID, "done", expect="exploded")


def test_done_at_is_settable_clearable_and_survives_rewrites(started):
    assert started.get(SID).done_at is None
    started.set_state(SID, "done", done_at=NOW + 5)
    assert started.get(SID).done_at == NOW + 5
    started.set_state(SID, "done", title="Renamed")  # any later meta rewrite keeps it
    assert started.get(SID).done_at == NOW + 5
    started.set_state(SID, "queued", done_at=None)
    assert started.get(SID).done_at is None
    with pytest.raises(ValueError):
        started.set_state(SID, "done", done_at=-1)
    with pytest.raises(ValueError):
        started.set_state(SID, "done", done_at="soon")


# --- rejoin (quiet by the server clock, continuity by the client clock) ---------------------

END = NOW + 600_000  # server time of the first join's last write


def ended_session(store, code="abc-defg-hij"):
    """SID recorded and ended; its last server-side write is at END. The client clock is far
    from the server clock on purpose."""
    append(store, SID, [start_event(code=code)], now_ms=NOW)
    append(store, SID, [end_event(T0 + 600_000)], now_ms=END)


def test_rejoin_within_window_continues(store):
    ended_session(store)
    assert store.get(SID).state == "ended"
    got = resolve(store, SID2, "meet", "abc-defg-hij", now_ms=END + 60_000)
    assert got == SID
    info = store.get(SID)
    assert info.state == "recording"
    assert info.ended_at is None
    assert store.get(SID2) == info  # the alias reads the canonical session


def test_rejoin_outside_window_is_a_new_session(store):
    ended_session(store)
    assert resolve(store, SID2, "meet", "abc-defg-hij", now_ms=END + 180_000) == SID2
    assert store.get(SID).state == "ended"
    with pytest.raises(UnknownSession):
        store.get(SID2)  # nothing stored until its session_start arrives


def test_rejoin_window_edge(store):
    ended_session(store)
    assert resolve(store, SID2, "meet", "abc-defg-hij", now_ms=END + REJOIN_WINDOW_S * 1000) == SID
    # and a session at exactly the window is not yet a candidate for processing
    other = SessionStore(store.root.parent / "other")
    ended_session(other)
    assert other.finished_candidates(END + REJOIN_WINDOW_S * 1000) == []


def test_rejoin_quiet_is_server_clock_continuity_is_client_clock(store, tmp_path):
    ended_session(store)  # last client timestamp T0 + 600 s
    # continuous on the client clock but too long ago on the server clock: a new session
    got = resolve(store, SID3, "meet", "abc-defg-hij", now_ms=END + 500_000, started_at=T0 + 601_000)
    assert got == SID3
    # recent on the server clock, but the client clock jumped far ahead: another call
    other = SessionStore(tmp_path / "other")
    ended_session(other)
    assert resolve(other, SID2, "meet", "abc-defg-hij", now_ms=END + 60_000, started_at=T0 + 10**9) == SID2


def test_backlog_replay_of_two_calls_hours_apart_makes_two_sessions(store):
    """The daemon was down; the extension replays call A, then call B (same meeting code, 3 h later
    on the client clock) seconds apart on the server clock: they must not be merged."""
    a_end = T0 + 3600_000
    append(store, SID, [start_event()], now_ms=NOW)
    put(store, SID, "lane0", 0, a_end - 1000, b"A", now_ms=NOW + 1000)
    append(store, SID, [end_event(a_end)], now_ms=NOW + 2000)
    b_start = a_end + 3 * 3600_000
    append(store, SID2, [start_event(sid=SID2, started_at=b_start)], now_ms=NOW + 3000)
    assert store.get(SID2).id == SID2 and store.get(SID).state == "ended"


def test_backlog_replay_after_a_crash_never_merges_into_the_stalled_session(store):
    """Call A crashed (no session_end), call B came hours later: both replayed back to back."""
    append(store, SID, [start_event()], now_ms=NOW)
    put(store, SID, "lane0", 0, T0 + 2000, b"A", now_ms=NOW + 1000)
    later = NOW + 1000 + STALLED_AFTER_S * 1000 + 1000  # A looks stalled by now
    append(store, SID2, [start_event(sid=SID2, started_at=T0 + 3 * 3600_000)], now_ms=later)
    assert store.get(SID2).id == SID2 and store.get(SID).state == "recording"
    # the same reload a few seconds later on the client clock still continues A
    assert resolve(store, SID3, "meet", "abc-defg-hij", now_ms=later, started_at=T0 + 9000) == SID


def test_rejoin_client_clock_edges(store, tmp_path):
    def fresh(name):
        st = SessionStore(tmp_path / name)
        ended_session(st)  # last client timestamp T0 + 600 s
        return st

    def joins(name, started_at):
        return resolve(fresh(name), SID2, "meet", "abc-defg-hij", now_ms=END + 1000, started_at=started_at)

    last_t = T0 + 600_000
    window = REJOIN_WINDOW_S * 1000
    assert joins("a", last_t - 5000) == SID
    assert joins("b", last_t - 5001) == SID2
    assert joins("c", last_t + window) == SID
    assert joins("d", last_t + window + 1) == SID2


def test_rejoin_needs_same_platform_and_meeting_code(store):
    ended_session(store)
    assert resolve(store, SID2, "zoom", "abc-defg-hij", now_ms=END + 1000) == SID2
    assert resolve(store, SID3, "meet", "other", now_ms=END + 1000) == SID3
    assert store.get(SID).state == "ended"


def test_recording_session_quiet_over_10s_is_continued_after_a_reload(store):
    append(store, SID, [start_event()], now_ms=NOW)
    put(store, SID, "lane0", 0, T0, b"A", now_ms=NOW + 2000)
    quiet_for = STALLED_AFTER_S * 1000 + 1000
    assert resolve(store, SID2, "meet", "abc-defg-hij", now_ms=NOW + 2000 + quiet_for) == SID
    info = store.get(SID)
    assert info.state == "recording"
    append(store, SID2, [start_event(sid=SID2)], now_ms=NOW + 2000 + quiet_for)
    assert put(store, SID2, "lane0", 0, T0, b"B", now_ms=NOW + 14_000) is True
    assert webm(store, SID, "lane0~1") == b"B"
    assert events(store, SID)[-1]["join"] == 1


def test_recording_session_quiet_under_10s_is_a_live_tab_not_a_rejoin(store):
    append(store, SID, [start_event()], now_ms=NOW)
    put(store, SID, "lane0", 0, T0, b"A", now_ms=NOW + 2000)
    assert resolve(store, SID2, "meet", "abc-defg-hij", now_ms=NOW + 2000 + 5000) == SID2
    assert resolve(store, SID3, "meet", "abc-defg-hij", now_ms=NOW + 2000 + 9999) == SID3


def test_second_reload_of_a_stalled_session_joins_again(store):
    append(store, SID, [start_event()], now_ms=NOW)
    assert resolve(store, SID2, "meet", "abc-defg-hij", now_ms=NOW + 11_000) == SID
    # SID2 is itself gone 11 s later: the third load continues the same canonical session
    assert resolve(store, SID3, "meet", "abc-defg-hij", now_ms=NOW + 22_000) == SID
    put(store, SID3, "lane0", 0, T0, b"C", now_ms=NOW + 22_000)
    assert webm(store, SID, "lane0~2") == b"C"


def test_rejoin_of_a_session_already_queued_is_a_new_session(store):
    ended_session(store)
    store.set_state(SID, "queued")
    assert resolve(store, SID2, "meet", "abc-defg-hij", now_ms=END + 1000) == SID2


def test_rejoin_between_candidate_listing_and_queueing_makes_the_cas_fail(store):
    ended_session(store)
    assert store.finished_candidates(END + 60_000) == []  # still inside the rejoin window
    # the page comes back, then the queue acts on a stale decision
    assert resolve(store, SID2, "meet", "abc-defg-hij", now_ms=END + 61_000) == SID
    assert store.set_state(SID, "queued", expect="ended") is False
    assert store.get(SID).state == "recording"


def test_resolve_is_idempotent_for_the_same_sid(store):
    ended_session(store)
    assert resolve(store, SID2, "meet", "abc-defg-hij", now_ms=END + 1000) == SID
    append(store, SID2, [end_event(T0 + 700_000)], now_ms=END + 5000)
    # a retried session_start for SID2 must not reopen anything or bump the join again
    assert resolve(store, SID2, "meet", "abc-defg-hij", now_ms=END + 6000) == SID
    assert store.get(SID).state == "ended"
    assert resolve(store, SID, "meet", "abc-defg-hij", now_ms=END + 6000) == SID


def test_rejoin_picks_the_most_recently_written_candidate(store):
    append(store, SID, [start_event(code="m")], now_ms=NOW)
    append(store, SID, [end_event(T0)], now_ms=NOW + 100_000)
    append(store, SID2, [start_event(sid=SID2, code="m")], now_ms=NOW + 300_000)
    append(store, SID2, [end_event(T0)], now_ms=NOW + 400_000)
    assert resolve(store, SID3, "meet", "m", now_ms=NOW + 410_000) == SID2


def test_rejoin_routes_events_and_chunks_to_the_canonical_session(store):
    ended_session(store)
    append(store, SID2, [start_event(sid=SID2, started_at=T0 + 660_000)], now_ms=END + 60_000)
    assert not (store.root / SID2).exists()
    append(store, SID2, [{"type": "title", "t": T0 + 700_000, "title": "again"}], now_ms=END + 61_000)
    assert put(store, SID2, "lane0", 0, T0 + 700_000, b"R", now_ms=END + 61_000) is True
    assert not (store.root / SID2).exists()
    assert store.get(SID).title == "again"
    assert store.get(SID).state == "recording"
    stored = events(store, SID)
    assert [e["type"] for e in stored] == ["session_start", "session_end", "session_start", "title"]
    assert "join" not in stored[0] and "join" not in stored[1]
    assert stored[2]["join"] == 1 and stored[3]["join"] == 1
    assert stored[2]["session"] == SID2  # verbatim, only `join` is added


def test_rejoin_lane0_seq0_does_not_dedupe_against_the_first_join(store):
    append(store, SID, [start_event()], now_ms=NOW)
    assert put(store, SID, "lane0", 0, T0 + 1, b"FIRST") is True
    assert put(store, SID, "lane0", 1, T0 + 2001, b"first2") is True
    append(store, SID, [end_event(T0 + 3000)], now_ms=END)

    append(store, SID2, [start_event(sid=SID2, started_at=T0 + 30_000)], now_ms=END + 30_000)
    assert put(store, SID2, "lane0", 0, T0 + 31_000, b"SECOND", now_ms=END + 31_000) is True
    assert put(store, SID2, "lane0", 0, T0 + 31_000, b"SECOND", now_ms=END + 31_000) is False  # real dup

    assert webm(store, SID, "lane0") == b"FIRSTfirst2"
    assert webm(store, SID, "lane0~1") == b"SECOND"
    assert [e["seq"] for e in index(store, SID, "lane0~1")] == [0]

    append(store, SID2, [end_event(T0 + 40_000)], now_ms=END + 40_000)
    append(store, SID3, [start_event(sid=SID3, started_at=T0 + 50_000)], now_ms=END + 50_000)
    assert put(store, SID3, "lane0", 0, T0 + 51_000, b"THIRD", now_ms=END + 51_000) is True
    assert webm(store, SID, "lane0~2") == b"THIRD"
    assert store.get(SID3).id == SID


def test_aliases_persist_across_restarts_and_survive_a_torn_file(store):
    ended_session(store)
    append(store, SID2, [start_event(sid=SID2, started_at=T0 + 610_000)], now_ms=END + 10_000)
    reopened = SessionStore(store.root)
    assert reopened.get(SID2).id == SID
    assert put(reopened, SID2, "lane0", 0, T0, b"X", now_ms=END + 11_000) is True
    assert webm(reopened, SID, "lane0~1") == b"X"
    # the join counter continues after a restart
    append(reopened, SID2, [end_event(T0 + 620_000)], now_ms=END + 20_000)
    append(reopened, SID3, [start_event(sid=SID3, started_at=T0 + 630_000)], now_ms=END + 30_000)
    assert put(reopened, SID3, "lane0", 0, T0, b"Y", now_ms=END + 31_000) is True
    assert webm(reopened, SID, "lane0~2") == b"Y"
    # leftover temp file of an interrupted alias write is ignored
    (store.root / "aliases.json.tmp").write_text('{"meet-2026')
    assert SessionStore(store.root).get(SID3).id == SID


def test_list_hides_aliases_and_stray_files(store):
    ended_session(store)
    append(store, SID2, [start_event(sid=SID2, started_at=T0 + 610_000)], now_ms=END + 10_000)
    (store.root / "stray.txt").write_text("x")
    (store.root / "not-a-sid").mkdir()
    assert [s.id for s in store.list(10)] == [SID]


# --- crash-safe session.json --------------------------------------------------------------


def test_crash_safe_session_json(started):
    session_json = started.root / SID / "session.json"
    tmp = session_json.with_name("session.json.tmp")
    tmp.write_text('{"id": "meet-2026120')  # a write that died half way
    assert SessionStore(started.root).get(SID).title == "Weekly"
    started.set_state(SID, "queued")  # a later write replaces the stale temp file
    assert not tmp.exists()
    assert json.loads(session_json.read_text())["state"] == "queued"
    assert SessionStore(started.root).get(SID).state == "queued"


def test_session_json_writes_go_through_rename(started, monkeypatch):
    import os

    replaced: list[tuple[str, str]] = []
    real = os.replace
    monkeypatch.setattr(os, "replace", lambda a, b: (replaced.append((str(a), str(b))), real(a, b))[1])
    started.set_state(SID, "queued")
    target = str(started.root / SID / "session.json")
    assert (target + ".tmp", target) in replaced


# --- crash recovery of chunk streams ------------------------------------------------------


def test_crash_during_gap_fill_does_not_stall_the_stream(started):
    put(started, SID, "lane0", 0, T0, b"A")
    put(started, SID, "lane0", 2, T0 + 4000, b"C")  # parked: waiting for 1
    # crash during the fill of seq 1: seq 1 is in the file and the index, the drain of the
    # pending seq 2 never ran
    streams = started.root / SID / "streams"
    with open(streams / "lane0.webm", "ab") as fh:
        fh.write(b"B")
    with open(streams / "lane0.chunks.jsonl", "ab") as fh:
        fh.write(b'{"seq":1,"t":%d,"offset":1,"len":1}\n' % (T0 + 2000))
    assert (streams / ".pending" / "lane0" / "2").is_file()

    reopened = SessionStore(started.root)
    assert put(reopened, SID, "lane0", 2, T0 + 4000, b"C") is False  # already held
    assert put(reopened, SID, "lane0", 3, T0 + 6000, b"D") is True
    assert webm(reopened, SID, "lane0") == b"ABCD"
    assert [e["seq"] for e in index(reopened, SID, "lane0")] == [0, 1, 2, 3]
    assert list((streams / ".pending" / "lane0").iterdir()) == []


def test_finishing_a_session_completes_an_interrupted_gap_fill(started):
    put(started, SID, "lane0", 0, T0, b"A")
    put(started, SID, "lane0", 2, T0 + 4000, b"C")
    streams = started.root / SID / "streams"
    with open(streams / "lane0.webm", "ab") as fh:
        fh.write(b"B")
    with open(streams / "lane0.chunks.jsonl", "ab") as fh:
        fh.write(b'{"seq":1,"t":%d,"offset":1,"len":1}\n' % (T0 + 2000))
    append(started, SID, [end_event(T0)])
    reopened = SessionStore(started.root)
    assert reopened.finished_candidates(NOW + 200_000) == [SID]
    assert webm(reopened, SID, "lane0") == b"ABC"
    assert reopened.get(SID).lost_audio is False


def test_recovery_never_zero_extends_a_short_audio_file(started):
    for seq, data in enumerate((b"AAAA", b"BBBB", b"CCCC")):
        put(started, SID, "lane0", seq, T0 + seq, data)
    streams = started.root / SID / "streams"
    # power loss: the index (written later) survived, the audio tail did not
    with open(streams / "lane0.webm", "r+b") as fh:
        fh.truncate(6)  # seq 0 whole, seq 1 half, seq 2 gone
    reopened = SessionStore(started.root)
    assert put(reopened, SID, "lane0", 0, T0, b"AAAA") is False  # seq 0 is intact
    assert webm(reopened, SID, "lane0") == b"AAAA"  # shortened to the last whole chunk, no padding
    assert [e["seq"] for e in index(reopened, SID, "lane0")] == [0]
    # the dropped chunks are accepted again when the client resends them
    assert put(reopened, SID, "lane0", 1, T0 + 1, b"BBBB") is True
    assert put(reopened, SID, "lane0", 2, T0 + 2, b"CCCC") is True
    assert webm(reopened, SID, "lane0") == b"AAAABBBBCCCC"
    assert [(e["seq"], e["offset"]) for e in index(reopened, SID, "lane0")] == [(0, 0), (1, 4), (2, 8)]


def test_recovery_with_no_audio_file_at_all_drops_the_index(started):
    put(started, SID, "lane0", 0, T0, b"AAAA")
    (started.root / SID / "streams" / "lane0.webm").unlink()
    reopened = SessionStore(started.root)
    assert put(reopened, SID, "lane0", 0, T0, b"AAAA") is True
    assert webm(reopened, SID, "lane0") == b"AAAA"


# --- batch ids (retry dedupe) -------------------------------------------------------------


def test_resent_batch_is_not_appended_twice(started):
    batch = [{"type": "title", "t": T0 + 1, "title": "x"}]
    append(started, SID, batch, batch_id="b-1")
    before = (started.root / SID / "events.jsonl").read_bytes()
    append(started, SID, batch, batch_id="b-1")
    assert (started.root / SID / "events.jsonl").read_bytes() == before
    append(started, SID, batch, batch_id="b-2")  # a different id is a different batch
    assert len(events(started, SID)) == 3
    append(started, SID, batch)  # no id: never deduped
    assert len(events(started, SID)) == 4


def test_batch_ids_survive_a_restart_and_follow_the_alias(store):
    ended_session(store)
    append(store, SID2, [start_event(sid=SID2)], now_ms=END + 1000, batch_id="start-2")
    append(store, SID2, [{"type": "title", "t": T0, "title": "x"}], now_ms=END + 2000, batch_id="b-1")
    reopened = SessionStore(store.root)
    lines_before = len(events(reopened, SID))
    append(reopened, SID2, [{"type": "title", "t": T0, "title": "x"}], now_ms=END + 3000, batch_id="b-1")
    append(reopened, SID2, [start_event(sid=SID2)], now_ms=END + 3000, batch_id="start-2")
    assert len(events(reopened, SID)) == lines_before


def test_only_the_last_1000_batch_ids_are_kept(started):
    batch = [{"type": "title", "t": T0, "title": "x"}]
    for i in range(BATCH_IDS_KEPT + 5):
        append(started, SID, batch, batch_id=f"id{i}")
    count = len(events(started, SID))
    append(started, SID, batch, batch_id=f"id{BATCH_IDS_KEPT + 4}")  # recent: deduped
    assert len(events(started, SID)) == count
    append(started, SID, batch, batch_id="id0")  # forgotten: appended again
    assert len(events(started, SID)) == count + 1
    reopened = SessionStore(started.root)  # the file keeps the window across restarts too
    append(reopened, SID, batch, batch_id=f"id{BATCH_IDS_KEPT + 4}")
    assert len(events(reopened, SID)) == count + 1


def test_batch_id_must_be_a_plain_token(started):
    for bad in ("", "a b", "x\ny", "a" * 129, 5):
        with pytest.raises(ValueError):
            append(started, SID, [end_event(T0)], batch_id=bad)
    assert started.get(SID).state == "recording"


# --- corrupt files ------------------------------------------------------------------------


def test_corrupt_session_json_is_skipped_logged_and_left_alone(store, caplog):
    append(store, SID, [start_event(code="a")])
    append(store, SID2, [start_event(sid=SID2, code="b", started_at=T0 + 1000)])
    bad = store.root / SID / "session.json"
    for content in (b"", b'{"id": "meet-2026', b'["not", "a", "dict"]', b'{"id": "x"}'):
        bad.write_bytes(content)
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="pleed.store"):
            reopened = SessionStore(store.root)
            assert [s.id for s in reopened.list(10)] == [SID2]
            assert reopened.finished_candidates(NOW + 10_000_000) == [SID2]
        assert SID in caplog.text
        assert caplog.records[0].name == "pleed.store"
        assert bad.read_bytes() == content  # never rewritten
        with pytest.raises(CorruptSession):
            reopened.get(SID)
        with pytest.raises(CorruptSession):
            append(reopened, SID, [end_event(T0)])
        with pytest.raises(CorruptSession):
            put(reopened, SID, "lane0", 0, T0, b"x")
        assert bad.read_bytes() == content


def test_corrupt_session_is_not_a_rejoin_candidate(store):
    append(store, SID, [start_event()])
    (store.root / SID / "session.json").write_bytes(b"")
    reopened = SessionStore(store.root)
    assert resolve(reopened, SID2, "meet", "abc-defg-hij", now_ms=NOW + 60_000) == SID2


@pytest.mark.parametrize(
    "content",
    [b"", b'{"meet-20261203T101830-aaaa": {"canonical"', b"[1]", b'{"../x": {"canonical": "y", "join": 1}}',
     b'{"meet-20261203T101830-aaaa": {"canonical": "meet-20261203T101530-k3x7", "join": 0}}'],
)  # fmt: skip
def test_corrupt_aliases_are_renamed_never_overwritten(store, caplog, content):
    ended_session(store)
    alias_path = store.root / "aliases.json"
    alias_path.write_bytes(content)
    with caplog.at_level(logging.WARNING, logger="pleed.store"):
        reopened = SessionStore(store.root)
    assert "aliases.json" in caplog.text
    moved = list(store.root.glob("aliases.json.corrupt-*"))
    assert len(moved) == 1 and moved[0].read_bytes() == content
    assert not alias_path.exists()
    # the store works and writes a fresh file with the next alias
    assert resolve(reopened, SID2, "meet", "abc-defg-hij", now_ms=END + 1000) == SID
    assert json.loads(alias_path.read_text())[SID2]["canonical"] == SID
    assert moved[0].read_bytes() == content
    # a second corruption does not clobber the first backup
    alias_path.write_bytes(b"junk")
    SessionStore(store.root)
    assert len(list(store.root.glob("aliases.json.corrupt-*"))) == 2


# --- session_dir --------------------------------------------------------------------------


def test_session_dir_is_the_canonical_directory(started):
    assert started.session_dir(SID) == started.root / SID
    assert started.session_dir(SID).joinpath("session.json").is_file()


def test_session_dir_follows_a_rejoin_alias(started):
    append(started, SID, [end_event(T0)])
    assert resolve(started, SID2, "meet", "abc-defg-hij", now_ms=NOW + 1000) == SID
    assert started.session_dir(SID2) == started.root / SID


def test_session_dir_rejects_unknown_and_invalid_ids(started):
    with pytest.raises(UnknownSession):
        started.session_dir(SID2)
    with pytest.raises(ValueError):
        started.session_dir("../etc")


# --- a session that goes on by itself after the extension was reloaded (``continues``) -------


def test_continues_joins_at_once_without_looking_stalled(store):
    append(store, SID, [start_event()], now_ms=NOW)
    put(store, SID, "lane0", 0, T0 + 2000, b"A", now_ms=NOW + 2000)
    again = {**start_event(sid=SID2, started_at=T0 + 3000), "continues": SID}
    append(store, SID2, [again], now_ms=NOW + 3000)
    assert store.get(SID2).id == SID
    put(store, SID2, "lane0", 0, T0 + 5000, b"B", now_ms=NOW + 5000)
    assert (store.session_dir(SID) / "streams" / "lane0~1.webm").read_bytes() == b"B"


@pytest.mark.parametrize("claim", [SID3, "../../etc", ""])
def test_continues_of_an_unknown_session_is_ignored(store, claim):
    append(store, SID2, [{**start_event(sid=SID2), "continues": claim}])
    assert store.get(SID2).id == SID2


def test_continues_never_joins_another_call(store):
    append(store, SID, [start_event()], now_ms=NOW)
    other = {**start_event(sid=SID2, code="xyz-defg-hij", started_at=T0 + 1000), "continues": SID}
    append(store, SID2, [other], now_ms=NOW + 1000)
    assert store.get(SID2).id == SID2


def test_a_recording_that_died_can_be_resumed_until_it_is_closed_as_finished(store):
    append(store, SID, [start_event()], now_ms=NOW)
    put(store, SID, "lane0", 0, T0 + 2000, b"A", now_ms=NOW + 2000)
    late = (QUIET_NO_END_S - 60) * 1000
    append(store, SID2, [start_event(sid=SID2, started_at=T0 + late)], now_ms=NOW + late)
    assert store.get(SID2).id == SID
