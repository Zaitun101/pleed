"""Protocol v1: event parsing against the fixtures shared with the extension."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from pleed import PROTOCOL_VERSION as PACKAGE_PROTOCOL_VERSION
from pleed import protocol
from pleed.protocol import ProtocolMismatch, UnknownEvent, parse_event

FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "protocol"

EXPECTED_TYPES = [
    "session_start",
    "stream_added",
    "stream_added",
    "stream_added",
    "directory",
    "activity",
    "title",
    "raw",
    "consent",
    "stream_removed",
    "session_end",
]


def load(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_protocol_version_is_the_package_constant():
    assert protocol.PROTOCOL_VERSION is PACKAGE_PROTOCOL_VERSION
    assert protocol.PROTOCOL_VERSION == 1


def test_valid_fixture_parses():
    events = [parse_event(d) for d in load("valid_session.json")]
    assert [e.type for e in events] == EXPECTED_TYPES
    assert not any(isinstance(e, UnknownEvent) for e in events)


def test_recorder_fixture():
    start, directory, stream, end = [parse_event(d) for d in load("valid_recorder.json")]
    assert start.recording_role == "guest"
    assert start.recording_attempt == "badc0ffee0ddf00d1234567890abcdef"
    assert directory.entries[0].is_self
    assert stream.kind == "lane"
    assert end.reason == "user_stop"


def test_valid_fixture_fields_and_extras_kept():
    events = [parse_event(d) for d in load("valid_session.json")]
    start, _lane, participant, mic, directory, activity = events[:6]
    assert protocol.SESSION_ID_RE.fullmatch(start.session)
    assert participant.kind == "participant" and participant.participant == "p-alice"
    assert mic.participant is None
    assert directory.entries[0].name == "Alice"
    assert directory.entries[0].model_extra == {"avatar": "https://example.test/a.png"}
    assert directory.entries[1].is_self is True
    assert activity.changes[0].sources == ["1234567890"]


def test_mixed_lane_fixture_parses_and_keeps_the_spec():
    events = [parse_event(d) for d in load("valid_mixed_lanes.json")]
    assert not any(isinstance(e, UnknownEvent) for e in events)
    added = [e for e in events if e.type == "stream_added"]
    assert [e.mixed is not None for e in added] == [False, True, True]
    assert added[1].mixed.signal == "multi"
    assert (added[1].mixed.on_lag_ms, added[1].mixed.off_lag_ms) == (350, 1200)
    assert added[2].mixed.signal == "single"
    activity = next(e for e in events if e.type == "activity")
    assert activity.changes[0].sources == ["slot-1", "slot-2"]


@pytest.mark.parametrize(
    "mixed",
    [
        {"signal": "both", "on_lag_ms": 0, "off_lag_ms": 0},
        {"signal": "multi", "on_lag_ms": 10001, "off_lag_ms": 0},
        {"signal": "multi", "on_lag_ms": 0, "off_lag_ms": -1},
        {"signal": "multi", "on_lag_ms": 0},
    ],
)
def test_mixed_rejects_unknown_signal_and_lag_over_10s(mixed):
    event = {
        "type": "stream_added",
        "t": 1,
        "stream": "mix",
        "kind": "lane",
        "recorder_start": 2,
        "mixed": mixed,
    }
    with pytest.raises(ValidationError):
        parse_event(event)


def test_mixed_is_accepted_at_the_lag_limits_and_ignored_when_absent():
    base = {"type": "stream_added", "t": 1, "stream": "mix", "kind": "lane", "recorder_start": 2}
    ok = parse_event({**base, "mixed": {"signal": "multi", "on_lag_ms": 10000, "off_lag_ms": 0.5}})
    assert ok.mixed.on_lag_ms == 10000
    assert parse_event(base).mixed is None


@pytest.mark.parametrize(
    "name",
    sorted(p.name for p in FIXTURES.glob("invalid_*.json")),
)
def test_invalid_fixtures_rejected(name):
    expected = ProtocolMismatch if name == "invalid_protocol_2.json" else ValidationError
    with pytest.raises(expected):
        parse_event(load(name))


def test_invalid_fixture_set_covers_the_required_cases():
    names = {p.name for p in FIXTURES.glob("invalid_*.json")}
    assert {
        "invalid_missing_t.json",
        "invalid_bad_session_id.json",
        "invalid_kind_video.json",
        "invalid_protocol_2.json",
    } <= names


def test_protocol_mismatch_carries_versions():
    with pytest.raises(ProtocolMismatch) as info:
        parse_event(load("invalid_protocol_2.json"))
    assert info.value.got == 2
    assert info.value.expected == 1
    assert isinstance(info.value, ValueError)


def test_unknown_event_type_kept_as_raw_unknown():
    event = parse_event({"type": "future_thing", "t": 5, "payload": {"a": 1}})
    assert isinstance(event, UnknownEvent)
    assert event.type == "future_thing"
    assert event.model_dump()["payload"] == {"a": 1}
    assert event.model_dump()["t"] == 5


def test_extra_fields_on_known_events_are_kept():
    event = parse_event({"type": "title", "t": 1, "title": "x", "new_field": [1, 2]})
    assert event.model_dump()["new_field"] == [1, 2]


@pytest.mark.parametrize("bad", [{"t": 1}, {"type": ["title"]}, {"type": 3}, "title", None])
def test_event_without_valid_type_rejected(bad):
    with pytest.raises(ValidationError):
        parse_event(bad)


@pytest.mark.parametrize(
    "sid, ok",
    [
        ("meet-20261203T101530-k3x7", True),
        ("zoom-20261203T101530-aaaa", True),
        ("meet-20261203T101530-K3X7", False),
        ("meet-20261203T101530-k3x1", False),  # 1 is not base32
        ("meet-20261203T101530-k3x", False),
        ("meet-20261203T101530-k3x7a", False),
        ("meet-20261203-k3x7", False),
        ("-20261203T101530-k3x7", False),
        ("meet-20261203T101530-k3x7\n", False),
        ("../meet-20261203T101530-k3x7", False),
        ("meet-\u0662\u0660\u0662\u0666\u0661\u0662\u0660\u0663T101530-k3x7", False),  # Arabic-Indic digits
    ],
)
def test_session_id_regex(sid, ok):
    assert bool(protocol.SESSION_ID_RE.fullmatch(sid)) is ok


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf"), -1, -0.5])
def test_millis_rejects_non_finite_and_negative(bad):
    with pytest.raises(ValidationError):
        parse_event({"type": "title", "t": bad, "title": "x"})


def test_millis_rejects_non_finite_from_json_literals():
    for literal in ("NaN", "Infinity", "-1"):
        d = json.loads(f'{{"type": "title", "t": {literal}, "title": "x"}}')
        with pytest.raises(ValidationError):
            parse_event(d)


@pytest.mark.parametrize("good", [0, 1796292930000, 1.5])
def test_millis_accepts_finite_non_negative(good):
    assert parse_event({"type": "title", "t": good, "title": "x"}).t == good


@pytest.mark.parametrize(
    "name, ok",
    [
        ("s0", True),
        ("lane0", True),
        ("a" * 32, True),
        ("p_1", True),
        ("a" * 33, False),
        ("Lane0", False),
        ("0lane", False),
        ("lane0~1", False),  # `~k` is internal to the store
        ("p-alice", False),
        ("lane0\n", False),
        ("", False),
    ],
)
def test_stream_name_pattern(name, ok):
    assert bool(protocol.STREAM_RE.fullmatch(name)) is ok
    event = {"type": "stream_removed", "t": 1, "stream": name}
    if ok:
        assert parse_event(event).stream == name
    else:
        with pytest.raises(ValidationError):
            parse_event(event)


def test_stream_fields_use_the_pattern_everywhere():
    bad = "Lane0"
    for event in (
        {"type": "stream_added", "t": 1, "stream": bad, "kind": "lane", "recorder_start": 1},
        {"type": "activity", "t": 1, "changes": [{"stream": bad, "sources": []}]},
    ):
        with pytest.raises(ValidationError):
            parse_event(event)


def test_title_meeting_code_is_optional_and_typed():
    plain = parse_event({"type": "title", "t": 1, "title": "x"})
    assert plain.meeting_code is None
    coded = parse_event({"type": "title", "t": 1, "title": "x", "meeting_code": "abc-defg-hij"})
    assert coded.meeting_code == "abc-defg-hij"
    with pytest.raises(ValidationError):
        parse_event({"type": "title", "t": 1, "title": "x", "meeting_code": 5})
