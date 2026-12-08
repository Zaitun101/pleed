"""The per-segment guard: it decides, for each segment alone, whether the LLM's answer is trusted."""

from __future__ import annotations

import pytest

from pleed.config import GlossaryEntry
from pleed.refine.glossary import vocabulary
from pleed.refine.guard import judge, words


def test_words_lowercases_folds_yo_and_splits_hyphens_and_punctuation():
    assert words("Ёлка, A/B-тест: «Fast Sell»!") == ["елка", "a", "b", "тест", "fast", "sell"]
    assert words("don't — stop…") == ["don't", "stop"]
    assert words("  ") == []


def test_vocabulary_has_terms_variants_and_context():
    glossary = [GlossaryEntry(term="Fast Sell", variants=["фаст сел"])]
    assert vocabulary(glossary, ["Глеб Иванов"]) == {"fast", "sell", "фаст", "сел", "глеб", "иванов"}


def test_guard_accepts_restored_glossary_term():
    v = judge(["фаст сел работает", "fast sell работает"], "Fast Sell работает.", {"fast", "sell"})
    assert v.accepted and v.text == "Fast Sell работает."
    assert v.novel == []


def test_guard_accepts_term_from_vocabulary_when_no_hypothesis_has_it():
    v = judge(
        ["мы катим на сапрем валуес", "мы катим на супрем валюс"],
        "Мы катим на Supreme Values.",
        {"supreme", "values"},
    )
    assert v.accepted and v.text == "Мы катим на Supreme Values."


def test_guard_rejects_invented_sentence():
    v = judge(["да", "да"], "Да, я завтра всё отправлю Глебу.", set())
    assert not v.accepted and v.text == "да"
    assert v.novel == ["я", "завтра", "все", "отправлю", "глебу"]


def test_guard_rejects_many_novel_words_even_when_length_is_fine():
    hyps = ["мы выкатили фикс вчера вечером на прод"]
    v = judge(hyps, "Мы выкатили релиз сегодня утром на стейджинг", set())
    assert not v.accepted and v.text == hyps[0]
    assert v.novel == ["релиз", "сегодня", "утром", "стейджинг"]


def test_guard_tolerates_a_few_novel_words_in_a_long_segment():
    hyps = ["мы выкатили фикс вчера вечером на прод и потом смотрели графики до ночи"]
    v = judge(hyps, "Мы выкатили фикс вчера вечером на прод, и потом смотрели графики до самой ночи.", set())
    assert v.accepted and v.novel == ["самой"]


def test_guard_two_novel_words_are_not_enough_to_reject():
    v = judge(["ну это"], "Ну это да, так.", set())
    assert v.accepted and v.novel == ["да", "так"]


def test_guard_rejects_answer_much_longer_than_any_hypothesis():
    vocab = {"а", "б", "в", "г", "д", "е", "ж", "з", "и", "к"}
    v = judge(["а б"], "а б в г д е ж з и к", vocab)  # 10 words > 1.5 * 2 + 3
    assert not v.accepted and v.text == "а б"
    assert v.novel == []


def test_guard_length_limit_uses_the_longest_hypothesis():
    vocab = set("абвгдеж")
    v = judge(["а", "а б в г д"], "а б в г д е ж", vocab)  # 7 <= 1.5 * 5 + 3
    assert v.accepted


def test_guard_rejects_emptying_real_speech():
    v = judge(["мы выкатили фикс вчера вечером", ""], "", set())
    assert not v.accepted and v.text == "мы выкатили фикс вчера вечером"


def test_guard_accepts_emptying_a_short_invented_sign_off():
    v = judge(["Спасибо.", "угу"], "", set())
    assert v.accepted and v.text == ""


def test_guard_empty_limit_is_three_words_in_every_hypothesis():
    assert judge(["да да да", ""], "", set()).accepted
    assert not judge(["да да да да", "да"], "", set()).accepted


def test_guard_punctuation_only_answer_counts_as_empty():
    assert judge(["угу"], "…", set()).accepted
    assert not judge(["мы выкатили фикс вчера вечером"], "…", set()).accepted


def test_guard_missing_line_keeps_main():
    v = judge(["", "вторая гипотеза", "третья"], None, set())
    assert not v.accepted and v.text == "вторая гипотеза"  # first non-empty, main first
    assert judge(["главная", "вторая"], None, set()).text == "главная"
    assert judge(["", ""], None, set()).text == ""


@pytest.mark.parametrize("answer", ["  Да.  ", "Да."])
def test_guard_accepted_text_is_stripped(answer):
    assert judge(["да"], answer, set()).text == "Да."


def test_guard_refuses_any_answer_when_no_hypothesis_has_words():
    # nothing was heard: a model that writes even one word there invents it
    v = judge(["", ""], "Спасибо.", set())
    assert not v.accepted and v.text == ""
    assert not judge(["", "…"], "Спасибо.", set()).accepted
    assert not judge(["", ""], "Fast Sell", {"fast", "sell"}).accepted
    assert judge(["", ""], "", set()).accepted  # an empty answer for nothing heard is fine


def test_guard_collapses_newlines_and_runs_of_spaces_in_an_accepted_answer():
    v = judge(["мы выкатили фикс вчера"], "Мы выкатили\nфикс   вчера.", set())
    assert v.accepted and v.text == "Мы выкатили фикс вчера."
