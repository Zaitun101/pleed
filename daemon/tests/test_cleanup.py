"""Text clean-up: Whisper's stock outputs on non-speech and decoding loops."""

from __future__ import annotations

import pytest

from pleed.pipeline.cleanup import HALLUCINATIONS, clean, clean_counted, collapse_repeats, is_reaction


def test_cleanup_drops_hallucination_ru_en():
    assert clean("Продолжение следует...", "ru") == ""
    assert clean("Субтитры сделал DimaTorzok", "ru") == ""
    assert clean("Thanks for watching!", "en") == ""
    assert clean("Please SUBSCRIBE to my channel", "en") == ""
    assert clean("Subtitles by the Amara.org community", "en") == ""


def test_real_speech_is_kept():
    assert clean("Давайте начнём встречу.", "ru") == "Давайте начнём встречу."
    assert clean("Let's start the meeting.", "en") == "Let's start the meeting."
    assert clean("  too   many   spaces ", "en") == "too many spaces"


def test_only_the_hallucinated_sentence_is_dropped():
    assert clean("Всё понятно. Спасибо за просмотр! Идём дальше.", "ru") == "Всё понятно. Идём дальше."


def test_language_selects_the_phrase_list():
    assert clean("Thanks for watching", "ru") == "Thanks for watching"  # an English phrase in a Russian call
    assert clean("Продолжение следует", "en") == "Продолжение следует"
    for language in (None, "auto", "de"):  # unknown language: every list applies
        assert clean("Thanks for watching", language) == ""
        assert clean("Продолжение следует", language) == ""


@pytest.mark.parametrize(
    ("text", "language"),
    [
        ("We lost 200 subscribers.", "en"),
        ("Please make sure you subscribe to the newsletter.", "en"),
        ("The subtitles are wrong on this slide.", "en"),
        ("Включи субтитры, пожалуйста.", "ru"),
        ("Давай включим субтитры на созвоне.", "ru"),
    ],
)
def test_real_sentences_with_a_trigger_word_are_kept(text, language):
    assert clean(text, language) == text


def test_bare_trigger_word_is_dropped_only_as_the_whole_sentence():
    assert clean("Subscribe.", "en") == ""
    assert clean("Субтитры", "ru") == ""
    assert clean("Подписывайтесь!", "ru") == ""
    assert clean("Subscribe now and see", "en") == "Subscribe now and see"


def test_clean_counted_reports_dropped_sentences():
    text, dropped = clean_counted("Всё понятно. Спасибо за просмотр! Продолжение следует...", "ru")
    assert (text, dropped) == ("Всё понятно.", 2)
    assert clean_counted("Nothing to drop here.", "en") == ("Nothing to drop here.", 0)


def test_hallucination_phrases_are_anchored_regexes():
    for patterns in HALLUCINATIONS.values():
        assert all(p.pattern.startswith("\\b") for p in patterns)


def test_collapse_repeats():
    assert collapse_repeats("да да да да да") == "да да да"
    assert collapse_repeats("да да да") == "да да да"
    assert collapse_repeats("итак города города города города дальше") == "итак города города города дальше"
    assert collapse_repeats("ну что ну что ну что ну что ну что") == "ну что ну что ну что"
    assert collapse_repeats("") == ""


@pytest.mark.parametrize("max_rep", [1, 2])
def test_collapse_repeats_max_rep(max_rep):
    assert collapse_repeats("a a a a", max_rep) == " ".join(["a"] * max_rep)


def test_clean_collapses_loops():
    assert clean("да да да да да да", "ru") == "да да да"


@pytest.mark.parametrize(
    "text",
    ["Угу.", "Ага, понял.", "Да-да-да.", "М-м-м.", "Mm-hmm.", "Okay.", "Спасибо.", "Ну да.", "Ммм, хорошо."],
)
def test_reactions(text):
    assert is_reaction(text)


@pytest.mark.parametrize(
    "text",
    ["", "Нет.", "Прикольно.", "Да, давай завтра.", "Спасибо за отчёт.", "Угу, ага, да, понял, ок."],
)
def test_not_reactions(text):
    assert not is_reaction(text)
