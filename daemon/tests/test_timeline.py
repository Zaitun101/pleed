"""Speaker timeline: activity intervals, source mapping, mic and participant streams, rejoin."""

from __future__ import annotations

from synth import NOW, T0, SynthStream, Tone, build_session, start_event, write_stream

from pleed.pipeline import timeline
from pleed.pipeline.decode import open_stream
from pleed.pipeline.timeline import PAD_MS, build
from pleed.protocol import parse_event
from pleed.store import SessionStore


def added(stream="lane0", kind="lane", t=0, **kw):
    return {"type": "stream_added", "t": t, "stream": stream, "kind": kind, "recorder_start": t, **kw}


def activity(t, stream="lane0", sources=()):
    return {"type": "activity", "t": t, "changes": [{"stream": stream, "sources": list(sources)}]}


def directory(t=0, *entries):
    return {"type": "directory", "t": t, "entries": list(entries)}


def end(t, reason="left"):
    return {"type": "session_end", "t": t, "reason": reason}


ANNA = {"participant": "anna", "name": "Anna", "sources": ["A"]}
BORIS = {"participant": "boris", "name": "Boris", "sources": ["B"]}


def test_csrc_switch_on_one_lane():
    tl = build(
        [
            added(),
            directory(0, ANNA, BORIS),
            activity(0, sources=["A"]),
            activity(5000, sources=["B"]),
            activity(8000, sources=[]),
            end(9000),
        ]
    )
    assert tl.intervals["anna"] == [("lane0", -PAD_MS, 5000 + PAD_MS)]
    assert tl.intervals["boris"] == [("lane0", 5000 - PAD_MS, 8000 + PAD_MS)]
    assert tl.participants["anna"].name == "Anna"
    assert tl.participants["anna"].attribution == "signal"
    assert not tl.participants["anna"].is_self


def test_helper_source_ignored_when_mapped_present():
    tl = build([added(), directory(0, ANNA), activity(1000, sources=["42", "A"]), activity(3000), end(4000)])
    assert set(tl.intervals) == {"anna"}
    assert tl.intervals["anna"] == [("lane0", 1000 - PAD_MS, 3000 + PAD_MS)]


def test_helper_alone_is_its_own_unresolved_speaker():
    tl = build([added(), directory(0, ANNA), activity(1000, sources=["42"]), activity(2000), end(3000)])
    assert set(tl.intervals) == {"src:42"}


def test_mapped_source_arriving_later_replaces_the_helper():
    tl = build(
        [
            added(),
            directory(0, ANNA),
            activity(1000, sources=["42"]),
            activity(2000, sources=["42", "A"]),
            activity(4000),
            end(5000),
        ]
    )
    assert tl.intervals["src:42"] == [("lane0", 1000 - PAD_MS, 2000 + PAD_MS)]
    assert tl.intervals["anna"] == [("lane0", 2000 - PAD_MS, 4000 + PAD_MS)]


def test_newest_arrival_closes_the_previous_one():
    tl = build(
        [
            added(),
            directory(0, ANNA, BORIS),
            activity(1000, sources=["A"]),
            activity(2000, sources=["A", "B"]),  # B arrives while A is still listed
            activity(3000, sources=["B"]),
            end(4000),
        ]
    )
    assert tl.intervals["anna"] == [("lane0", 1000 - PAD_MS, 2000 + PAD_MS)]
    assert tl.intervals["boris"] == [("lane0", 2000 - PAD_MS, 4000 + PAD_MS)]


def test_repeated_activity_does_not_flip_between_sources():
    tl = build(
        [
            added(),
            directory(0, ANNA, BORIS),
            activity(1000, sources=["A", "B"]),
            activity(2000, sources=["A", "B"]),
            activity(3000, sources=["A", "B"]),
            end(4000),
        ]
    )
    assert sum(len(v) for v in tl.intervals.values()) == 1


def test_unmapped_source_unresolved():
    tl = build([added(), activity(1000, sources=["777"]), activity(2000), end(3000)])
    assert "src:777" in tl.participants
    p = tl.participants["src:777"]
    assert (p.name, p.is_self, p.attribution) == (None, False, "unresolved")
    assert tl.intervals["src:777"] == [("lane0", 1000 - PAD_MS, 2000 + PAD_MS)]


def test_open_interval_closes_at_session_end():
    tl = build([added(), directory(0, ANNA), activity(1000, sources=["A"]), end(7000)])
    assert tl.intervals["anna"] == [("lane0", 1000 - PAD_MS, 7000 + PAD_MS)]
    assert tl.end_ms == 7000


def test_a_spurious_early_end_with_data_after_it_does_not_cut_the_call():
    """A `session_end page_closed` mid-call (the browser misread a navigation) and no later end (the
    tab was then closed without one): the call goes on to its last data, not to the spurious end."""
    tl = build(
        [
            added(),
            directory(0, ANNA),
            activity(1000, sources=["A"]),
            end(3000, "page_closed"),
            activity(6000, sources=["A"]),
            {"type": "title", "t": 9000, "title": "x"},
        ],
        stream_end_ms={"lane0": 9500.0},
    )
    assert tl.end_ms == 9500.0
    assert tl.intervals["anna"][-1][2] == 9500.0 + PAD_MS
    # A late delivery of older events (before the end) changes nothing.
    late = build([added(), directory(0, ANNA), activity(1000, sources=["A"]), end(7000), activity(2000)])
    assert late.end_ms == 7000


def test_open_interval_without_session_end_closes_at_last_event():
    tl = build(
        [
            added(),
            directory(0, ANNA),
            activity(1000, sources=["A"]),
            {"type": "title", "t": 6000, "title": "x"},
        ]
    )
    assert tl.intervals["anna"] == [("lane0", 1000 - PAD_MS, 6000 + PAD_MS)]


def test_stream_removed_closes_its_lane():
    tl = build(
        [
            added(),
            added("lane1", t=0),
            directory(0, ANNA, BORIS),
            activity(1000, "lane0", ["A"]),
            activity(1000, "lane1", ["B"]),
            {"type": "stream_removed", "t": 3000, "stream": "lane0"},
            end(9000),
        ]
    )
    assert tl.intervals["anna"] == [("lane0", 1000 - PAD_MS, 3000 + PAD_MS)]
    assert tl.intervals["boris"] == [("lane1", 1000 - PAD_MS, 9000 + PAD_MS)]


def test_directory_is_an_upsert_and_may_arrive_after_the_activity():
    tl = build(
        [
            added(),
            activity(1000, sources=["A"]),
            activity(2000),
            directory(2500, {"participant": "anna", "sources": ["A"]}),
            directory(3000, {"participant": "anna", "name": "Anna"}),
            end(4000),
        ]
    )
    assert tl.participants["anna"].name == "Anna"
    assert "anna" in tl.intervals
    assert "src:A" not in tl.participants


def test_mic_is_self():
    tl = build(
        [
            added("mic0", "mic", t=1000),
            directory(1000, {"participant": "me", "name": "Zed", "is_self": True}),
            end(11_000),
        ]
    )
    assert tl.self_id == "me"
    assert tl.intervals["me"] == [("mic0", 1000, 11_000)]
    assert tl.participants["me"].is_self
    assert tl.participants["me"].attribution == "stream"
    assert tl.participants["me"].name == "Zed"


def test_mic_without_directory_gets_a_fallback_self():
    tl = build([added("mic0", "mic", t=0), end(5000)])
    assert tl.self_id == "self"
    assert tl.participants["self"].is_self
    assert tl.intervals["self"] == [("mic0", 0, 5000)]


def test_self_in_directory_without_a_mic_stream():
    tl = build([directory(0, {"participant": "me", "is_self": True}), end(10)])
    assert tl.self_id == "me"
    assert tl.participants["me"].attribution == "unresolved"
    assert tl.intervals == {}


def test_participant_stream_belongs_to_that_participant():
    tl = build(
        [
            added("p1", "participant", t=500, participant="boris"),
            activity(1000, "p1", ["B"]),  # activity on a participant stream does not split it
            directory(0, BORIS),
            end(6500),
        ]
    )
    assert tl.intervals == {"boris": [("p1", 500, 6500)]}
    assert tl.participants["boris"].attribution == "stream"
    assert tl.participants["boris"].name == "Boris"


def test_stream_attribution_beats_signal_for_the_same_participant():
    tl = build(
        [
            added("lane0"),
            added("p1", "participant", participant="anna"),
            directory(0, ANNA),
            activity(1000, "lane0", ["A"]),
            end(5000),
        ]
    )
    assert tl.participants["anna"].attribution == "stream"
    assert {iv[0] for iv in tl.intervals["anna"]} == {"lane0", "p1"}


def test_stream_end_extends_a_whole_stream_but_not_a_lane():
    tl = build(
        [added("mic0", "mic"), added(), directory(0, ANNA), activity(1000, sources=["A"]), end(5000)],
        stream_end_ms={"mic0": 6500.0, "lane0": 9999.0},
    )
    assert tl.intervals["self"] == [("mic0", 0, 6500.0)]
    assert tl.intervals["anna"] == [("lane0", 1000 - PAD_MS, 5000 + PAD_MS)]


def test_events_may_be_models_and_arrive_unordered():
    raw = [
        end(4000),
        activity(2000),
        activity(1000, sources=["A"]),
        directory(0, ANNA),
        added(),
        {"type": "some_future_event", "t": 1},
    ]
    models = [parse_event(e) for e in raw]
    assert build(models).intervals == build(raw).intervals == {"anna": [("lane0", 750, 2250)]}


def test_rejoin_events_map_to_tilde_streams():
    tl = build(
        [
            added(t=0),
            directory(0, ANNA),
            activity(1000, sources=["A"]),
            end(3000),
            # second join: same client stream names, new source ids, own directory
            {**added(t=10_000), "join": 1},
            {**directory(10_000, {"participant": "anna", "name": "Anna", "sources": ["A2"]}), "join": 1},
            {**activity(11_000, sources=["A2"]), "join": 1},
            {**activity(12_000), "join": 1},
            {**end(13_000), "join": 1},
        ]
    )
    assert tl.intervals["anna"] == [
        ("lane0", 1000 - PAD_MS, 3000 + PAD_MS),
        ("lane0~1", 11_000 - PAD_MS, 12_000 + PAD_MS),
    ]
    assert set(tl.streams) == {"lane0", "lane0~1"}
    assert tl.streams["lane0~1"].join == 1


def test_rejoin_mappings_do_not_leak_between_joins():
    """Source 'A' of join 0 means Anna; the same string in join 1 is not mapped there."""
    tl = build(
        [
            added(),
            directory(0, ANNA),
            end(3000),
            {**added(t=10_000), "join": 1},
            {**activity(11_000, sources=["A"]), "join": 1},
            {**end(13_000), "join": 1},
        ]
    )
    assert tl.intervals == {"src:A": [("lane0~1", 11_000 - PAD_MS, 13_000 + PAD_MS)]}


def test_rejoin_open_interval_closes_at_its_own_join_end():
    tl = build(
        [
            added(),
            directory(0, ANNA),
            activity(1000, sources=["A"]),
            end(3000),  # join 0 ends while Anna is still audible
            {**added(t=10_000), "join": 1},
            {**end(13_000), "join": 1},
        ]
    )
    assert tl.intervals["anna"] == [("lane0", 1000 - PAD_MS, 3000 + PAD_MS)]


def test_rejoined_session_from_the_store(tmp_path):
    """End to end with the real store layout: events tagged by the store, streams stored as ~k."""
    store = SessionStore()
    first = SynthStream("lane0", "lane", 6.0, [Tone(centre_s=2.0)])
    d = build_session(
        store,
        [first],
        [
            {
                "type": "directory",
                "t": T0,
                "entries": [{"participant": "anna", "name": "Anna", "sources": ["A"]}],
            },
            activity(T0 + 1000, "lane0", ["A"]),
            activity(T0 + 3000, "lane0", []),
        ],
        workdir=tmp_path,
    )
    sid2 = "meet-20261203T101830-aaaa"
    second = SynthStream("lane0", "lane", 6.0, [Tone(centre_s=3.0)], recorder_start=T0 + 60_000)
    store.append_events(
        sid2,
        [
            start_event(sid2, started_at=T0 + 60_000),
            second.added_event(),
            {
                "type": "directory",
                "t": T0 + 60_000,
                "entries": [{"participant": "anna", "sources": ["A9"]}],
            },
            activity(T0 + 62_000, "lane0", ["A9"]),
            activity(T0 + 64_000, "lane0", []),
        ],
        now_ms=NOW + 30_000,
    )
    write_stream(store, sid2, second, tmp_path)

    tl = build(timeline.load_events(d))
    assert tl.intervals["anna"] == [
        ("lane0", T0 + 1000 - PAD_MS, T0 + 3000 + PAD_MS),
        ("lane0~1", T0 + 62_000 - PAD_MS, T0 + 64_000 + PAD_MS),
    ]
    for stream, w0, w1 in tl.intervals["anna"]:
        info = tl.streams[stream]
        audio = open_stream(d, stream, start_ms=info.recorder_start)
        assert audio.cut(w0, w1).max() > 0.3  # the tone of that join lies inside its interval


def test_mic_without_a_self_entry_belongs_to_a_synthetic_self_participant():
    tl = build([added("mic0", "mic"), directory(0, ANNA), end(5000)])
    assert tl.self_id == "self"
    assert tl.participants["self"].is_self and tl.participants["self"].attribution == "stream"
    assert tl.intervals["self"] == [("mic0", 0, 5000)]


# ---- mixed lanes (Telemost server mix, Zoom WASM mix) ----

MULTI = {"signal": "multi", "on_lag_ms": 0, "off_lag_ms": 0}
ME = {"participant": "me", "name": "Zed", "is_self": True, "sources": ["S"]}


def anna_once(*sources):
    """A zero-lag multi lane where ``sources`` are audible from 1000 to 3000, session end 5000."""
    return [
        added(mixed=MULTI),
        directory(0, ANNA),
        activity(1000, sources=sources),
        activity(3000),
        end(5000),
    ]


def test_mixed_lane_overlap_becomes_an_overlap_participant():
    raw = [
        added(mixed=MULTI),
        directory(0, ANNA, BORIS),
        activity(1000, sources=["A"]),
        activity(3000, sources=["A", "B"]),
        activity(6000, sources=["A"]),
        activity(8000),
        end(10_000),
    ]
    tl = build(raw)
    assert tl.intervals["anna"] == [("lane0", 750, 3000), ("lane0", 6000, 8250)]
    assert tl.intervals["overlap:anna+boris"] == [("lane0", 3000, 6000)]
    assert "boris" not in tl.intervals
    p = tl.participants["overlap:anna+boris"]
    assert (p.members, p.attribution, p.name, p.is_self) == (("anna", "boris"), "overlap", None, False)
    assert tl.participants["anna"].members == ()
    assert build([parse_event(e) for e in raw]).intervals == tl.intervals


def test_overlap_members_are_participants_even_without_their_own_interval():
    tl = build(
        [
            added(mixed=MULTI),
            directory(0, ANNA),
            activity(1000, sources=["A", "42"]),
            activity(3000),
            end(5000),
        ]
    )
    assert set(tl.intervals) == {"overlap:anna+src:42", "unattributed"}
    assert (tl.participants["anna"].name, tl.participants["anna"].attribution) == ("Anna", "mixed")
    assert (tl.participants["src:42"].name, tl.participants["src:42"].attribution) == (None, "unresolved")


def test_mixed_lane_single_source_is_attributed_mixed():
    tl = build(anna_once("A"))
    assert tl.intervals["anna"] == [("lane0", 750, 3250)]
    assert (tl.participants["anna"].attribution, tl.participants["anna"].name) == ("mixed", "Anna")


def test_mixed_lane_gap_is_unattributed():
    tl = build(anna_once("A"))
    assert tl.intervals[timeline.UNATTRIBUTED_ID] == [("lane0", 0, 750), ("lane0", 3250, 5000)]
    p = tl.participants[timeline.UNATTRIBUTED_ID]
    assert (p.attribution, p.name, p.members) == ("unresolved", None, ())


def test_mixed_lane_without_any_activity_is_all_unattributed():
    tl = build([added(t=2000, mixed=MULTI), end(5000)])
    assert tl.intervals == {timeline.UNATTRIBUTED_ID: [("lane0", 2000, 5000)]}


def test_unmapped_source_on_a_mixed_lane_stays_its_own_speaker():
    tl = build(anna_once("A", "42"))
    pid = f"{timeline.OVERLAP_PREFIX}anna+src:42"
    assert tl.intervals[pid] == [("lane0", 750, 3250)]
    assert tl.participants[pid].members == ("anna", "src:42")
    assert "anna" not in tl.intervals  # no helper filtering on a mixed lane

    alone = build([added(mixed=MULTI), activity(1000, sources=["42"]), activity(3000), end(5000)])
    assert alone.intervals["src:42"] == [("lane0", 750, 3250)]
    assert alone.participants["src:42"].attribution == "unresolved"


def test_self_source_on_a_mixed_lane_is_never_the_speaker():
    tl = build(
        [
            added("mic0", "mic"),
            added(mixed=MULTI),
            directory(0, ME, ANNA),
            activity(1000, sources=["S"]),
            activity(3000, sources=["S", "A"]),
            activity(5000),
            end(8000),
        ]
    )
    assert tl.intervals["me"] == [("mic0", 0, 8000)]
    # Self's speech is silence on the mix: Anna's onset is padded into it, the rest is unattributed.
    assert tl.intervals["anna"] == [("lane0", 2750, 5250)]
    assert tl.intervals[timeline.UNATTRIBUTED_ID] == [("lane0", 0, 2750), ("lane0", 5250, 8000)]
    assert tl.participants["me"].attribution == "stream"
    assert not any(pid.startswith(timeline.OVERLAP_PREFIX) for pid in tl.intervals)


def test_telemost_self_whose_source_is_its_own_id_is_silence_on_the_mix():
    """Telemost: self's entry carries ``sources: [<own id>]``; a VAD slot with our id names nobody."""
    me = {"participant": "p-self", "name": "Zed", "is_self": True, "sources": ["p-self"]}
    anna = {"participant": "p-anna", "name": "Anna", "sources": ["p-anna"]}
    tl = build(
        [
            added(mixed=MULTI),
            directory(0, me, anna),
            activity(1000, sources=["p-anna"]),
            activity(2000, sources=["p-anna", "p-self"]),
            activity(3000, sources=["p-self"]),
            activity(4000),
            end(6000),
        ]
    )
    assert tl.intervals["p-anna"] == [("lane0", 750, 3250)]
    assert not any(pid.startswith(timeline.OVERLAP_PREFIX) or pid.startswith("src:") for pid in tl.intervals)


def test_two_sources_of_one_person_on_a_mixed_lane_are_one_speaker():
    anna2 = {"participant": "anna", "name": "Anna", "sources": ["A", "A2"]}
    tl = build(
        [
            added(mixed=MULTI),
            directory(0, anna2),
            activity(1000, sources=["A"]),
            activity(2000, sources=["A", "A2"]),
            activity(3000),
            end(5000),
        ]
    )
    assert tl.intervals["anna"] == [("lane0", 750, 3250)]
    assert tl.participants["anna"].attribution == "mixed"


def test_speech_running_when_a_mixed_lane_is_removed_keeps_its_last_second():
    tl = build(
        [
            added(mixed={"signal": "multi", "on_lag_ms": 350, "off_lag_ms": 1200}),
            directory(0, ANNA),
            activity(1000, sources=["A"]),
            {"type": "stream_removed", "t": 5000, "stream": "lane0"},
            end(9000),
        ]
    )
    assert tl.intervals["anna"] == [("lane0", 400, 5000)]
    assert tl.intervals[timeline.UNATTRIBUTED_ID] == [("lane0", 0, 400)]  # the lane ends at its removal


def test_telemost_mix_handover_keeps_the_same_speaker_to_both_recording_boundaries():
    mixed = {"signal": "multi", "on_lag_ms": 350, "off_lag_ms": 1200}
    tl = build(
        [
            added(mixed=mixed),
            directory(0, ANNA),
            activity(1000, sources=["A"]),
            {"type": "stream_removed", "t": 5000, "stream": "lane0"},
            activity(5000, stream="lane1", sources=["A"]),
            added("lane1", t=5060, mixed=mixed),
            end(9000),
        ]
    )
    assert tl.intervals["anna"] == [("lane0", 400, 5000), ("lane1", 5060, 9000)]
    assert tl.intervals[timeline.UNATTRIBUTED_ID] == [("lane0", 0, 400)]


def test_single_signal_mixed_lane_switches_speakers():
    tl = build(
        [
            added(mixed={"signal": "single", "on_lag_ms": 800, "off_lag_ms": 700}),
            directory(0, ANNA, BORIS),
            activity(1000, sources=["A"]),
            activity(6000, sources=["B"]),
            activity(12_000),
            end(20_000),
        ]
    )
    assert tl.intervals["anna"] == [("lane0", 100, 5200)]
    assert tl.intervals["boris"] == [("lane0", 5200, 11_550)]


def test_a_lane_without_mixed_keeps_the_single_speaker_rule():
    """Next to a mixed lane, a plain (Meet) lane still gives the overlap to the newest arrival."""
    tl = build(
        [
            added(),
            added("mix", mixed=MULTI),
            directory(0, ANNA, BORIS),
            activity(1000, sources=["A"]),
            activity(2000, sources=["A", "B"]),
            activity(3000, sources=["B"]),
            end(4000),
        ]
    )
    assert tl.intervals["anna"] == [("lane0", 1000 - PAD_MS, 2000 + PAD_MS)]
    assert tl.intervals["boris"] == [("lane0", 2000 - PAD_MS, 4000 + PAD_MS)]
    assert tl.participants["anna"].attribution == "signal"


def test_invalid_mixed_spec_falls_back_to_the_plain_lane_rule():
    tl = build(
        [
            added(mixed={"signal": "both", "on_lag_ms": 0, "off_lag_ms": 0}),
            directory(0, ANNA),
            activity(1000, sources=["A"]),
            activity(3000),
            end(5000),
        ]
    )
    assert tl.streams["lane0"].mixed is None
    assert tl.intervals == {"anna": [("lane0", 1000 - PAD_MS, 3000 + PAD_MS)]}


def test_mixed_warnings_name_the_case(caplog):
    bad = {"signal": "multi", "on_lag_ms": -1, "off_lag_ms": 0}
    tl = build([added(mixed=bad), added("mic0", "mic", mixed=MULTI), end(1000)])
    assert tl.streams["lane0"].mixed is None and tl.streams["mic0"].mixed is None
    text = caplog.text
    assert "lane0: unusable mixed spec, treated as a plain lane" in text
    assert "mic0: mixed is only for lanes, ignored on a mic stream" in text
