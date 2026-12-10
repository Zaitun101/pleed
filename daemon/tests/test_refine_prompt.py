"""The refine prompt, the parsing of the model's answer and the call context handed to it."""

from __future__ import annotations

import pytest

from pleed.config import GlossaryEntry, Settings
from pleed.engines.base import EngineInfo
from pleed.model import CalendarInfo, Segment, Speaker, Transcript
from pleed.refine.glossary import call_context
from pleed.refine.prompt import CHUNK, Line, build_prompt, parse_answer
from pleed.refine.providers import ProviderError

TWO = [Line(1, "Anna", ["фаст сел работает", "fast sell работает"]), Line(2, "Me", ["угу", "Mm-hmm."])]
ONE = [Line(1, "Anna", ["фаст сел работает"]), Line(2, "Me", ["угу"])]


def test_chunk_size():
    assert CHUNK == 45


def test_parse_answer_with_prose_and_unknown_ids():
    assert parse_answer('Вот: [{"i":1,"t":"а"},{"i":9,"t":"x"}] готово', [1, 2]) == {1: "а"}


def test_parse_answer_code_fence_and_trailing_comma():
    raw = '```json\n[{"i": 1, "t": "а, б"},\n {"i": 2, "t": ""},]\n```'
    assert parse_answer(raw, [1, 2, 3]) == {1: "а, б", 2: ""}


def test_parse_answer_keeps_commas_inside_strings():
    assert parse_answer('[{"i": 1, "t": "да,]"},]', [1]) == {1: "да,]"}


def test_parse_answer_ignores_non_string_text_and_bad_items():
    raw = '[{"i":1,"t":5},{"i":2,"t":null},{"i":"3","t":"три"},{"t":"без номера"},"мусор",{"i":4,"t":"ок"}]'
    assert parse_answer(raw, [1, 2, 3, 4]) == {3: "три", 4: "ок"}


def test_parse_answer_bracket_in_prose_before_the_array():
    raw = 'Строки [1] и [2] разобраны:\n[{"i": 1, "t": "а"}]'
    assert parse_answer(raw, [1]) == {1: "а"}


def test_parse_answer_empty_array_is_a_valid_answer():
    assert parse_answer("[]", [1, 2]) == {}


@pytest.mark.parametrize("raw", ["", "нет массива", "[1, 2, 3]", '{"i": 1, "t": "а"}', '[{"i": 1, "t": '])
def test_parse_answer_garbage_raises_bad_output(raw):
    with pytest.raises(ProviderError) as err:
        parse_answer(raw, [1])
    assert err.value.code == "bad_output"


def test_prompt_two_hypotheses_has_both_columns_and_engine_notes():
    p = build_prompt(TWO, ["mlx-whisper", "gigaam"], "ru", [], [])
    assert "id | speaker | A | B" in p
    assert "1 | Anna | фаст сел работает | fast sell работает" in p
    assert "invents short" in p and "Mm-hmm" in p
    assert "Russian" in p
    assert '{"i": <id>, "t": "<text>"}' in p


def test_prompt_one_hypothesis_has_no_B_column():
    p = build_prompt(ONE, ["gigaam"], "ru", [], [])
    assert "(id | speaker | A):\n" in p
    assert "1 | Anna | фаст сел работает\n" in p
    assert "| B" not in p and "A or B" not in p and "B's" not in p
    assert "Mm-hmm" in p  # the engine note of A stays
    assert "Do not paraphrase" in p


def test_prompt_accepts_engine_info_and_unknown_engines_get_no_note():
    info = EngineInfo(name="mlx-whisper", kind="local", languages="*", platforms=["any"])
    p = build_prompt(TWO, [info, "some-cloud"], "en", [], [])
    assert "invents short" in p
    assert "writes Russian" not in p  # no note for the second engine
    assert "English" in p and "Russian" not in p


def test_prompt_without_language_does_not_name_one():
    p = build_prompt(ONE, ["x"], None, [], [])
    assert "Russian" not in p and "None" not in p


def test_prompt_lists_glossary_variants_and_context():
    glossary = [
        GlossaryEntry(term="Fast Sell", variants=["фаст сел", "фастсел"]),
        GlossaryEntry(term="Grafana"),
    ]
    p = build_prompt(TWO, ["mlx-whisper", "gigaam"], "ru", glossary, ["Глеб", "Weekly sync"])
    assert "Fast Sell (слышится как: фаст сел, фастсел)\n" in p
    assert "\nGrafana\n" in p
    assert "Также в этом звонке: Глеб, Weekly sync" in p


def test_prompt_without_glossary_or_context_has_no_empty_section():
    p = build_prompt(TWO, ["mlx-whisper", "gigaam"], "ru", [], [])
    assert "Glossary" not in p and "Также в этом звонке" not in p


def test_prompt_keeps_one_line_per_segment_whatever_the_text():
    lines = [Line(7, "A | B", ["первая\nвторая", "a | b"])]
    p = build_prompt(lines, ["mlx-whisper", "gigaam"], "ru", [GlossaryEntry(term="x\ny")], ["c\nd"])
    assert "7 | A / B | первая вторая | a / b" in p
    assert "x y" in p and "c d" in p


def make_transcript(**changes) -> Transcript:
    fields = {
        "session_id": "s-1",
        "platform": "meet",
        "title": "Weekly sync",
        "meeting_code": "abc",
        "started_at": 0,
        "speakers": [
            Speaker(id="me", name="Zed", is_self=True, attribution="stream"),
            Speaker(id="anna", name="Anna", attribution="signal"),
            Speaker(id="g", name="Gleb", attribution="signal"),
            Speaker(id="x", name="Участник 1", attribution="unresolved"),
            Speaker(id="y", name="Speaker 2", attribution="unresolved"),
            Speaker(id="unattributed", name="Неопознанные", attribution="mixed"),
            Speaker(id="o", name="Anna + Gleb", attribution="overlap", members=["anna", "g"]),
        ],
        "segments": [Segment(speaker_id="me", start_ms=0, end_ms=1, text="x")],
    }
    return Transcript(**{**fields, **changes})


def test_call_context_includes_calendar_and_aliases():
    t = make_transcript(
        calendar=CalendarInfo(
            label="Work", event_title="Fast Sell sync", invitees=["Anna", "Boris K", "boris@x.io"]
        )
    )
    s = Settings()
    s.general.own_name = "Zaitun"
    s.aliases = {"Gleb": "Глеб", "anna": "Anna"}
    ctx = call_context(t, s)
    assert ctx[0] == "Zaitun"
    assert set(ctx) == {"Zaitun", "Глеб", "Anna", "Zed", "Fast Sell sync", "Boris K", "boris@x.io"}
    assert len(ctx) == len({c.casefold() for c in ctx})  # deduped
    assert "Участник 1" not in ctx and "Speaker 2" not in ctx
    assert "Неопознанные" not in ctx and "Anna + Gleb" not in ctx


def test_call_context_empty_without_names():
    t = make_transcript(
        speakers=[
            Speaker(id="x", name="Speaker 1", attribution="unresolved"),
            Speaker(id="me", name="Me", is_self=True, attribution="stream"),
        ]
    )
    assert call_context(t, Settings()) == []


def test_prompt_whisper_first_keeps_the_literal_b_rules():
    p = build_prompt(TWO, ["mlx-whisper", "gigaam"], "ru", [], [])
    assert "prefer B's literal wording" in p
    assert "«Спасибо.» in A with a reaction in B is the reaction" in p


@pytest.mark.parametrize("engines", [["gigaam", "mlx-whisper"], ["gigaam", "deepgram"], ["a", "b"]])
def test_prompt_without_whisper_as_a_uses_generic_merge_rules(engines):
    p = build_prompt(TWO, engines, "ru", [], [])
    assert "B's literal" not in p and "in A with a reaction in B" not in p
    assert "Pick per word/phrase from A or B" in p
    assert "never turned into a sign-off like «Спасибо.»" in p


@pytest.mark.parametrize("name", ["mlx-whisper", "faster-whisper", "openai", "groq"])
def test_whisper_family(name):
    from pleed.refine.prompt import WHISPER_FAMILY

    assert name in WHISPER_FAMILY
    assert "gigaam" not in WHISPER_FAMILY and "deepgram" not in WHISPER_FAMILY


@pytest.mark.parametrize("lines", [TWO, ONE])
def test_prompt_keeps_said_words_numbers_and_word_forms(lines):
    p = build_prompt(lines, ["mlx-whisper", "gigaam"], "ru", [], [])
    assert "self-correction" in p
    assert "never compute, join, round or reconcile" in p and "«63%, ой, 67%»" in p
    assert "stays in Cyrillic with its case ending" in p and "«на свопе»" in p
    assert "never translated or russified" in p
    assert "Never expand a short name" in p
    assert "English product names in Latin" not in p


def test_prompt_two_hypotheses_says_one_recogniser_skips_words():
    p = build_prompt(TWO, ["mlx-whisper", "gigaam"], "ru", [], [])
    assert "Words that one hypothesis has and the other lacks" in p
    assert "«The.»" in p  # what may still be dropped, in the call's terms


def test_prompt_rules_for_other_languages_have_no_russian_examples():
    p = build_prompt(TWO, ["mlx-whisper", "gigaam"], "en", [], [])
    assert "«63, sorry, 67»" in p and "keeps that language's spelling and grammar" in p
    assert "Cyrillic" not in p and "свопе" not in p and "ой" not in p


def test_prompt_glossary_is_a_spelling_hint_not_a_style():
    p = build_prompt(TWO, ["mlx-whisper", "gigaam"], "ru", [GlossaryEntry(term="Swap")], [])
    assert "never replace a word the speaker said in another form or language" in p
