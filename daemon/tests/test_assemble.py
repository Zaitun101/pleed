"""Pieces of one speaker merged into utterances for the STT engine."""

from __future__ import annotations

import numpy as np
import pytest

from pleed.model import Segment
from pleed.pipeline import assemble
from pleed.pipeline.assemble import SR, Span, Utterance, group
from pleed.pipeline.timeline import UNATTRIBUTED_ID, Participant

T0 = 1_796_292_930_000


def piece(start_s: float, dur_s: float):
    w0 = T0 + start_s * 1000
    return (w0, w0 + dur_s * 1000, Span.of(np.ones(int(dur_s * SR), np.float32)))


def test_constants_are_the_v1_values():
    assert (assemble.MERGE_GAP_S, assemble.MAX_UTT_S, assemble.MIN_UTT_S) == (1.2, 28.0, 0.35)


def test_close_pieces_merge_with_the_gap_as_silence():
    utts = group([piece(0, 2.0), piece(2.5, 1.0)], "anna")
    assert len(utts) == 1
    u = utts[0]
    assert isinstance(u, Utterance) and u.speaker_id == "anna"
    assert u.w0 == T0 and u.w1 == T0 + 3500
    assert u.n_samples == int(3.5 * SR)
    assert u.read()[int(2.2 * SR)] == 0.0  # silence between the two pieces
    assert u.speech_s == 3.0  # speech time excludes the gap


def test_far_pieces_stay_apart_and_input_order_does_not_matter():
    utts = group([piece(10, 1.0), piece(0, 1.0)], "anna")
    assert [(u.w0 - T0) for u in utts] == [0, 10_000]


def test_utterance_is_capped_at_28_seconds():
    utts = group([piece(i * 10, 10.0) for i in range(4)], "anna")  # back to back: 40 s of speech
    assert len(utts) == 2
    assert all(u.w1 - u.w0 < 28_000 for u in utts)


def test_too_short_utterances_are_dropped():
    assert group([piece(0, 0.3)], "anna") == []
    assert len(group([piece(0, 0.4)], "anna")) == 1


def test_one_long_piece_is_split_into_utterances_under_the_cap():
    utts = group([piece(0, 60.0)], "anna")
    assert len(utts) >= 3
    assert all(u.w1 - u.w0 < 28_000 and u.n_samples < 28 * SR for u in utts)
    assert utts[0].w0 == T0 and utts[-1].w1 == T0 + 60_000
    assert sum(u.n_samples for u in utts) == 60 * SR  # nothing lost, nothing repeated
    assert all(a.w1 == b.w0 for a, b in zip(utts, utts[1:], strict=False))
    assert sum(u.speech_s for u in utts) == pytest.approx(60.0)


def test_a_long_piece_is_cut_at_its_quietest_moment():
    audio = np.ones(60 * SR, np.float32)
    audio[int(25 * SR) : int(25.2 * SR)] = 0.0  # a pause inside the last seconds before the cap
    w0 = float(T0)
    utts = group([(w0, w0 + 60_000, Span.of(audio))], "anna")
    assert 25_000 <= utts[0].w1 - T0 <= 25_200  # inside the pause


def test_a_piece_exactly_at_the_cap_is_split_and_one_below_is_not():
    assert len(group([piece(0, 27.9)], "anna")) == 1
    assert len(group([piece(0, 28.0)], "anna")) == 2


def test_overlapping_pieces_are_trimmed_not_repeated():
    a = piece(0, 3.0)
    b = piece(2.0, 3.0)  # overlaps the first by 1 s
    [u] = group([a, b], "anna")
    assert u.w0 == T0 and u.w1 == T0 + 5000
    assert u.n_samples == 5 * SR  # not 6 s
    assert u.speech_s == pytest.approx(5.0)  # not 6 s


def test_a_piece_inside_the_previous_one_adds_nothing():
    [u] = group([piece(0, 5.0), piece(1.0, 2.0)], "anna")
    assert u.n_samples == 5 * SR and u.speech_s == pytest.approx(5.0)


def test_utterance_audio_is_read_only_on_demand():
    """Pieces refer to the stream; ``group`` reads nothing but a split's search window, and an
    utterance's audio exists only while ``read`` is being used."""

    class Counting:
        def __init__(self):
            self.read = 0

        def samples(self, a, b):
            self.read += b - a
            return np.full(b - a, 0.5, np.float32)

    src = Counting()
    pieces = [
        (T0, T0 + 2000.0, Span(src, 0, 2 * SR)),
        (T0 + 2500.0, T0 + 3500.0, Span(src, int(2.5 * SR), int(3.5 * SR))),
    ]
    [u] = group(pieces, "anna")
    assert src.read == 0
    audio = u.read()
    assert len(audio) == int(3.5 * SR) and src.read == 3 * SR
    assert audio[int(2.2 * SR)] == 0.0 and audio[0] == 0.5


def test_a_split_reads_only_its_search_window():
    class Counting:
        def __init__(self):
            self.read = 0

        def samples(self, a, b):
            self.read += b - a
            return np.ones(b - a, np.float32)

    src = Counting()
    utts = group([(float(T0), T0 + 600_000.0, Span(src, 0, 600 * SR))], "anna")  # 10 min, one region
    assert len(utts) > 20
    assert src.read < 6 * SR * len(utts)  # a few seconds per cut, never the whole region


# ---- overlap and unattributed speakers (mixed lanes) ----

OVERLAP_ID = "overlap:anna+boris"


def seg(pid: str, start_ms: int) -> Segment:
    return Segment(speaker_id=pid, start_ms=start_ms, end_ms=start_ms + 1000, text="x")


def people(**extra: Participant) -> dict[str, Participant]:
    base = {
        "anna": Participant("anna", "Anna", False, "mixed"),
        "boris": Participant("boris", "Boris", False, "mixed"),
        OVERLAP_ID: Participant(OVERLAP_ID, None, False, "overlap", ("anna", "boris")),
        UNATTRIBUTED_ID: Participant(UNATTRIBUTED_ID, None, False, "unresolved"),
    }
    return {**base, **extra}


def speakers_of(segments, participants=None, language="en"):
    return assemble.build_speakers(segments, participants or people(), own_name="", language=language)


def test_overlap_speaker_is_named_from_its_members():
    speakers = speakers_of([seg("anna", 0), seg(OVERLAP_ID, 2000)])
    overlap = next(s for s in speakers if s.id == OVERLAP_ID)
    assert (overlap.name, overlap.attribution, overlap.members) == (
        "Anna + Boris",
        "overlap",
        ["anna", "boris"],
    )
    assert overlap.is_self is False


def test_member_who_only_spoke_in_an_overlap_is_listed():
    speakers = speakers_of([seg(OVERLAP_ID, 0), seg("anna", 3000)])
    assert [(s.id, s.name) for s in speakers] == [
        ("anna", "Anna"),
        ("boris", "Boris"),
        (OVERLAP_ID, "Anna + Boris"),
    ]  # the members come at their first speech, in the overlap, before the group itself


def test_unresolved_member_is_numbered():
    group_id = "overlap:anna+src:x"
    parts = people(
        **{
            "src:x": Participant("src:x", None, False, "unresolved"),
            group_id: Participant(group_id, None, False, "overlap", ("anna", "src:x")),
        }
    )
    speakers = speakers_of(
        [seg("src:z", 0), seg(group_id, 2000)],
        {**parts, "src:z": Participant("src:z", None, False, "unresolved")},
    )
    names = {s.id: s.name for s in speakers}
    assert names["src:z"] == "Speaker 1" and names["src:x"] == "Speaker 2"
    assert names[group_id] == "Anna + Speaker 2"
    ru = {s.id: s.name for s in speakers_of([seg(group_id, 0)], parts, "ru")}
    assert ru[group_id] == "Anna + Участник 1"


def test_a_group_with_an_unresolved_first_member_reads_in_member_order():
    group_id = "overlap:anna+src:42"
    parts = people(
        **{
            "src:42": Participant("src:42", None, False, "unresolved"),
            group_id: Participant(group_id, None, False, "overlap", ("anna", "src:42")),
        }
    )
    assert speakers_of([seg(group_id, 0)], parts)[-1].name == "Anna + Speaker 1"


@pytest.mark.parametrize(
    ("language", "label"), [("en", "Unattributed"), ("ru", "Не определён"), ("auto", "Unattributed")]
)
def test_unattributed_label_localized(language, label):
    [speaker] = speakers_of([seg(UNATTRIBUTED_ID, 0)], language=language)
    assert (speaker.id, speaker.name, speaker.attribution) == (UNATTRIBUTED_ID, label, "unresolved")
    assert speaker.members == [] and assemble.UNATTRIBUTED_LABELS == {
        "en": "Unattributed",
        "ru": "Не определён",
    }


def test_unattributed_and_overlap_do_not_take_a_speaker_number():
    parts = people(**{"src:x": Participant("src:x", None, False, "unresolved")})
    speakers = speakers_of([seg(UNATTRIBUTED_ID, 0), seg(OVERLAP_ID, 1000), seg("src:x", 2000)], parts)
    assert {s.id: s.name for s in speakers}["src:x"] == "Speaker 1"


def test_overlap_and_unattributed_are_not_resolved():
    parts = people()
    assert not assemble.is_resolved(parts[OVERLAP_ID]) and not assemble.is_resolved(parts[UNATTRIBUTED_ID])
    assert assemble.is_resolved(parts["anna"])


def utt(speaker: str, start_s: float, dur_s: float, text: str, second: str | None = None) -> Utterance:
    w0 = T0 + start_s * 1000
    u = Utterance(speaker, w0, w0 + dur_s * 1000, [(0, Span.of(np.zeros(1, np.float32)))], dur_s)
    u.text = text
    u.second = second
    return u


def texts(utts) -> list[str]:
    return [seg.text for seg, _ in assemble.segments_of(utts, T0, "ru")[0]]


def test_a_reaction_under_someone_elses_speech_is_dropped():
    utts = [
        utt("a", 0, 10, "Длинная мысль первого человека."),
        utt("b", 3, 0.8, "Спасибо."),
        utt("b", 6, 1, "Угу."),
    ]
    pairs, dropped = assemble.segments_of(utts, T0, "ru")
    assert [seg.text for seg, _ in pairs] == ["Длинная мысль первого человека."]
    assert dropped == {"hallucinations": 0, "reactions": 2}


def test_a_reaction_on_its_own_is_kept():
    utts = [utt("a", 0, 3, "Ты придёшь?"), utt("b", 3.5, 0.6, "Да.")]
    assert texts(utts) == ["Ты придёшь?", "Да."]


def test_a_reaction_only_partly_under_speech_is_kept():
    utts = [utt("a", 0, 3, "Ты придёшь?"), utt("b", 2.7, 1.0, "Да.")]  # 0.3 s of 1 s covered
    assert texts(utts) == ["Ты придёшь?", "Да."]


def test_words_and_long_reactions_under_speech_are_kept():
    utts = [utt("a", 0, 10, "Говорю."), utt("b", 2, 1, "Нет."), utt("b", 4, 3, "Угу.")]
    assert texts(utts) == ["Говорю.", "Нет.", "Угу."]


def test_a_reaction_is_judged_against_speech_not_against_a_dropped_line():
    utts = [utt("a", 0, 5, "Продолжение следует..."), utt("b", 1, 1, "Угу.")]
    assert texts(utts) == ["Угу."]


def test_a_long_earlier_utterance_still_covers_a_late_reaction():
    utts = [utt("a", 0, 27, "Монолог."), utt("c", 1, 1, "Кстати."), utt("b", 25, 1, "Ага.")]
    assert texts(utts) == ["Монолог.", "Кстати."]


ENGINES = ("mlx-whisper", "gigaam")


def test_second_hypothesis_keeps_line_main_dropped():
    # main «Продолжение следует...» is a hallucination (cleaned to ""), the second engine heard real words
    utts = [utt("a", 0, 3, "Продолжение следует...", "Да, я посмотрю")]
    pairs, dropped = assemble.segments_of(utts, T0, "ru", engines=ENGINES)
    ((seg, _),) = pairs
    assert seg.text == "" and seg.hypotheses == {"mlx-whisper": "", "gigaam": "Да, я посмотрю"}
    assert dropped["hallucinations"] == 1


def test_hypotheses_hold_both_cleaned_texts_and_text_is_the_main_one():
    utts = [utt("a", 0, 3, " Привет, мир. ", "привет мир")]
    ((seg, _),) = assemble.segments_of(utts, T0, "ru", engines=ENGINES)[0]
    assert seg.text == "Привет, мир." and seg.hypotheses == {
        "mlx-whisper": "Привет, мир.",
        "gigaam": "привет мир",
    }


def test_a_missing_second_text_is_an_empty_hypothesis():
    ((seg, _),) = assemble.segments_of([utt("a", 0, 3, "Привет.")], T0, "ru", engines=ENGINES)[0]
    assert seg.hypotheses == {"mlx-whisper": "Привет.", "gigaam": ""}


def test_both_texts_empty_drops_the_utterance():
    assert assemble.segments_of([utt("a", 0, 3, "", "")], T0, "ru", engines=ENGINES)[0] == []


def test_no_engines_means_no_hypotheses():
    ((seg, _),) = assemble.segments_of([utt("a", 0, 3, "Привет.", "Привет")], T0, "ru")[0]
    assert seg.hypotheses is None


def reaction_under_speech(**kw):
    utts = [
        utt("a", 0, 10, "Длинная мысль первого человека."),
        utt("b", 3, 0.8, "Спасибо."),
        utt("b", 6, 1, "Угу."),
    ]
    return assemble.segments_of(utts, T0, "ru", **kw)


def test_reaction_under_speech_dropped_with_second_engine():
    pairs, dropped = reaction_under_speech(engines=ENGINES)
    assert [seg.text for seg, _ in pairs] == ["Длинная мысль первого человека."]
    assert dropped["reactions"] == 2


def test_a_reaction_is_judged_by_the_second_text_when_the_main_one_is_empty():
    # the main engine wrote nothing, the second heard «Угу.»: still a reaction under speech
    utts = [utt("a", 0, 10, "Длинная мысль.", "Длинная мысль"), utt("b", 3, 1, "", "Угу.")]
    pairs, dropped = assemble.segments_of(utts, T0, "ru", engines=ENGINES)
    assert [seg.speaker_id for seg, _ in pairs] == ["a"] and dropped["reactions"] == 1


def test_keep_reactions_keeps_covered_reaction():
    pairs, dropped = reaction_under_speech(keep_reactions=True)
    assert [seg.text for seg, _ in pairs] == ["Длинная мысль первого человека.", "Спасибо.", "Угу."]
    assert dropped["reactions"] == 0
