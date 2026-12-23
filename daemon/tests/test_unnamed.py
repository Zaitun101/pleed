"""Speech the platform names nobody for: kept, counted, warned about; silence and noise give no text."""

from __future__ import annotations

import json
from collections.abc import Iterator

import numpy as np
import pytest
from synth import RATE, SID, T0, SynthStream, build_session, speech_frames, write_stream
from test_run import ANNA, BORIS, ME, activity, settings
from typer.testing import CliRunner

from pleed import config
from pleed.cli import app
from pleed.outputs.markdown import warning_lines
from pleed.pipeline.run import process
from pleed.pipeline.timeline import build
from pleed.store import SessionStore

DURATION = 20.0


def noise(duration_s: float, level: float) -> Iterator[np.ndarray]:
    rng = np.random.default_rng(7)
    for _ in range(int(duration_s)):
        yield (rng.normal(0, level, RATE).clip(-1, 1) * 32767).astype(np.int16)


def lane_session(tmp_path, frames, *, named=((6_600, 10_400, "A"),), end=True):
    lane = SynthStream("lane0", "lane", DURATION)
    events = [lane.added_event(), {"type": "directory", "t": T0, "entries": [ME, ANNA, BORIS]}]
    for w0, w1, source in named:
        events += activity("lane0", w0, w1, source)
    if end:
        events.append({"type": "session_end", "t": T0 + int(DURATION * 1000), "reason": "left"})
    store = SessionStore()
    d = build_session(store, [], events, workdir=tmp_path)
    write_stream(store, SID, lane, tmp_path, frames=frames)
    return d


def test_speech_nobody_is_named_for_is_kept_and_lowers_the_coverage(tmp_path):
    d = lane_session(tmp_path, speech_frames(DURATION, [7.0, 14.0]))  # Anna, then somebody unknown
    t = process(d, settings(language="ru"))
    assert [s.speaker_id for s in t.segments] == ["anna", "unattributed"]
    assert {s.id: s.name for s in t.speakers}["unattributed"] == "Не определён"
    assert abs(t.segments[1].start_ms - 14_000) < 400
    assert t.coverage == pytest.approx(0.5, abs=0.06)
    assert t.stats["unattributed_s"] == pytest.approx(3.0, abs=0.5)


def test_a_lane_without_any_signal_is_all_unattributed(tmp_path):
    t = process(lane_session(tmp_path, speech_frames(DURATION, [3.0]), named=()), settings())
    assert [s.name for s in t.speakers] == ["Unattributed"]
    assert t.coverage == 0.0


@pytest.mark.parametrize("level", [0.0, 0.003, 0.05])
def test_silence_and_noise_give_no_phantom_text(tmp_path, level):
    t = process(lane_session(tmp_path, noise(DURATION, level), named=()), settings())
    assert t.segments == [] and "unattributed_s" not in t.stats
    assert warning_lines(t) == []


def test_the_edge_of_a_named_turn_is_counted_but_not_a_line_of_its_own(tmp_path):
    # the name goes off about 0.6 s before Anna's last word is over
    d = lane_session(tmp_path, speech_frames(DURATION, [7.0]), named=((6_600, 9_200, "A"),))
    t = process(d, settings())
    assert [s.speaker_id for s in t.segments] == ["anna"]
    assert 0 < t.stats["unattributed_dropped_s"] < 1.0
    assert 0.6 < t.coverage < 1.0


def test_a_recording_that_never_ended_says_where_it_broke_off(tmp_path):
    d = lane_session(tmp_path, speech_frames(DURATION, [7.0]), end=False)
    meta = json.loads((d / "session.json").read_text(encoding="utf-8"))
    (d / "session.json").write_text(json.dumps({**meta, "incomplete": True}), encoding="utf-8")
    t = process(d, settings(language="ru"))
    assert t.incomplete
    assert warning_lines(t) == ["Внимание: запись оборвалась на 00:00:20, разговор мог продолжаться дальше"]


def _joins(first_end: list[dict], second_start: int) -> list[dict]:
    lane = {"type": "stream_added", "stream": "lane0", "kind": "lane"}
    return [
        {**lane, "t": T0, "recorder_start": T0},
        {"type": "activity", "t": T0 + 60_000, "changes": [{"stream": "lane0", "sources": []}]},
        *first_end,
        {**lane, "t": T0 + second_start, "recorder_start": T0 + second_start, "join": 1},
        {"type": "session_end", "t": T0 + second_start + 60_000, "reason": "left", "join": 1},
    ]


def test_a_hole_between_two_joins_is_a_gap_unless_the_first_was_ended():
    assert build(_joins([], 300_000)).gaps == [(T0 + 60_000, T0 + 300_000)]
    assert build(_joins([], 62_000)).gaps == []  # a page reload
    ended = {"type": "session_end", "t": T0 + 60_000, "reason": "left"}
    assert build(_joins([ended], 300_000)).gaps == []


def test_rebuild_writes_elsewhere_and_leaves_the_session_alone(tmp_path):
    d = lane_session(tmp_path, speech_frames(DURATION, [7.0, 14.0]))
    SessionStore().set_state(SID, "done")
    configured = settings(language="ru").model_dump()
    configured["outputs"] = [{"type": "markdown", "dir": str(tmp_path / "own")}]
    configured["hooks"] = {"run": ["false"]}
    config.save(config.Settings.model_validate(configured))

    def snapshot():
        return {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in d.rglob("*") if p.is_file()}

    before = snapshot()
    out = tmp_path / "rebuilt"
    for _ in range(2):  # again: the same file, not a second one
        result = CliRunner().invoke(app, ["rebuild", "--all", "--out", str(out), "--json"])
        assert result.exit_code == 0, result.output
    (row,) = json.loads(result.stdout)
    (written,) = out.glob("*.md")
    assert row["outputs"] == [str(written)] and 0.4 < row["coverage"] < 0.6
    assert "**Не определён**" in written.read_text(encoding="utf-8")
    assert snapshot() == before
    assert not (tmp_path / "own").exists()


def test_rebuild_needs_sessions_or_all(tmp_path):
    assert CliRunner().invoke(app, ["rebuild", "--out", str(tmp_path)]).exit_code != 0
