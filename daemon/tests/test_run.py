"""The pipeline end to end on synthetic sessions (real decode and VAD, scripted engine)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from synth import NOW, SID, T0, SynthStream, build_session, speech_frames, write_stream

from pleed import config, engines
from pleed.config import Settings
from pleed.engines import AllEnginesFailed, NoEngineAvailable
from pleed.engines.fake import FakeEngine
from pleed.model import RefineInfo, Transcript
from pleed.outputs import OutputError
from pleed.pipeline import decode
from pleed.pipeline import run as run_module
from pleed.pipeline.run import process
from pleed.store import SessionStore

DURATION = 20.0
ME = {"participant": "me", "name": "Alex", "is_self": True}
ANNA = {"participant": "anna", "name": "Anna", "sources": ["A"]}
BORIS = {"participant": "boris", "name": "Boris", "sources": ["B"]}


def settings(*, language="en", own_name="", engines_=("fake",), script=None) -> Settings:
    options = {"fake": {"script": script}} if script is not None else {}
    return Settings.model_validate(
        {
            "general": {"language": language, "own_name": own_name},
            "transcription": {"engines": list(engines_), "options": options},
        }
    )


def activity(stream, w0, w1, source):
    return [
        {"type": "activity", "t": T0 + w0, "changes": [{"stream": stream, "sources": [source]}]},
        {"type": "activity", "t": T0 + w1, "changes": [{"stream": stream, "sources": []}]},
    ]


def make_session(
    tmp_path: Path,
    *,
    entries=(ME, ANNA, BORIS),
    lane0_source="A",
    lane1_source="B",
    mic_gain=1.0,
    mic_starts=(1.0,),
) -> Path:
    """Self on the mic (speaks at 1 s), lane0 speaker at 7 s, lane1 speaker at 13 s (3 s each)."""
    streams = [
        SynthStream("mic0", "mic", DURATION),
        SynthStream("lane0", "lane", DURATION),
        SynthStream("lane1", "lane", DURATION),
    ]
    events = [
        *(spec.added_event() for spec in streams),
        {"type": "directory", "t": T0, "entries": list(entries)},
        *activity("lane0", 6_600, 10_400, lane0_source),
        *activity("lane1", 12_600, 16_400, lane1_source),
        {"type": "session_end", "t": T0 + int(DURATION * 1000), "reason": "left"},
    ]
    store = SessionStore()
    d = build_session(store, [], events, workdir=tmp_path)
    frames = {
        "mic0": speech_frames(DURATION, mic_starts, gain=mic_gain),
        "lane0": speech_frames(DURATION, [7.0]),
        "lane1": speech_frames(DURATION, [13.0]),
    }
    for spec in streams:
        write_stream(store, SID, spec, tmp_path, frames=frames[spec.name])
    return d


@pytest.fixture
def session(tmp_path):
    return make_session(tmp_path)


def test_run_end_to_end_with_fake_engine(session):
    t = process(session, settings())
    assert t.engine == "fake" and not t.incomplete
    assert [s.name for s in t.speakers] == ["Alex", "Anna", "Boris"]  # order of first speech
    assert [s.id for s in t.speakers] == ["me", "anna", "boris"]
    assert [s.attribution for s in t.speakers] == ["stream", "signal", "signal"]
    assert [s.is_self for s in t.speakers] == [True, False, False]
    assert [seg.speaker_id for seg in t.segments] == ["me", "anna", "boris"]
    starts = [seg.start_ms for seg in t.segments]
    assert starts == sorted(starts)
    for seg, expected in zip(t.segments, (1000, 7000, 13000), strict=True):
        assert abs(seg.start_ms - expected) < 400
        assert 2500 < seg.end_ms - seg.start_ms < 3600
        assert seg.text.startswith("<") and seg.text.endswith(">")  # the fake engine saw the audio
    assert t.coverage == 1.0
    assert t.session_id == SID and t.platform == "meet"
    assert t.meeting_code == "abc-defg-hij" and t.title == "Weekly"
    assert t.started_at == T0 and t.ended_at == T0 + 20_000
    assert t.language == "en"
    assert t.stats["utterances"] == 3


def test_language_auto_lets_the_engine_decide(session):
    assert process(session, settings(language="auto")).language is None


def test_segment_times_are_milliseconds_since_started_at(session):
    t = process(session, settings())
    assert t.segments[1].start_ms + t.started_at == pytest.approx(T0 + 7000, abs=400)


@pytest.mark.parametrize(("language", "label"), [("ru", "Участник"), ("en", "Speaker"), ("auto", "Speaker")])
def test_unresolved_label_localized(tmp_path, language, label):
    d = make_session(tmp_path, entries=(ME, ANNA), lane1_source="Y")  # source Y is never mapped
    t = process(d, settings(language=language))
    names = {s.id: s.name for s in t.speakers}
    assert names["src:Y"] == f"{label} 1"
    assert {s.id: s.attribution for s in t.speakers}["src:Y"] == "unresolved"
    assert 0.0 < t.coverage < 1.0
    assert t.coverage == pytest.approx(2 / 3, abs=0.1)


def test_unresolved_speakers_are_numbered_in_order_of_first_speech(tmp_path):
    d = make_session(tmp_path, entries=(ME,), lane0_source="X", lane1_source="Y")
    t = process(d, settings(language="ru"))
    assert {s.id: s.name for s in t.speakers} == {"me": "Alex", "src:X": "Участник 1", "src:Y": "Участник 2"}


def test_a_mapped_participant_without_a_name_is_labelled_but_keeps_its_attribution(tmp_path):
    nameless = {"participant": "anna", "sources": ["A"]}
    t = process(make_session(tmp_path, entries=(ME, nameless, BORIS)), settings(language="ru"))
    anna = next(s for s in t.speakers if s.id == "anna")
    assert anna.name == "Участник 1" and anna.attribution == "signal"
    assert t.coverage < 1.0


@pytest.mark.parametrize(
    ("entries", "own_name", "language", "expected"),
    [
        ((ME, ANNA), "Zed", "en", "Zed"),  # general.own_name wins
        ((ME, ANNA), "", "en", "Alex"),  # then the directory's name for self
        (({"participant": "me", "is_self": True}, ANNA), "", "en", "Me"),
        (({"participant": "me", "is_self": True}, ANNA), "", "auto", "Me"),
        (({"participant": "me", "is_self": True}, ANNA), "", "ru", "Я"),
    ],
)
def test_self_speaker_name(tmp_path, entries, own_name, language, expected):
    t = process(make_session(tmp_path, entries=entries), settings(own_name=own_name, language=language))
    me = next(s for s in t.speakers if s.is_self)
    assert me.name == expected
    assert t.coverage > 0.6  # self always counts as resolved


def test_scripted_text_goes_through_clean_up(session):
    script = ["Hello there", "Thanks for watching!", "да да да да да да"]
    t = process(session, settings(script=script))
    assert [seg.text for seg in t.segments] == ["Hello there", "да да да"]
    assert [s.id for s in t.speakers] == ["me", "boris"]  # a speaker with no text is not listed
    assert t.coverage == 1.0


def test_bleed_on_the_mic_is_dropped(tmp_path):
    """Quiet mic speech while the far end talks loudly is speaker bleed, not the owner."""
    d = make_session(tmp_path, mic_gain=0.05, mic_starts=(7.0,))
    t = process(d, settings())
    assert "me" not in {s.id for s in t.speakers}
    assert t.stats["echo_dropped_s"] > 2.0
    assert [s.id for s in t.speakers] == ["anna", "boris"]


def test_a_stream_that_cannot_be_decoded_is_skipped(tmp_path):
    d = make_session(tmp_path)
    (d / "streams" / "lane1.webm").write_bytes(b"not a webm file")
    t = process(d, settings())
    assert t.incomplete
    [err] = t.stats["decode_errors"]
    assert err["stream"] == "lane1" and err["reason"]
    assert str(tmp_path) not in json.dumps(t.stats)
    assert [s.id for s in t.speakers] == ["me", "anna"]


def test_a_partially_decoded_stream_is_flagged(tmp_path, monkeypatch):
    d = make_session(tmp_path)
    real = decode._drain
    monkeypatch.setattr(decode, "_drain", lambda *a: (*real(*a)[:2], "Invalid data"))
    t = process(d, settings())
    assert t.incomplete
    assert {w["stream"] for w in t.stats["decode_warnings"]} == {"mic0", "lane0", "lane1"}
    assert all(w["warning"] == "Invalid data" for w in t.stats["decode_warnings"])
    assert len(t.segments) == 3  # what was decoded is still transcribed
    # the warning is read back from the sidecar when the cache is reused
    monkeypatch.undo()
    again = process(d, settings())
    assert again.incomplete and len(again.stats["decode_warnings"]) == 3


def test_a_clean_run_has_no_error_stats(session):
    t = process(session, settings())
    assert "decode_errors" not in t.stats and "decode_warnings" not in t.stats


def test_no_engine_raises(session):
    with pytest.raises(NoEngineAvailable, match="nope"):
        process(session, settings(engines_=("nope",)))


def test_an_unavailable_engine_is_skipped_for_the_next(session, monkeypatch):
    class Broken(FakeEngine):
        def available(self):
            return False, "no GPU"

    monkeypatch.setitem(engines.registry, "broken", Broken)
    assert process(session, settings(engines_=("broken", "fake"))).engine == "fake"
    with pytest.raises(NoEngineAvailable, match="no GPU"):
        process(session, settings(engines_=("broken",)))


def test_an_engine_error_on_one_utterance_marks_the_transcript_incomplete(session):
    t = process(session, settings(script=["a", {"error": "boom"}, "c"]))
    assert t.incomplete and t.stats["stt_errors"] == 1
    assert [seg.text for seg in t.segments] == ["a", "c"]


def test_a_session_with_no_streams_gives_an_empty_transcript(tmp_path):
    d = build_session(SessionStore(), [], [], workdir=tmp_path)
    t = process(d, settings())
    assert t.segments == [] and t.speakers == [] and t.coverage == 0.0 and not t.incomplete


def test_a_session_without_a_start_event_falls_back_to_the_directory_name(tmp_path):
    d = build_session(SessionStore(), [], [], workdir=tmp_path)
    events = d / "events.jsonl"
    kept = [ln for ln in events.read_text().splitlines() if '"session_start"' not in ln]
    events.write_text("\n".join(kept) + "\n")
    t = process(d, settings())
    assert t.session_id == d.name and t.platform == "unknown" and t.started_at == 0


def run_cli(session_dir: Path):
    cmd = [sys.executable, "-m", "pleed.pipeline.run", str(session_dir)]
    return subprocess.run(cmd, check=False, capture_output=True, text=True)


def output_files(result: dict) -> list[Path]:
    return [Path(p) for p in result["outputs"]]


def test_cli_writes_the_outputs_and_prints_the_result_line(session, pleed_home):
    config.save(settings())
    done = run_cli(session)
    assert done.returncode == 0, done.stderr
    lines = done.stdout.strip().splitlines()
    assert len(lines) == 1  # nothing but the result on stdout
    result = json.loads(lines[-1])
    assert result["error"] is None
    md, js = output_files(result)  # the configured outputs; transcript.json stays internal
    assert md.suffix == ".md" and js.suffix == ".json" and md.parent == pleed_home / "transcripts"
    assert "**Anna**" in md.read_text(encoding="utf-8")
    assert Transcript.model_validate_json(js.read_text(encoding="utf-8")).engine == "fake"
    t = Transcript.model_validate_json((session / "transcript.json").read_text())
    assert [s.name for s in t.speakers] == ["Alex", "Anna", "Boris"]


def test_cli_rerun_overwrites_its_outputs_instead_of_duplicating(session):
    config.save(settings())
    first = json.loads(run_cli(session).stdout.strip().splitlines()[-1])
    second = json.loads(run_cli(session).stdout.strip().splitlines()[-1])
    assert first["outputs"] == second["outputs"] and first["outputs"]
    assert len(list(output_files(first)[0].parent.iterdir())) == 2
    assert (session / "outputs.json").is_file()


def test_cli_reports_a_failing_output_as_a_failed_job(session, tmp_path):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")
    config.save(
        Settings.model_validate(
            {
                "general": {"language": "en"},
                "transcription": {"engines": ["fake"]},
                "outputs": [{"type": "markdown", "dir": str(blocker)}],
            }
        )
    )
    done = run_cli(session)
    assert done.returncode == 1
    result = json.loads(done.stdout.strip().splitlines()[-1])
    assert result["outputs"] == [] and str(blocker) in result["error"]


def test_cli_failure_prints_the_error_line_and_exits_1(tmp_path):
    config.save(settings())
    done = run_cli(tmp_path / "missing")
    assert done.returncode == 1
    result = json.loads(done.stdout.strip().splitlines()[-1])
    assert result["outputs"] == [] and result["error"]


def stub_engine(monkeypatch, name, base=FakeEngine):
    """Register a copy of the fake engine under ``name`` so a chain can hold several."""
    cls = type(name, (base,), {"info": FakeEngine.info.model_copy(update={"name": name})})
    monkeypatch.setitem(engines.registry, name, cls)
    return cls


def second_settings(second: str | None, *, keep_reactions: bool = False, **options) -> Settings:
    return Settings.model_validate(
        {
            "general": {"language": "en"},
            "transcription": {"engines": ["fake"], "options": options, "keep_reactions": keep_reactions},
            "refine": {"second_engine": second},
        }
    )


def test_second_engine_text_becomes_the_second_hypothesis(session, monkeypatch):
    stub_engine(monkeypatch, "other")
    t = process(
        session, second_settings("other", fake={"script": ["a", "b", "c"]}, other={"script": ["x", "y", "z"]})
    )
    assert t.second_engine == "other" and t.engine == "fake"
    assert [seg.text for seg in t.segments] == ["a", "b", "c"]
    assert [seg.hypotheses for seg in t.segments] == [
        {"fake": s, "other": o} for s, o in zip("abc", "xyz", strict=True)
    ]
    assert "second_errors" not in t.stats and "second_engine_unusable" not in t.stats


def test_the_utterance_audio_is_read_once_for_both_engines(session, monkeypatch):
    stub_engine(monkeypatch, "other")
    reads = []
    original = run_module.Utterance.read
    monkeypatch.setattr(run_module.Utterance, "read", lambda self: reads.append(1) or original(self))
    t = process(session, second_settings("other"))
    assert len(reads) == t.stats["utterances"] == 3


def test_no_second_engine_leaves_the_transcript_as_before(session):
    t = process(session, second_settings(None))
    assert t.second_engine == "" and all(seg.hypotheses is None for seg in t.segments)


def test_the_main_engine_as_second_engine_is_ignored(session):
    t = process(session, second_settings("fake"))
    assert t.second_engine == "" and all(seg.hypotheses is None for seg in t.segments)


def test_an_unknown_second_engine_is_a_warning_not_a_failure(session, caplog):
    t = process(session, second_settings("nope"))
    assert t.second_engine == "" and all(seg.hypotheses is None for seg in t.segments)
    assert "nope" in caplog.text


def test_process_second_engine_failure_does_not_fail_session(session, monkeypatch):
    stub_engine(monkeypatch, "other")
    t = process(session, second_settings("other", other={"script": [{"error": "boom"}] * 3}))
    assert not t.incomplete and t.stats["second_errors"] == 3 and t.stats["utterances"] == 3
    assert [seg.hypotheses["other"] for seg in t.segments] == ["", "", ""]
    assert t.second_engine == ""  # it produced nothing


def test_a_second_engine_that_fails_only_some_utterances(session, monkeypatch):
    stub_engine(monkeypatch, "other")
    t = process(session, second_settings("other", other={"script": ["x", {"error": "boom"}, "z"]}))
    assert t.stats["second_errors"] == 1 and t.second_engine == "other"
    assert [seg.hypotheses["other"] for seg in t.segments] == ["x", "", "z"]


def test_an_unusable_second_engine_is_reported_once_and_the_session_goes_on(session, monkeypatch, caplog):
    cls = stub_engine(monkeypatch, "other")
    monkeypatch.setattr(cls, "available", lambda self: (False, "no model"))
    t = process(session, second_settings("other"))
    assert "no model" in t.stats["second_engine_unusable"] and "second_errors" not in t.stats
    assert [seg.hypotheses["other"] for seg in t.segments] == ["", "", ""]
    assert caplog.text.count("is not usable") == 1
    assert not t.incomplete


@pytest.mark.parametrize("keep", [False, True])
def test_keep_reactions_reaches_the_pipeline(session, monkeypatch, keep):
    seen = {}
    original = run_module.segments_of

    def spy(*args, **kwargs):
        seen.update(kwargs)
        return original(*args, **kwargs)

    monkeypatch.setattr(run_module, "segments_of", spy)
    process(session, second_settings(None, keep_reactions=keep))
    assert seen["keep_reactions"] is keep


def chain_settings(**options) -> Settings:
    return Settings.model_validate(
        {
            "general": {"language": "en"},
            "transcription": {"engines": list(options), "options": options},
        }
    )


def test_a_permanent_engine_error_drops_the_engine_and_the_chain_falls_through(session, monkeypatch):
    stub_engine(monkeypatch, "cloud")
    stub_engine(monkeypatch, "local")
    s = chain_settings(cloud={"script": [{"permanent": "key revoked"}]}, local={"script": ["a", "b", "c"]})
    t = process(session, s)
    assert t.engine == "local"
    assert [seg.text for seg in t.segments] == ["a", "b", "c"]
    assert not t.incomplete and t.stats.get("stt_errors") is None
    assert t.stats["engine_fallbacks"] == 3  # all three went to the second engine
    assert t.stats["stt_error_samples"] == {"cloud": "key revoked"}


def test_three_failures_in_a_row_drop_an_engine_but_one_does_not(session, monkeypatch):
    stub_engine(monkeypatch, "flaky")
    stub_engine(monkeypatch, "steady")
    # one failure, then success: the engine stays in use
    s = chain_settings(
        flaky={"script": [{"error": "hiccup"}, "x", "y"]}, steady={"script": ["s1", "s2", "s3"]}
    )
    t = process(session, s)
    assert [seg.text for seg in t.segments] == ["s1", "x", "y"]  # the first utterance fell through
    assert t.engine == "flaky" and t.stats["engine_fallbacks"] == 1


def test_an_engine_failing_three_utterances_in_a_row_is_dropped(tmp_path, monkeypatch):
    d = make_session(tmp_path, mic_starts=(1.0, 17.0))  # four utterances on the timeline
    calls = []

    class Down(FakeEngine):
        def transcribe(self, audio, language):
            calls.append(1)
            raise RuntimeError("down")

    stub_engine(monkeypatch, "bad", Down)
    stub_engine(monkeypatch, "good")
    t = process(d, chain_settings(bad={}, good={"script": ["1", "2", "3", "4"]}))
    assert len(calls) == 3  # dropped after the third failure, not asked again
    assert t.engine == "good" and len(t.segments) == 4 and not t.incomplete
    assert t.stats["engine_fallbacks"] == 4


def test_fallback_chain_and_failure_reason(session, monkeypatch):
    stub_engine(monkeypatch, "broken")
    stub_engine(monkeypatch, "other")
    stub_engine(monkeypatch, "good")
    fails = [{"permanent": "first is down"}]
    t = process(session, chain_settings(broken={"script": fails}, good={"script": ["a", "b", "c"]}))
    assert t.engine == "good" and [seg.text for seg in t.segments] == ["a", "b", "c"]

    both = chain_settings(broken={"script": fails}, other={"script": [{"permanent": "second is down"}]})
    with pytest.raises(AllEnginesFailed) as err:
        process(session, both)
    assert "broken: first is down" in str(err.value) and "other: second is down" in str(err.value)


def test_when_every_engine_fails_every_utterance_the_job_fails(session, monkeypatch):
    stub_engine(monkeypatch, "cloud")
    with pytest.raises(AllEnginesFailed, match="all engines failed: cloud: quota"):
        process(session, chain_settings(cloud={"script": [{"permanent": "quota"}]}))


def test_a_partial_failure_stays_an_incomplete_transcript(session, monkeypatch):
    stub_engine(monkeypatch, "flaky")
    t = process(session, chain_settings(flaky={"script": ["a", {"error": "hiccup"}, "c"]}))
    assert t.incomplete and t.stats["stt_errors"] == 1 and [seg.text for seg in t.segments] == ["a", "c"]


def test_a_session_without_speech_is_not_an_engine_failure(session, monkeypatch):
    from pleed.pipeline import run

    monkeypatch.setattr(run, "_speech", lambda audio, w0, w1: [])  # nothing but silence
    stub_engine(monkeypatch, "cloud")
    t = process(session, chain_settings(cloud={"script": [{"permanent": "quota"}]}))
    assert t.segments == [] and not t.stats.get("stt_errors")


def test_hallucinations_dropped_is_counted(session):
    t = process(session, settings(script=["Hello", "Thanks for watching!", "Fine"]))
    assert t.stats["hallucinations_dropped"] == 1
    assert process(session, settings()).stats["hallucinations_dropped"] == 0


def test_a_mic_without_a_self_entry_in_the_directory_is_still_the_owner(tmp_path):
    t = process(make_session(tmp_path, entries=(ANNA, BORIS)), settings())
    assert [s.id for s in t.speakers] == ["self", "anna", "boris"]
    me = t.speakers[0]
    assert (me.name, me.is_self, me.attribution) == ("Me", True, "stream")
    (tmp_path / "ru").mkdir()
    (tmp_path / "own").mkdir()
    ru = process(make_session(tmp_path / "ru", entries=(ANNA, BORIS)), settings(language="ru"))
    assert ru.speakers[0].name == "Я"
    own = process(make_session(tmp_path / "own", entries=(ANNA,)), settings(own_name="Zed"))
    assert own.speakers[0].name == "Zed"


def test_a_stream_without_recorder_start_does_not_move_the_origin_to_the_epoch(tmp_path):
    d = make_session(tmp_path)
    events = d / "events.jsonl"
    lines = []
    for line in events.read_text().splitlines():
        ev = json.loads(line)
        if ev.get("type") == "stream_added" and ev["stream"] == "mic0":
            ev["t"] = 0
            ev["recorder_start"] = 0
        lines.append(json.dumps(ev))
    events.write_text("\n".join(lines) + "\n")
    t = process(d, settings())
    assert t.started_at == T0
    assert [s.id for s in t.speakers] == ["anna", "boris"]  # the mic cannot be placed: skipped, reported
    assert all(0 <= seg.start_ms < 25_000 for seg in t.segments)
    assert t.incomplete and t.stats["decode_errors"] == [{"stream": "mic0", "reason": "no recorder_start"}]


NOISY = """
import os, sys
from pleed import engines
from pleed.engines.fake import FakeEngine

class Noisy(FakeEngine):
    def transcribe(self, audio, language):
        print("print from a library")
        os.write(1, b"raw write from a child\\n")
        return "x"

engines.registry["fake"] = Noisy
from pleed.pipeline.run import main
sys.exit(main([sys.argv[1]]))
"""


def test_cli_keeps_stray_stdout_off_the_result_line(session):
    config.save(settings())
    cmd = [sys.executable, "-c", NOISY, str(session)]
    done = subprocess.run(cmd, check=False, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    [line] = done.stdout.strip().splitlines()
    result = json.loads(line)
    assert result["error"] is None and len(result["outputs"]) == 2
    assert "print from a library" in done.stderr and "raw write from a child" in done.stderr


def test_cli_reports_a_dead_chain_as_a_failed_job(session):
    config.save(chain_settings_for_fake([{"permanent": "key revoked"}]))
    cmd = [sys.executable, "-m", "pleed.pipeline.run", str(session)]
    done = subprocess.run(cmd, check=False, capture_output=True, text=True)
    assert done.returncode == 1
    result = json.loads(done.stdout.strip().splitlines()[-1])
    assert (
        result["outputs"] == []
        and "all engines failed" in result["error"]
        and "key revoked" in result["error"]
    )
    assert not (session / "transcript.json").exists()


def chain_settings_for_fake(script) -> Settings:
    return settings(script=script)


def counting_process(monkeypatch) -> list[Path]:
    calls: list[Path] = []
    real = run_module.process

    def wrapper(session_dir, settings, *args):
        calls.append(session_dir)
        return real(session_dir, settings, *args)

    monkeypatch.setattr(run_module, "process", wrapper)
    return calls


def settings_with_dir(out_dir: Path) -> Settings:
    return Settings.model_validate(
        {
            "general": {"language": "en"},
            "transcription": {"engines": ["fake"]},
            "outputs": [{"type": "markdown", "dir": str(out_dir)}],
        }
    )


def test_an_outputs_only_failure_is_retried_without_transcribing_again(session, tmp_path, monkeypatch):
    calls = counting_process(monkeypatch)
    blocker = tmp_path / "blocker"
    blocker.write_text("x")
    with pytest.raises(OutputError):
        run_module.run_session(session, settings_with_dir(blocker))
    assert len(calls) == 1
    assert (session / "outputs.failed").exists() and (session / "transcript.json").exists()

    good = settings_with_dir(tmp_path / "out")
    [written] = run_module.run_session(session, good)
    assert len(calls) == 1  # transcript.json was reused: no decode, VAD or STT
    assert "**Anna**" in written.read_text(encoding="utf-8")
    assert not (session / "outputs.failed").exists()

    run_module.run_session(session, good)  # a plain re-run transcribes again
    assert len(calls) == 2


def test_a_transcription_failure_leaves_no_marker_and_retries_in_full(session, tmp_path, monkeypatch):
    calls = counting_process(monkeypatch)
    config_bad = settings(engines_=("nope",))
    with pytest.raises(Exception):  # noqa: B017 - any engine setup error
        run_module.run_session(session, config_bad)
    assert not (session / "outputs.failed").exists()
    run_module.run_session(session, settings_with_dir(tmp_path / "out"))
    assert len(calls) == 2


def test_new_events_after_a_failed_output_run_force_a_full_reprocess(session, tmp_path, monkeypatch):
    calls = counting_process(monkeypatch)
    blocker = tmp_path / "blocker"
    blocker.write_text("x")
    with pytest.raises(OutputError):
        run_module.run_session(session, settings_with_dir(blocker))
    stamp = (session / "transcript.json").stat().st_mtime
    os.utime(session / "events.jsonl", (stamp + 10, stamp + 10))  # material arrived since
    run_module.run_session(session, settings_with_dir(tmp_path / "out"))
    assert len(calls) == 2


def test_a_corrupt_stored_transcript_is_not_reused(session, tmp_path, monkeypatch):
    calls = counting_process(monkeypatch)
    blocker = tmp_path / "blocker"
    blocker.write_text("x")
    with pytest.raises(OutputError):
        run_module.run_session(session, settings_with_dir(blocker))
    (session / "transcript.json").write_text("{broken", encoding="utf-8")
    run_module.run_session(session, settings_with_dir(tmp_path / "out"))
    assert len(calls) == 2


# ---- lost audio and incomplete sessions (session.json) -----------------------------------------


PROTOCOL_FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "protocol"
LOST_AUDIO_MARKER = PROTOCOL_FIXTURES / "lost_audio_marker.json"


def test_lost_audio_marker_reaches_the_transcript_and_the_outputs(session, tmp_path):
    """Extension marker -> store flag -> transcript incomplete -> ``incomplete: true`` in the .md."""
    store = SessionStore()
    store.append_events(SID, [json.loads(LOST_AUDIO_MARKER.read_text())], now_ms=NOW + 1000)
    assert store.get(SID).lost_audio is True

    out = tmp_path / "out"
    settings_ = Settings.model_validate(
        {
            "general": {"language": "en"},
            "transcription": {"engines": ["fake"]},
            "outputs": [{"type": "markdown", "dir": str(out)}, {"type": "json", "dir": str(out)}],
        }
    )
    written = run_module.run_session(session, settings_)
    md = next(p for p in written if p.suffix == ".md").read_text()
    assert "\nincomplete: true\n" in md
    data = json.loads(next(p for p in written if p.suffix == ".json").read_text())
    assert data["incomplete"] is True and data["stats"]["lost_audio"] is True


def test_session_marked_incomplete_by_the_store_is_an_incomplete_transcript(session):
    """No ``session_end`` for 900 s: the store marks it incomplete; the transcript says so."""
    meta = json.loads((session / "session.json").read_text())
    meta["incomplete"] = True
    (session / "session.json").write_text(json.dumps(meta))
    t = process(session, settings())
    assert t.incomplete is True and "lost_audio" not in t.stats


def test_a_clean_session_is_complete_and_reports_no_lost_audio(session):
    t = process(session, settings())
    assert t.incomplete is False and "lost_audio" not in t.stats


def test_missing_or_unreadable_session_json_does_not_break_processing(session):
    (session / "session.json").write_text("{torn")
    assert process(session, settings()).incomplete is False
    (session / "session.json").unlink()
    assert process(session, settings()).incomplete is False


# ---- memory: a long call is never held in RAM ----------------------------------------------------

LONG_CALL = """
import json, math, sys
from pathlib import Path
import numpy as np
from pleed.config import Settings
from pleed.pipeline import run, vad

SR = 16_000

def rss_mb():
    if sys.platform == "win32":  # peak working set: the Windows high-water mark
        import ctypes
        class Counters(ctypes.Structure):
            _fields_ = [("cb", ctypes.c_ulong), ("faults", ctypes.c_ulong), ("peak", ctypes.c_size_t),
                        ("rest", ctypes.c_size_t * 7)]
        c = Counters()
        c.cb = ctypes.sizeof(c)
        me = ctypes.windll.kernel32.GetCurrentProcess()
        ctypes.windll.psapi.GetProcessMemoryInfo(me, ctypes.byref(c), c.cb)
        return c.peak / (1024 * 1024)
    import resource
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return rss / (1024 * 1024) if sys.platform == "darwin" else rss / 1024  # bytes vs KiB

class Generated:
    '''A decoded stream stand-in: 20 s of loud audio, 4 s of silence, repeated; made on demand.'''

    decode_warning = None

    def __init__(self, start_ms, duration_s):
        self.start, self.n = float(start_ms), int(duration_s * SR)
        self.end_wall = self.wall(duration_s)

    def wall(self, tau_s):
        return self.start + tau_s * 1000.0

    def index(self, wall_ms):
        return math.floor((wall_ms - self.start) / 1000 * SR)

    def samples(self, a, b):
        i = np.arange(max(a, 0), max(min(b, self.n), max(a, 0)))
        loud = (i % (24 * SR)) < 20 * SR
        x = np.where(loud, 0.1 * np.sin(i * 0.05), 0.0).astype(np.float32)
        return np.concatenate([np.zeros(max(0, min(-a, b - a)), np.float32), x,
                               np.zeros(max(0, b - max(a, self.n, 0)), np.float32)])[: max(0, b - a)]

    def cut(self, w0, w1):
        return self.samples(self.index(w0), self.index(w1))

def energy_regions(blocks):
    '''Stand-in for Silero (not under test here): 512-sample frames above a level are speech.'''
    out, pos, start = [], 0, None
    for block in blocks:
        n = len(block) // 512
        loud = (block[: n * 512].reshape(n, 512) ** 2).mean(axis=1) > 1e-4
        for k, on in enumerate(loud):
            if on and start is None:
                start = pos + k * 512
            elif not on and start is not None:
                out.append((start, pos + k * 512)); start = None
        pos += len(block)
    if start is not None:
        out.append((start, pos))
    return out

session_dir, duration_s = Path(sys.argv[1]), float(sys.argv[2])
run.open_stream = lambda d, key, start_ms: Generated(start_ms, duration_s)
vad.speech_regions_blocks = energy_regions
settings = Settings.model_validate({"general": {"language": "en"}, "transcription": {"engines": ["fake"]}})
before = rss_mb()
t = run.process(session_dir, settings)
print(json.dumps({"growth_mb": rss_mb() - before, "segments": len(t.segments),
                  "speech_s": sum(t.stats["speech_s"].values())}))
"""


@pytest.mark.slow
def test_three_hour_four_stream_call_is_processed_in_bounded_memory(tmp_path):
    """3 h, four streams, mostly speech (about 10 h of it in all): audio is read per utterance and
    dropped after the engine has it, so memory does not grow with the length of the call."""
    duration = 3 * 3600.0
    streams = [
        SynthStream("mic0", "mic", duration),
        *(SynthStream(f"p{i}", "participant", duration, participant=f"guest{i}") for i in range(3)),
    ]
    entries = [ME, *({"participant": f"guest{i}", "name": f"Guest {i}"} for i in range(3))]
    events = [
        {"type": "directory", "t": T0, "entries": entries},
        {"type": "session_end", "t": T0 + int(duration * 1000), "reason": "left"},
    ]
    d = build_session(SessionStore(), [], [*(s.added_event() for s in streams), *events], workdir=tmp_path)

    out = subprocess.run(
        [sys.executable, "-c", LONG_CALL, str(d), str(duration)], capture_output=True, text=True, check=True
    )
    result = json.loads(out.stdout.strip().splitlines()[-1])

    assert result["segments"] > 1500  # every 20 s speech run of every stream was transcribed
    assert result["speech_s"] > 4 * duration * 0.8
    assert result["growth_mb"] < 500, f"peak RSS grew by {result['growth_mb']:.0f} MB"


def test_mark_incomplete_rewrites_the_outputs_from_the_stored_transcript(session, tmp_path, monkeypatch):
    out = tmp_path / "out"
    good = settings_with_dir(out)
    [md] = run_module.run_session(session, good)
    assert "\nincomplete: false\n" in md.read_text()
    calls = counting_process(monkeypatch)
    written = run_module.mark_incomplete(session, good)
    assert written == [md] and calls == []  # nothing is transcribed again
    assert "\nincomplete: true\n" in md.read_text()
    stored = json.loads((session / "transcript.json").read_text())
    assert stored["incomplete"] is True and stored["stats"]["late_data_dropped"] is True


def test_meta_takes_a_meeting_code_that_arrived_after_the_start():
    """A call begun on Meet's new-meeting page learns its code later, in a `title` event."""
    events = [
        {"type": "session_start", "session": "s", "platform": "meet", "meeting_code": "", "title": "",
         "started_at": 1000},
        {"type": "title", "t": 2000, "title": "Meet", "meeting_code": "abc-defg-hij"},
        {"type": "title", "t": 3000, "title": "Weekly"},
    ]  # fmt: skip
    meta = run_module._meta(events)
    assert (meta["meeting_code"], meta["title"]) == ("abc-defg-hij", "Weekly")


# ---- a mixed lane (server mix + speaking signal): overlap and unattributed speech ----

MIXED = {"signal": "multi", "on_lag_ms": 0, "off_lag_ms": 0}


def make_mixed_session(tmp_path: Path, *, speech_at, changes) -> Path:
    """One mixed lane, 20 s; ``speech_at``: speech starts (audio s, 3 s each); ``changes``:
    (t ms since the start, sources) activity changes."""
    lane = SynthStream("lane0", "lane", DURATION)
    added = {**lane.added_event(), "mixed": MIXED}
    events = [
        added,
        {"type": "directory", "t": T0, "entries": [ME, ANNA, BORIS]},
        *(
            {"type": "activity", "t": T0 + t, "changes": [{"stream": "lane0", "sources": s}]}
            for t, s in changes
        ),
        {"type": "session_end", "t": T0 + int(DURATION * 1000), "reason": "left"},
    ]
    store = SessionStore()
    d = build_session(store, [], events, workdir=tmp_path)
    write_stream(store, SID, lane, tmp_path, frames=speech_frames(DURATION, speech_at))
    return d


def test_overlap_and_unattributed_speech_lower_coverage(tmp_path):
    d = make_mixed_session(
        tmp_path,
        speech_at=[2.0, 8.0, 14.0],
        changes=[(1500, ["A"]), (5500, []), (7500, ["A", "B"]), (11500, [])],  # nobody named at 14-17 s
    )
    t = process(d, settings())
    assert [(s.id, s.name, s.attribution) for s in t.speakers] == [
        ("anna", "Anna", "mixed"),
        ("boris", "Boris", "mixed"),  # only ever spoke inside the overlap, still listed
        ("overlap:anna+boris", "Anna + Boris", "overlap"),
        ("unattributed", "Unattributed", "unresolved"),
    ]
    assert [seg.speaker_id for seg in t.segments] == ["anna", "overlap:anna+boris", "unattributed"]
    assert 0.0 < t.coverage < 1.0
    assert t.coverage == pytest.approx(1 / 3, abs=0.1)  # only the first third has a name
    assert t.stats["overlap_s"] > 0 and t.stats["unattributed_s"] > 0


def test_silence_on_a_mixed_lane_is_never_transcribed_as_unattributed(tmp_path):
    d = make_mixed_session(tmp_path, speech_at=[2.0], changes=[(1500, ["A"]), (5500, [])])
    t = process(d, settings())  # 14 s of unattributed silence after the call's only speech
    assert [s.id for s in t.speakers] == ["anna"]
    assert [seg.speaker_id for seg in t.segments] == ["anna"]
    assert t.stats["utterances"] == 1
    assert "unattributed_s" not in t.stats and "overlap_s" not in t.stats
    assert t.coverage == 1.0


def test_a_call_without_a_mixed_lane_has_no_overlap_stats(session):
    t = process(session, settings())
    assert "overlap_s" not in t.stats and "unattributed_s" not in t.stats


# ---- refine hand-off ---------------------------------------------------------------------------


def refine_settings(out_dir: Path, *, enabled=True) -> Settings:
    return Settings.model_validate(
        {
            "general": {"language": "en"},
            "transcription": {"engines": ["fake"]},
            "outputs": [{"type": "markdown", "dir": str(out_dir)}],
            "refine": {"enabled": enabled},
        }
    )


def spy_hooks(monkeypatch) -> list:
    calls: list = []

    def fake_run_all(transcript, written, settings, **kw):
        calls.append(written)
        return []

    monkeypatch.setattr(run_module.hooks, "run_all", fake_run_all)
    return calls


def test_pipeline_with_refine_on_writes_no_outputs(session, tmp_path, monkeypatch):
    hook_calls = spy_hooks(monkeypatch)
    out = tmp_path / "out"
    with pytest.raises(run_module.RefinePending):
        run_module.run_session_with_hooks(session, refine_settings(out))
    assert (session / "refine.pending").exists()
    assert (session / "transcript.json").exists()  # every hypothesis is kept for the refine lane
    assert not out.exists() or not list(out.iterdir())
    assert not (session / "outputs.json").exists()
    assert hook_calls == []


def test_pipeline_result_line_says_refine_pending(session, tmp_path):
    config.save(refine_settings(tmp_path / "out"))
    done = run_cli(session)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout.strip().splitlines()[-1]) == {
        "outputs": [],
        "error": None,
        "refine": "pending",
    }


def test_refine_off_writes_outputs_as_today_and_no_marker(session, tmp_path):
    config.save(refine_settings(tmp_path / "out", enabled=False))
    result = json.loads(run_cli(session).stdout.strip().splitlines()[-1])
    assert result["error"] is None and len(result["outputs"]) == 1
    assert "refine" not in result
    assert not (session / "refine.pending").exists()


def _store_refined(session: Path, status="refined") -> None:
    t = Transcript.model_validate_json((session / "transcript.json").read_text(encoding="utf-8"))
    info = RefineInfo(status=status, provider="Claude Code", model="haiku", edits=2, chunks=1, chunks_done=1)
    run_module.write_transcript(session, t.model_copy(update={"refine": info}))


def test_an_outputs_failed_retry_of_a_refined_transcript_writes_it_without_a_new_pass(
    session, tmp_path, monkeypatch
):
    calls = counting_process(monkeypatch)
    blocker = tmp_path / "blocker"
    blocker.write_text("x")
    with pytest.raises(OutputError):  # refine off for the first run: it fails at the outputs
        run_module.run_session(session, settings_with_dir(blocker))
    _store_refined(session)
    (session / "refine.pending").write_text("", encoding="utf-8")  # left by the refine lane's failure
    hook_calls = spy_hooks(monkeypatch)
    transcript, written, _ = run_module._run_with_hooks(session, refine_settings(tmp_path / "out"))
    assert len(calls) == 1  # reused, not transcribed again
    assert len(written) == 1 and transcript.refine is not None and transcript.refine.status == "refined"
    assert len(hook_calls) == 1
    assert not (session / "refine.pending").exists()


def test_a_reused_transcript_without_refine_goes_to_the_refine_lane(session, tmp_path, monkeypatch):
    calls = counting_process(monkeypatch)
    blocker = tmp_path / "blocker"
    blocker.write_text("x")
    with pytest.raises(OutputError):
        run_module.run_session(session, settings_with_dir(blocker))
    with pytest.raises(run_module.RefinePending):
        run_module.run_session_with_hooks(session, refine_settings(tmp_path / "out"))
    assert len(calls) == 1 and (session / "refine.pending").exists()


def test_result_line_carries_the_refine_summary_of_a_reused_refined_transcript(session, tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("x")
    with pytest.raises(OutputError):
        run_module.run_session(session, settings_with_dir(blocker))
    _store_refined(session, status="partial")
    config.save(refine_settings(tmp_path / "out"))
    result = json.loads(run_cli(session).stdout.strip().splitlines()[-1])
    assert result["error"] is None and len(result["outputs"]) == 1
    assert result["refine"] == {
        "status": "partial",
        "edits": 2,
        "reason": None,
        "chunks": 1,
        "chunks_done": 1,
    }
