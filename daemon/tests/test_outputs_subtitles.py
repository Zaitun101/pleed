"""SRT, VTT and TXT outputs: cue numbering and times, voice tags, escaping, header, overlaps."""

from __future__ import annotations

import pytest
from test_outputs import make_transcript, settings

from pleed.config import OUTPUT_TYPES, OutputSettings
from pleed.model import Segment, Speaker
from pleed.outputs import WRITERS, write_all
from pleed.outputs.srt import SrtWriter

pytestmark = pytest.mark.usefixtures("utc_zone")


def written(tmp_path, kind: str, transcript=None, **kwargs) -> tuple[str, str]:
    [path] = write_all(transcript or make_transcript(), settings(tmp_path, {"type": kind}, **kwargs))
    return path.name, path.read_text(encoding="utf-8")


def test_srt_times_and_numbering(tmp_path):
    name, text = written(tmp_path, "srt")
    assert name == "2026-12-03 1405 meet Weekly sync.srt"
    assert text == (
        "1\n00:00:01,000 --> 00:00:04,000\nAlex: Hello everyone.\n\n"
        "2\n00:00:04,500 --> 00:00:06,000\nAlex: Let's start.\n\n"
        "3\n00:00:07,000 --> 00:00:08,000\nAnna: Hi Alex.\n\n"
        "4\n00:00:09,000 --> 00:00:10,000\nSpeaker 1: Can you hear me?\n\n"
        "5\n00:00:11,000 --> 00:00:12,000\nAlex: Yes, loud and clear.\n"
    )


def test_srt_hours_and_milliseconds():
    t = make_transcript(
        speakers=[Speaker(id="a", name="A")],
        segments=[Segment(speaker_id="a", start_ms=3_725_042, end_ms=3_726_999, text="late")],
    )
    assert "01:02:05,042 --> 01:02:06,999\nA: late" in SrtWriter().render(
        t, OutputSettings(type="srt", dir="~/x"), {}
    )


def test_vtt_voice_tags_escaped(tmp_path):
    t = make_transcript(
        speakers=[Speaker(id="a", name="A<b> & Co"), Speaker(id="b", name="Bo")],
        segments=[
            Segment(speaker_id="a", start_ms=0, end_ms=1500, text="1 < 2 & 3 --> 4"),
            Segment(speaker_id="b", start_ms=2000, end_ms=3000, text="ok"),
        ],
    )
    name, text = written(tmp_path, "vtt", t)
    assert name.endswith(".vtt")
    assert text == (
        "WEBVTT\n\n"
        "00:00:00.000 --> 00:00:01.500\n<v A&lt;b&gt; &amp; Co>1 &lt; 2 &amp; 3 --&gt; 4\n\n"
        "00:00:02.000 --> 00:00:03.000\n<v Bo>ok\n"
    )


def test_vtt_default_transcript(tmp_path):
    _, text = written(tmp_path, "vtt")
    assert text.startswith("WEBVTT\n\n00:00:01.000 --> 00:00:04.000\n<v Alex>Hello everyone.\n\n")
    assert "<v Speaker 1>Can you hear me?" in text


def test_txt_header_and_lines(tmp_path):
    name, text = written(tmp_path, "txt")
    assert name == "2026-12-03 1405 meet Weekly sync.txt"
    assert text == (
        "Weekly sync\n"
        "Date: 2026-12-03\n"
        "Duration: 12min\n"
        "Participants: Alex, Anna, Speaker 1\n"
        "\n"
        "[00:00:01] Alex: Hello everyone. Let's start.\n"
        "[00:00:07] Anna: Hi Alex.\n"
        "[00:00:09] Speaker 1: Can you hear me?\n"
        "[00:00:11] Alex: Yes, loud and clear.\n"
    )


def test_txt_incomplete_marker_matches_markdown_frontmatter(tmp_path):
    _, text = written(tmp_path, "txt", make_transcript(incomplete=True))
    assert "\nIncomplete: true\n" in text
    assert "Incomplete" not in written(tmp_path / "b", "txt")[1]


def test_srt_and_vtt_have_no_incomplete_notice(tmp_path):
    for kind in ("srt", "vtt"):
        _, text = written(tmp_path / kind, kind, make_transcript(incomplete=True))
        assert "ncomplete" not in text


def test_aliases_and_unresolved_label_apply(tmp_path):
    _, text = written(tmp_path, "srt", aliases={"anna": "Anna K.", "speaker 1": "Участник 7"})
    assert "Anna K.: Hi Alex." in text
    assert "Участник 7: Can you hear me?" in text


def test_overlapping_segments_stay_separate_cues_in_start_order(tmp_path):
    t = make_transcript(
        speakers=[Speaker(id="a", name="A"), Speaker(id="b", name="B")],
        segments=[
            Segment(speaker_id="b", start_ms=2000, end_ms=5000, text="second"),
            Segment(speaker_id="a", start_ms=1000, end_ms=4000, text="first"),
            Segment(speaker_id="a", start_ms=4000, end_ms=4000, text="third\n\nline"),
            Segment(speaker_id="a", start_ms=6000, end_ms=7000, text="   "),
        ],
    )
    _, text = written(tmp_path, "srt", t)
    cues = [c.splitlines() for c in text.strip().split("\n\n")]
    assert [c[1:] for c in cues] == [
        ["00:00:01,000 --> 00:00:04,000", "A: first"],
        ["00:00:02,000 --> 00:00:05,000", "B: second"],
        ["00:00:04,000 --> 00:00:04,001", "A: third line"],
    ]


def test_same_speaker_keeps_input_order_on_equal_starts(tmp_path):
    t = make_transcript(
        speakers=[Speaker(id="a", name="A")],
        segments=[
            Segment(speaker_id="a", start_ms=1000, end_ms=3000, text="one"),
            Segment(speaker_id="a", start_ms=1000, end_ms=2000, text="two"),
        ],
    )
    _, text = written(tmp_path, "srt", t)
    assert text.index("A: one") < text.index("A: two")


def test_segment_of_unknown_speaker_uses_its_id(tmp_path):
    t = make_transcript(
        speakers=[],
        segments=[Segment(speaker_id="Speaker 3", start_ms=0, end_ms=1000, text="hi")],
    )
    assert "Speaker 3: hi" in written(tmp_path, "srt", t)[1]


def test_lone_surrogates_are_scrubbed(tmp_path):
    t = make_transcript(
        speakers=[Speaker(id="a", name="A")],
        segments=[Segment(speaker_id="a", start_ms=0, end_ms=1000, text="bad \ud800 text")],
    )
    for kind in ("srt", "vtt", "txt"):
        assert "bad � text" in written(tmp_path / kind, kind, t)[1]


def test_empty_transcript_renders(tmp_path):
    t = make_transcript(segments=[])
    assert written(tmp_path / "s", "srt", t)[1] == ""
    assert written(tmp_path / "v", "vtt", t)[1] == "WEBVTT\n"
    assert written(tmp_path / "t", "txt", t)[1].endswith("Participants: Alex, Anna, Speaker 1\n")


def test_txt_without_speakers_has_no_participants_line(tmp_path):
    t = make_transcript(speakers=[], segments=[])
    text = written(tmp_path, "txt", t)[1]
    assert "Participants" not in text
    assert text == "Weekly sync\nDate: 2026-12-03\nDuration: 12min\n"


def test_vtt_cues_are_never_zero_length(tmp_path):
    t = make_transcript(
        speakers=[Speaker(id="a", name="A")],
        segments=[Segment(speaker_id="a", start_ms=4000, end_ms=4000, text="blip")],
    )
    assert "00:00:04.000 --> 00:00:04.001\n<v A>blip" in written(tmp_path, "vtt", t)[1]


def test_settings_page_lists_new_types(client, auth):
    schema = client.get("/v1/settings", headers=auth).json()["schema"]
    assert {"srt", "vtt", "txt"} <= set(schema["$defs"]["OutputSettings"]["properties"]["type"]["enum"])
    assert set(OUTPUT_TYPES) == set(WRITERS)


def test_txt_header_is_russian_in_a_russian_transcript(tmp_path):
    t = make_transcript(language="ru", segments=[])
    text = written(tmp_path, "txt", t)[1]
    assert text.startswith("Weekly sync\nДата: 2026-12-03\nДлительность: 12min\nУчастники: ")
    assert "Date:" not in text
