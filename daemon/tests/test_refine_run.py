"""The refine pass over one session: chunks, resume, the time cap, fallback, undo, outputs and hooks
once, glossary suggestions. The LLM is a scripted fake and the clock is the test's."""

from __future__ import annotations

import contextlib
import json
import re
from pathlib import Path

import pytest

from pleed import hooks, outputs
from pleed.config import GlossaryEntry, OutputSettings, Refine, Settings
from pleed.model import RefineInfo, Segment, Speaker, Transcript
from pleed.pipeline.run import TRANSCRIPT_FILENAME, write_transcript
from pleed.refine import run as refine_run
from pleed.refine import suggestions
from pleed.refine.providers import CodexProvider, ProviderError
from pleed.refine.run import PARTIAL_FILE, PENDING_FILE, refine_session

T0 = 1_796_292_930_000
LINE = re.compile(r"^(\d+) \| ")


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class FakeProvider:
    """Answers every line of a prompt from ``answers`` (segment index -> text); ``script`` replaces
    whole calls in order: an exception is raised, a string is returned as the raw answer."""

    label = "Claude Code"
    local = False
    model = "haiku"

    def __init__(self, answers=None, script=(), clock: Clock | None = None, step: float = 0.0) -> None:
        self.answers = answers if answers is not None else {}
        self.script = list(script)
        self.clock = clock
        self.step = step
        self.prompts: list[str] = []
        self.timeouts: list[float] = []

    def ids(self, prompt: str) -> list[int]:
        return [int(m.group(1)) for line in prompt.splitlines() if (m := LINE.match(line))]

    def complete(self, prompt: str, timeout_s: float) -> str:
        self.prompts.append(prompt)
        self.timeouts.append(timeout_s)
        if self.clock is not None:
            self.clock.t += self.step
        if self.script:
            action = self.script.pop(0)
            if isinstance(action, BaseException):
                raise action
            if isinstance(action, str):
                return action
        return json.dumps(
            [{"i": i, "t": self.answers.get(i, "")} for i in self.ids(prompt)], ensure_ascii=False
        )


class NoCalls:
    label = "Claude Code"
    local = False
    model = "haiku"

    def complete(self, prompt: str, timeout_s: float) -> str:
        raise AssertionError("the provider must not be asked")


def main_text(i: int) -> str:
    return f"фаст сел номер {i}"


def second_text(i: int) -> str:
    return f"fast sell номер {i}"


def fixed(i: int) -> str:
    return f"Fast Sell номер {i}."


ALL_FIXED = {i: fixed(i) for i in range(200)}


def make_transcript(n: int = 100, *, second: str = "mlx-whisper", language: str | None = "ru", **changes):
    segments = []
    for i in range(n):
        hyps = {"gigaam": main_text(i), second: second_text(i)} if second else None
        segments.append(
            Segment(
                speaker_id="anna" if i % 2 == 0 else "me",
                start_ms=i * 1000,
                end_ms=i * 1000 + 800,
                text=main_text(i),
                hypotheses=hyps,
            )
        )
    fields = {
        "session_id": "meet-20261203T101530-k3x7",
        "platform": "meet",
        "title": "Weekly",
        "meeting_code": "abc-defg-hij",
        "started_at": T0,
        "ended_at": T0 + n * 1000,
        "language": language,
        "engine": "gigaam",
        "second_engine": second,
        "speakers": [
            Speaker(id="anna", name="Anna", attribution="stream"),
            Speaker(id="me", name="Zaitun", is_self=True, attribution="stream"),
        ],
        "segments": segments,
        "coverage": 1.0,
    }
    return Transcript(**{**fields, **changes})


@pytest.fixture
def session(tmp_path) -> Path:
    d = tmp_path / "sessions" / "meet-20261203T101530-k3x7"
    d.mkdir(parents=True)
    write_transcript(d, make_transcript())
    (d / PENDING_FILE).touch()
    return d


def make_settings(tmp_path: Path, **refine) -> Settings:
    return Settings(
        outputs=[
            OutputSettings(type="markdown", dir=str(tmp_path / "out")),
            OutputSettings(type="json", dir=str(tmp_path / "out")),
        ],
        refine=Refine(enabled=True, **refine),
    )


@pytest.fixture
def calls(monkeypatch):
    """What reached the outputs and the hooks: one transcript per call."""
    seen: dict[str, list[Transcript]] = {"outputs": [], "hooks": []}
    write_all = outputs.write_all

    def outputs_spy(transcript, settings, manifest=None):
        seen["outputs"].append(transcript)
        return write_all(transcript, settings, manifest)

    def hooks_spy(transcript, written, settings, **kwargs):
        seen["hooks"].append(transcript)
        return []

    monkeypatch.setattr(outputs, "write_all", outputs_spy)
    monkeypatch.setattr(refine_run.hooks, "run_all", hooks_spy)
    return seen


def stored(session: Path) -> Transcript:
    return Transcript.model_validate_json((session / TRANSCRIPT_FILENAME).read_text(encoding="utf-8"))


def markdown(written: list[Path]) -> str:
    return next(p for p in written if p.suffix == ".md").read_text(encoding="utf-8")


def payload_refined(transcript: Transcript, settings: Settings) -> bool:
    return hooks._payload(transcript, [], settings)["refined"]


# ---- the whole pass ---------------------------------------------------------------------------


def test_refine_all_chunks_refined(session, tmp_path, calls):
    settings = make_settings(tmp_path)
    provider = FakeProvider(ALL_FIXED)
    transcript, written, results = refine_session(
        session, settings, "refine", provider=provider, clock=Clock()
    )
    assert len(provider.prompts) == 3  # 100 segments, chunks of 45
    info = transcript.refine
    assert info.status == "refined" and info.reason is None
    assert (info.chunks, info.chunks_done, info.edits, info.guarded) == (3, 3, 100, 0)
    assert info.provider == "Claude Code" and info.model == "haiku"
    assert all(seg.refined and seg.text == fixed(i) for i, seg in enumerate(transcript.segments))
    assert stored(session) == transcript
    assert len(calls["outputs"]) == 1 and len(calls["hooks"]) == 1
    assert payload_refined(calls["hooks"][0], settings) is True
    md = markdown(written)
    assert "Fast Sell номер 7." in md and "фаст сел" not in md
    assert "Улучшено ИИ (haiku через Claude Code), 100 правок" in md
    assert not (session / PENDING_FILE).exists()
    assert (session / PARTIAL_FILE).exists()  # kept until a full re-transcription drops it
    assert results == []


def test_prompt_puts_the_whisper_text_first_and_names_speakers(session, tmp_path, calls):
    provider = FakeProvider(ALL_FIXED)
    refine_session(session, make_settings(tmp_path), "refine", provider=provider, clock=Clock())
    first = provider.prompts[0]
    assert "0 | Anna | fast sell номер 0 | фаст сел номер 0" in first
    assert "1 | Zaitun | fast sell номер 1 | фаст сел номер 1" in first
    assert "A = mlx-whisper" in first and "prefer B's literal" in first
    assert provider.ids(first) == list(range(45))
    assert provider.ids(provider.prompts[2]) == list(range(90, 100))


def test_chunks_follow_time_order_not_list_order(tmp_path, calls):
    d = tmp_path / "s"
    d.mkdir()
    t = make_transcript(3)
    t.segments.reverse()  # index 0 is the last in time
    write_transcript(d, t)
    provider = FakeProvider({0: "Fast Sell номер 2.", 1: "Fast Sell номер 1.", 2: "Fast Sell номер 0."})
    refine_session(d, make_settings(tmp_path), "refine", provider=provider, clock=Clock())
    assert provider.ids(provider.prompts[0]) == [2, 1, 0]


def test_cap_hit_gives_partial_and_keeps_done_chunks(session, tmp_path, calls):
    clock = Clock()
    settings = make_settings(tmp_path, timeout_s=60)
    provider = FakeProvider(ALL_FIXED, clock=clock, step=61)
    transcript, written, _ = refine_session(session, settings, "refine", provider=provider, clock=clock)
    assert len(provider.prompts) == 1
    info = transcript.refine
    assert info.status == "partial" and (info.chunks, info.chunks_done) == (3, 1)
    assert info.reason == "лимит времени" and info.edits == 45
    assert [s.text for s in transcript.segments[:45]] == [fixed(i) for i in range(45)]
    assert [s.text for s in transcript.segments[45:]] == [main_text(i) for i in range(45, 100)]
    assert not any(s.refined for s in transcript.segments[45:])
    assert len(calls["outputs"]) == 1 and len(calls["hooks"]) == 1
    assert payload_refined(calls["hooks"][0], settings) is True
    assert (
        "Улучшено ИИ частично (haiku через Claude Code), 45 правок; 2 из 3 частей без ИИ (лимит времени)"
        in (markdown(written))
    )


def test_a_three_hour_call_with_a_slow_provider_keeps_what_it_got(tmp_path, calls):
    d = tmp_path / "long"
    d.mkdir()
    write_transcript(d, make_transcript(2000))
    clock = Clock()
    provider = FakeProvider({i: fixed(i) for i in range(2000)}, clock=clock, step=125)
    settings = make_settings(tmp_path)  # the default cap, 30 min
    transcript, written, _ = refine_session(d, settings, "refine", provider=provider, clock=clock)
    info = transcript.refine
    assert (info.status, info.chunks, info.chunks_done) == ("partial", 45, 15)
    assert len(provider.prompts) == 15 and info.edits == 15 * 45
    assert len(calls["outputs"]) == 1 and len(calls["hooks"]) == 1
    assert "Fast Sell номер 0." in markdown(written) and main_text(1999) in markdown(written)


def test_cap_before_any_answer_falls_back_with_the_time_limit(session, tmp_path, calls):
    clock = Clock()
    provider = FakeProvider(
        ALL_FIXED, script=[ProviderError("timeout", "Claude Code did not answer")], clock=clock
    )
    provider.step = 61
    transcript, _, _ = refine_session(
        session, make_settings(tmp_path, timeout_s=60), "refine", provider=provider, clock=clock
    )
    # the chunk timed out because the cap came: that is the cap, not an error worth a retry
    assert len(provider.prompts) == 1
    assert transcript.refine.status == "fallback" and transcript.refine.reason == "лимит времени"


def test_chunk_timeout_never_runs_past_the_cap(session, tmp_path, calls):
    clock = Clock()
    provider = FakeProvider(ALL_FIXED, clock=clock, step=50)
    refine_session(session, make_settings(tmp_path, timeout_s=120), "refine", provider=provider, clock=clock)
    assert provider.timeouts[0] == min(refine_run.CHUNK_TIMEOUT_S, 120)
    assert provider.timeouts[1] == pytest.approx(70) and provider.timeouts[2] == pytest.approx(20)


def test_cap_reason_in_english_for_other_languages(tmp_path, calls):
    d = tmp_path / "s"
    d.mkdir()
    write_transcript(d, make_transcript(100, language=None))
    clock = Clock()
    provider = FakeProvider(ALL_FIXED, clock=clock, step=61)
    transcript, written, _ = refine_session(
        d, make_settings(tmp_path, timeout_s=60), "refine", provider=provider, clock=clock
    )
    assert transcript.refine.reason == "time limit"
    assert "Partly refined by AI (haiku via Claude Code), 45 edits; 2 of 3 parts without AI (time limit)" in (
        markdown(written)
    )


def test_permanent_error_falls_back_with_reason(session, tmp_path, calls):
    error = ProviderError("not_logged_in", "Claude Code is not logged in: Not logged in · Please run /login")
    provider = FakeProvider(ALL_FIXED, script=[error])
    settings = make_settings(tmp_path)
    transcript, written, _ = refine_session(session, settings, "refine", provider=provider, clock=Clock())
    assert len(provider.prompts) == 1
    info = transcript.refine
    assert info.status == "fallback" and info.reason == "Claude Code не залогинен"
    assert (info.chunks, info.chunks_done, info.edits) == (3, 0, 0)
    assert [s.text for s in transcript.segments] == [main_text(i) for i in range(100)]
    assert payload_refined(calls["hooks"][0], settings) is False
    assert "Без ИИ: Claude Code не залогинен" in markdown(written)
    assert "/login" not in markdown(written)  # the CLI's own words stay in the log
    assert len(calls["outputs"]) == 1 and len(calls["hooks"]) == 1


def test_permanent_error_after_a_chunk_keeps_it_as_partial(session, tmp_path, calls):
    provider = FakeProvider(ALL_FIXED, script=[None, ProviderError("quota", "usage limit")])
    transcript, _, _ = refine_session(
        session, make_settings(tmp_path), "refine", provider=provider, clock=Clock()
    )
    assert len(provider.prompts) == 2
    assert transcript.refine.status == "partial" and transcript.refine.chunks_done == 1
    assert transcript.refine.reason == "лимит исчерпан"


def test_provider_that_cannot_be_made_falls_back(session, tmp_path, calls, monkeypatch):
    def missing(refine):
        raise ProviderError("not_found", "Claude Code was not found: install it and run `claude` once")

    monkeypatch.setattr(refine_run, "make_provider", missing)
    transcript, written, _ = refine_session(session, make_settings(tmp_path), "refine", clock=Clock())
    assert transcript.refine.status == "fallback"
    assert transcript.refine.reason == "программа или адрес не найдены"
    assert "Без ИИ: программа или адрес не найдены" in markdown(written)


def test_transient_error_retried_once(session, tmp_path, calls):
    provider = FakeProvider(ALL_FIXED, script=[ProviderError("network", "could not connect")])
    transcript, _, _ = refine_session(
        session, make_settings(tmp_path), "refine", provider=provider, clock=Clock()
    )
    assert len(provider.prompts) == 4  # chunk 1 twice
    assert transcript.refine.status == "refined" and transcript.refine.reason is None


def test_a_chunk_that_fails_twice_stays_unrefined_and_the_rest_go_on(session, tmp_path, calls):
    script = [ProviderError("network", "could not connect"), "no json here at all"]
    provider = FakeProvider(ALL_FIXED, script=script)
    transcript, _, _ = refine_session(
        session, make_settings(tmp_path), "refine", provider=provider, clock=Clock()
    )
    assert len(provider.prompts) == 4
    info = transcript.refine
    # the reason is the error the chunk gave up on (the second attempt's)
    assert info.status == "partial" and info.chunks_done == 2 and info.reason == "непонятный ответ"
    assert [s.text for s in transcript.segments[:45]] == [main_text(i) for i in range(45)]
    assert transcript.segments[45].text == fixed(45)


def test_an_unexpected_exception_is_a_failed_chunk_not_a_crash(session, tmp_path, calls):
    provider = FakeProvider(ALL_FIXED, script=[RuntimeError("boom"), RuntimeError("boom")])
    transcript, _, _ = refine_session(
        session, make_settings(tmp_path), "refine", provider=provider, clock=Clock()
    )
    assert transcript.refine.status == "partial" and transcript.refine.chunks_done == 2
    assert transcript.refine.reason == "ошибка ИИ"


def test_failing_chunks_in_a_row_stop_the_pass(session, tmp_path, calls):
    errors = [ProviderError("network", "down")] * 10
    provider = FakeProvider(ALL_FIXED, script=errors)
    big = make_transcript(200)
    write_transcript(session, big)
    transcript, _, _ = refine_session(
        session, make_settings(tmp_path), "refine", provider=provider, clock=Clock()
    )
    # 5 chunks; three fail in a row (two tries each), the rest are not tried
    assert len(provider.prompts) == 2 * refine_run.MAX_FAILED_CHUNKS_IN_A_ROW
    assert transcript.refine.status == "fallback" and transcript.refine.reason == "нет связи"


def test_only_failures_in_a_row_stop_the_pass(session, tmp_path, calls):
    down = ProviderError("network", "down")
    # seven chunks: 1, 3 and 5 fail twice each, the others answer; never three failures in a row
    provider = FakeProvider({i: fixed(i) for i in range(300)}, script=[down, down, None] * 3)
    write_transcript(session, make_transcript(300))
    transcript, _, _ = refine_session(
        session, make_settings(tmp_path), "refine", provider=provider, clock=Clock()
    )
    assert len(provider.prompts) == 10
    assert transcript.refine.status == "partial" and transcript.refine.chunks_done == 4


def test_an_answer_equal_to_the_recognised_text_is_no_edit(tmp_path, calls):
    d = tmp_path / "s"
    d.mkdir()
    write_transcript(d, make_transcript(2))
    provider = FakeProvider({0: main_text(0), 1: fixed(1)})
    transcript, _, _ = refine_session(d, make_settings(tmp_path), "refine", provider=provider, clock=Clock())
    assert [s.refined for s in transcript.segments] == [False, True]
    assert transcript.refine.edits == 1 and transcript.refine.guarded == 0


@pytest.mark.parametrize(
    ("error", "ru", "en"),
    [
        (
            ProviderError("not_logged_in", "Codex is not logged in: 401"),
            "Codex не залогинен",
            "Codex is not logged in",
        ),
        (ProviderError("auth", "api.example refused the key (HTTP 401)"), "ключ отклонён", "key rejected"),
        (ProviderError("quota", "insufficient_quota: {...}"), "лимит исчерпан", "usage limit reached"),
        (
            ProviderError("not_found", "codex was not found"),
            "программа или адрес не найдены",
            "program or address not found",
        ),
        (ProviderError("network", "HTTP 503: <html>"), "нет связи", "no connection"),
        (
            ProviderError("timeout", "did not answer within 300 s"),
            "не ответил вовремя",
            "did not answer in time",
        ),
        (ProviderError("bad_output", "no JSON array"), "непонятный ответ", "unreadable answer"),
        (ProviderError("failed", "exited with code 2: Traceback ..."), "ошибка ИИ", "AI error"),
        (OSError("disk on fire"), "ошибка ИИ", "AI error"),
    ],
)
def test_reasons_are_plain_words_in_the_call_language(tmp_path, calls, error, ru, en):
    for language, expected in (("ru", ru), ("en", en)):
        d = tmp_path / language
        d.mkdir()
        write_transcript(d, make_transcript(3, language=language))
        provider = FakeProvider(ALL_FIXED, script=[error, error])
        provider.label = "Codex"
        transcript, _, _ = refine_session(
            d, make_settings(tmp_path), "refine", provider=provider, clock=Clock()
        )
        assert transcript.refine.status == "fallback" and transcript.refine.reason == expected


def test_a_recovered_error_does_not_hide_the_time_limit(session, tmp_path, calls):
    clock = Clock()
    # chunk 1: a network error, then an answer; chunk 2 answers past the cap
    provider = FakeProvider(ALL_FIXED, script=[ProviderError("network", "down")], clock=clock, step=25)
    transcript, _, _ = refine_session(
        session, make_settings(tmp_path, timeout_s=60), "refine", provider=provider, clock=clock
    )
    info = transcript.refine
    assert (info.status, info.chunks_done) == ("partial", 2)
    assert info.reason == "лимит времени"


def test_a_provider_factory_crash_falls_back(session, tmp_path, calls, monkeypatch):
    def broken(refine):
        raise KeyError("preset")

    monkeypatch.setattr(refine_run, "make_provider", broken)
    transcript, written, _ = refine_session(session, make_settings(tmp_path), "refine", clock=Clock())
    assert transcript.refine.status == "fallback" and transcript.refine.reason == "ошибка ИИ"
    assert len(calls["outputs"]) == 1 and len(calls["hooks"]) == 1


def test_a_model_lookup_crash_keeps_the_finished_pass(session, tmp_path, calls, monkeypatch):
    def broken(provider):
        raise OSError("cache dir is read-only")

    monkeypatch.setattr(refine_run, "model_of", broken)
    transcript, _, _ = refine_session(
        session, make_settings(tmp_path), "refine", provider=FakeProvider(ALL_FIXED), clock=Clock()
    )
    assert transcript.refine.status == "refined" and transcript.refine.model == ""
    assert transcript.refine.provider == "Claude Code" and len(calls["outputs"]) == 1


# ---- resume -----------------------------------------------------------------------------------


def test_resume_skips_chunks_in_partial_file(session, tmp_path, calls):
    first = FakeProvider(ALL_FIXED, script=[None, ProviderError("quota", "usage limit")])
    refine_session(session, make_settings(tmp_path), "refine", provider=first, clock=Clock())
    lines = (session / PARTIAL_FILE).read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["i"] for line in lines] == list(range(45))
    second = FakeProvider(ALL_FIXED)
    transcript, _, _ = refine_session(
        session, make_settings(tmp_path), "refine", provider=second, clock=Clock()
    )
    assert [second.ids(p) for p in second.prompts] == [list(range(45, 90)), list(range(90, 100))]
    assert transcript.refine.status == "refined" and transcript.refine.edits == 100
    assert transcript.refine.chunks_done == 3


def test_resume_after_a_crash_mid_write_reasks_only_the_torn_chunk(session, tmp_path, calls):
    provider = FakeProvider(ALL_FIXED, script=[None, ProviderError("quota", "usage limit")])
    refine_session(session, make_settings(tmp_path), "refine", provider=provider, clock=Clock())
    partial = session / PARTIAL_FILE
    partial.write_text(partial.read_text(encoding="utf-8")[:-15], encoding="utf-8")  # last line torn
    second = FakeProvider(ALL_FIXED)
    transcript, _, _ = refine_session(
        session, make_settings(tmp_path), "refine", provider=second, clock=Clock()
    )
    assert len(second.prompts) == 3  # chunk 1 lost a line: asked again
    entries = []
    for line in partial.read_text(encoding="utf-8").splitlines():
        with contextlib.suppress(ValueError):
            entries.append(json.loads(line)["i"])
    assert entries.count(0) == 2  # the first line after the torn one is readable
    assert transcript.refine.status == "refined"
    third = FakeProvider(ALL_FIXED)
    refine_session(session, make_settings(tmp_path), "refine", provider=third, clock=Clock())
    assert third.prompts == []  # the appends after the torn line are readable


def test_cached_answers_for_other_text_are_not_reused(session, tmp_path, calls):
    refine_session(
        session, make_settings(tmp_path), "refine", provider=FakeProvider(ALL_FIXED), clock=Clock()
    )
    changed = make_transcript(100)
    changed.segments[3].hypotheses["gigaam"] = "совсем другое"
    write_transcript(session, changed)  # a re-transcription the cache was not dropped for
    provider = FakeProvider(ALL_FIXED)
    refine_session(session, make_settings(tmp_path), "refine", provider=provider, clock=Clock())
    assert [provider.ids(p) for p in provider.prompts] == [list(range(45))]


def test_cached_guard_refusals_are_counted_again_on_resume(session, tmp_path, calls):
    answers = {**ALL_FIXED, 5: "Совершенно новая выдуманная фраза о погоде на завтра"}
    refine_session(session, make_settings(tmp_path), "refine", provider=FakeProvider(answers), clock=Clock())
    transcript, _, _ = refine_session(
        session, make_settings(tmp_path), "refine", provider=NoCalls(), clock=Clock()
    )
    assert transcript.refine.guarded == 1 and transcript.refine.edits == 99
    assert transcript.segments[5].text == main_text(5) and not transcript.segments[5].refined


# ---- plain and revert -------------------------------------------------------------------------


def test_revert_restores_main_text_and_reruns_hooks(session, tmp_path, calls):
    settings = make_settings(tmp_path)
    _, first_written, _ = refine_session(
        session, settings, "refine", provider=FakeProvider(ALL_FIXED), clock=Clock()
    )
    assert not (session / "streams").exists()  # no audio: undo works from transcript.json alone
    transcript, written, _ = refine_session(session, settings, "revert", provider=NoCalls(), clock=Clock())
    info = transcript.refine
    assert info.status == "reverted" and info.edits == 100
    assert [s.text for s in transcript.segments] == [main_text(i) for i in range(100)]
    assert not any(s.refined for s in transcript.segments)
    assert written == first_written  # the same files, rewritten
    assert "фаст сел номер 7" in markdown(written) and "Fast Sell" not in markdown(written)
    assert len(calls["hooks"]) == 2 and payload_refined(calls["hooks"][1], settings) is False
    # «Улучшить снова» takes the cached answers: no LLM call
    again, _, _ = refine_session(session, settings, "refine", provider=NoCalls(), clock=Clock())
    assert again.refine.status == "refined" and again.segments[7].text == fixed(7)


def test_plain_mode_without_a_reason_still_says_why(tmp_path, calls):
    """A fallback never reads «Без ИИ» with nothing after it."""
    d = tmp_path / "s"
    d.mkdir()
    write_transcript(d, make_transcript(2))
    transcript, _, _ = refine_session(d, make_settings(tmp_path), "plain", provider=NoCalls())
    assert transcript.refine.status == "fallback" and transcript.refine.reason == "ошибка ИИ"


def test_plain_mode_writes_the_recognised_text_without_asking(tmp_path, calls):
    d = tmp_path / "s"
    d.mkdir()
    t = make_transcript(3)
    t.segments[1] = t.segments[1].model_copy(
        update={"text": "", "hypotheses": {"gigaam": "", "mlx-whisper": "only whisper heard this"}}
    )
    write_transcript(d, t)
    (d / PENDING_FILE).touch()
    settings = make_settings(tmp_path)
    transcript, written, _ = refine_session(d, settings, "plain", provider=NoCalls(), reason="refine is off")
    assert transcript.refine.status == "fallback" and transcript.refine.reason == "refine is off"
    assert [s.text for s in transcript.segments] == [main_text(0), "only whisper heard this", main_text(2)]
    assert transcript.refine.edits == 0
    assert "Без ИИ: refine is off" in markdown(written)
    assert not (d / PENDING_FILE).exists()
    assert payload_refined(calls["hooks"][0], settings) is False


def test_unrefined_segment_with_empty_main_shows_the_second_text(tmp_path, calls):
    d = tmp_path / "s"
    d.mkdir()
    t = make_transcript(2)
    t.segments[1] = t.segments[1].model_copy(
        update={"text": "", "hypotheses": {"gigaam": "", "mlx-whisper": "угу"}}
    )
    write_transcript(d, t)
    provider = FakeProvider(script=[json.dumps([{"i": 0, "t": fixed(0)}], ensure_ascii=False)])  # no line 1
    transcript, _, _ = refine_session(d, make_settings(tmp_path), "refine", provider=provider, clock=Clock())
    assert transcript.segments[1].text == "угу" and not transcript.segments[1].refined
    assert transcript.refine.guarded == 1 and transcript.refine.edits == 1


# ---- what the pass may not touch ---------------------------------------------------------------


def test_speakers_and_times_untouched(session, tmp_path, calls):
    before = stored(session)
    weird = json.dumps(
        [{"i": i, "t": fixed(i), "speaker": "me", "start_ms": 0} for i in reversed(range(100))]
        + [{"i": 500, "t": "extra"}]
    )
    provider = FakeProvider(script=[weird, weird, weird])
    transcript, _, _ = refine_session(
        session, make_settings(tmp_path), "refine", provider=provider, clock=Clock()
    )
    assert len(transcript.segments) == len(before.segments)
    for old, new in zip(before.segments, transcript.segments, strict=True):
        assert (old.speaker_id, old.start_ms, old.end_ms) == (new.speaker_id, new.start_ms, new.end_ms)
        assert new.hypotheses == old.hypotheses
    assert transcript.speakers == before.speakers
    assert transcript.refine.edits == 100


def test_one_hypothesis_without_a_usable_second_engine(tmp_path, calls):
    d = tmp_path / "s"
    d.mkdir()
    t = make_transcript(2, second_engine="")
    for seg in t.segments:
        seg.hypotheses = {"gigaam": seg.text, "mlx-whisper": ""}
    write_transcript(d, t)
    provider = FakeProvider({0: fixed(0), 1: fixed(1)})
    refine_session(d, make_settings(tmp_path), "refine", provider=provider, clock=Clock())
    assert "(id | speaker | A):" in provider.prompts[0] and "| B" not in provider.prompts[0]
    assert "0 | Anna | фаст сел номер 0\n" in provider.prompts[0]


def test_without_hypotheses_the_recognised_text_is_kept_for_undo(tmp_path, calls):
    d = tmp_path / "s"
    d.mkdir()
    write_transcript(d, make_transcript(2, second=""))
    settings = make_settings(tmp_path)
    provider = FakeProvider({0: "Фаст сел номер 0.", 1: "Фаст сел номер 1."})
    refined, _, _ = refine_session(d, settings, "refine", provider=provider, clock=Clock())
    assert "(id | speaker | A):" in provider.prompts[0]
    assert refined.segments[0].text == "Фаст сел номер 0." and refined.segments[0].hypotheses == {
        "gigaam": main_text(0)
    }
    reverted, _, _ = refine_session(d, settings, "revert")
    assert [s.text for s in reverted.segments] == [main_text(0), main_text(1)]


def test_glossary_and_call_names_reach_the_prompt_and_the_guard(session, tmp_path, calls):
    settings = make_settings(tmp_path)
    settings.glossary = [GlossaryEntry(term="Дозорный", variants=["дозорны"])]
    answers = {**ALL_FIXED, 4: "Fast Sell номер 4, Дозорный."}
    provider = FakeProvider(answers)
    transcript, _, _ = refine_session(session, settings, "refine", provider=provider, clock=Clock())
    assert "Дозорный (слышится как: дозорны)" in provider.prompts[0]
    assert "Также в этом звонке:" in provider.prompts[0] and "Anna" in provider.prompts[0]
    assert transcript.segments[4].text == "Fast Sell номер 4, Дозорный."


def test_codex_model_names_the_slug_and_the_effort(monkeypatch):
    monkeypatch.setattr(refine_run, "resolve_codex_model", lambda family, codex_path=None: "gpt-6-luna")
    # no nested brackets in the header line: «(gpt-6-luna, low через Codex)»
    assert refine_run.model_of(CodexProvider(Path("/x/codex"), "luna", "low")) == "gpt-6-luna, low"
    assert refine_run.model_of(CodexProvider(Path("/x/codex"), "luna", None)) == "gpt-6-luna"
    assert refine_run.model_of(NoCalls()) == "haiku"


def test_outputs_failure_keeps_the_pending_marker(session, tmp_path, monkeypatch):
    def broken(transcript, settings, manifest=None):
        raise OSError("disk full")

    monkeypatch.setattr(outputs, "write_all", broken)
    with pytest.raises(OSError):
        refine_session(
            session, make_settings(tmp_path), "refine", provider=FakeProvider(ALL_FIXED), clock=Clock()
        )
    assert (session / PENDING_FILE).exists()
    assert stored(session).refine.status == "refined"  # a retry of the outputs reuses it
    assert (session / "outputs.failed").exists()


def test_failed_hooks_leave_the_retry_marker(session, tmp_path, monkeypatch):
    monkeypatch.setattr(
        refine_run.hooks, "run_all", lambda *a, **k: [hooks.HookResult("webhook", False, "HTTP 500")]
    )
    refine_session(
        session, make_settings(tmp_path), "refine", provider=FakeProvider(ALL_FIXED), clock=Clock()
    )
    assert json.loads((session / hooks.HOOKS_FAILED).read_text()) == ["webhook"]
    monkeypatch.setattr(refine_run.hooks, "run_all", lambda *a, **k: [hooks.HookResult("webhook", True)])
    refine_session(session, make_settings(tmp_path), "revert")
    assert not (session / hooks.HOOKS_FAILED).exists()


# ---- the command line -------------------------------------------------------------------------


def test_main_prints_the_result_line(session, tmp_path, calls, monkeypatch, capsys):
    settings = make_settings(tmp_path)
    monkeypatch.setattr(refine_run.config, "load", lambda: settings)
    monkeypatch.setattr(refine_run, "make_provider", lambda refine: FakeProvider(ALL_FIXED))
    assert refine_run.main([str(session)]) == 0
    result = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert result["error"] is None and result["hook_errors"] == []
    assert len(result["outputs"]) == 2
    assert result["refine"] == {
        "status": "refined",
        "edits": 100,
        "reason": None,
        "chunks": 3,
        "chunks_done": 3,
    }

    assert refine_run.main([str(session), "--mode", "plain", "--reason", "refine is off"]) == 0
    result = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert result["refine"] == {
        "status": "fallback",
        "edits": 0,
        "reason": "refine is off",
        "chunks": 0,
        "chunks_done": 0,
    }


def test_main_reports_an_error_with_status_1(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(refine_run.config, "load", lambda: make_settings(tmp_path))
    assert refine_run.main([str(tmp_path / "missing")]) == 1
    result = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert result["outputs"] == [] and result["error"]
    assert refine_run.main([str(tmp_path), "--mode", "nope"]) == 1


# ---- glossary suggestions ---------------------------------------------------------------------


def run_with(tmp_path: Path, sid: str, answers: dict[int, str], settings: Settings | None = None) -> None:
    d = tmp_path / "sessions" / sid
    d.mkdir(parents=True, exist_ok=True)
    write_transcript(d, make_transcript(10, session_id=sid))
    refine_session(
        d, settings or make_settings(tmp_path), "refine", provider=FakeProvider(answers), clock=Clock()
    )


def test_suggestion_needs_two_calls(tmp_path, calls):
    restored = {**{i: fixed(i) for i in range(10)}, 3: "Fast Sell номер 3, Дозорный."}
    settings = make_settings(tmp_path)
    run_with(tmp_path, "a", restored, settings)
    assert suggestions.pending(settings) == []
    run_with(tmp_path, "a", restored, settings)  # the same call again does not count twice
    assert suggestions.pending(settings) == []
    run_with(tmp_path, "b", restored, settings)
    assert suggestions.pending(settings) == [{"term": "Дозорный", "calls": 2}]
    settings.glossary_dismissed = ["дозорный"]
    assert suggestions.pending(settings) == []
    settings.glossary_dismissed = []
    settings.glossary = [GlossaryEntry(term="ДОЗОРНЫЙ")]
    assert suggestions.pending(settings) == []


def test_only_latin_or_capitalized_words_of_accepted_answers_are_suggested(tmp_path):
    suggestions.record("a", {"Дозорный", "Fastsell", "ok"})
    suggestions.record("b", {"Дозорный", "fastsell", "ok"})
    terms = {s["term"].casefold(): s["calls"] for s in suggestions.pending(Settings())}
    assert terms == {"дозорный": 2, "fastsell": 2}


def test_terms_of_an_answer_keep_its_spelling():
    assert suggestions.terms_of(
        "Это Дозорный и fastsell, дальше короче API.", ["дозорный", "fastsell", "короче", "api"]
    ) == {
        "Дозорный",
        "fastsell",
        "API",
    }
    assert suggestions.terms_of("ок, Ок", ["ок"]) == set()  # under three letters


def test_a_damaged_suggestions_file_is_started_over(tmp_path):
    from pleed import paths

    path = paths.data_dir() / suggestions.FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    suggestions.record("a", {"Дозорный"})
    suggestions.record("b", {"Дозорный"})
    assert suggestions.pending(Settings()) == [{"term": "Дозорный", "calls": 2}]


def test_a_refusal_suggests_nothing(tmp_path, calls):
    invented = {**{i: fixed(i) for i in range(10)}, 3: "Совершенно новая выдуманная фраза Дозорный Кракен"}
    run_with(tmp_path, "a", invented)
    run_with(tmp_path, "b", invented)
    assert suggestions.pending(make_settings(tmp_path)) == []


def test_a_suggestion_failure_never_fails_the_pass(session, tmp_path, calls, monkeypatch):
    def broken(session_id, terms):
        raise OSError("read-only")

    monkeypatch.setattr(refine_run.suggestions, "record", broken)
    answers = {**ALL_FIXED, 3: "Fast Sell номер 3, Дозорный."}
    transcript, _, _ = refine_session(
        session, make_settings(tmp_path), "refine", provider=FakeProvider(answers), clock=Clock()
    )
    assert transcript.refine.status == "refined"


def test_refine_info_round_trips(session, tmp_path, calls):
    transcript, _, _ = refine_session(
        session, make_settings(tmp_path), "refine", provider=FakeProvider(ALL_FIXED), clock=Clock()
    )
    assert isinstance(stored(session).refine, RefineInfo)


def test_a_chunk_request_is_given_up_after_three_minutes():
    # Chunks answer in 30-75 s; a hung request costs 2 x 180 s instead of 2 x 300 s.
    assert refine_run.CHUNK_TIMEOUT_S == 180


@pytest.mark.parametrize("empty", ["[]", '[{"i": 9999, "t": "x"}]'])
def test_an_answer_without_any_line_of_the_chunk_is_asked_again(tmp_path, calls, empty):
    d = tmp_path / "s"
    d.mkdir()
    write_transcript(d, make_transcript(3))
    provider = FakeProvider(ALL_FIXED, script=[empty])
    transcript, _, _ = refine_session(d, make_settings(tmp_path), "refine", provider=provider, clock=Clock())
    assert len(provider.prompts) == 2
    assert transcript.refine.status == "refined"
    assert [s.text for s in transcript.segments] == [fixed(i) for i in range(3)]


def test_an_answer_without_any_line_twice_loses_the_chunk_and_is_not_cached(tmp_path, calls):
    d = tmp_path / "s"
    d.mkdir()
    write_transcript(d, make_transcript(3))
    provider = FakeProvider(ALL_FIXED, script=["[]", "[]"])
    transcript, _, _ = refine_session(d, make_settings(tmp_path), "refine", provider=provider, clock=Clock())
    info = transcript.refine
    assert (info.status, info.chunks_done, info.reason) == ("fallback", 0, "непонятный ответ")
    assert not (d / PARTIAL_FILE).exists() or (d / PARTIAL_FILE).read_text(encoding="utf-8") == ""
    # «Улучшить» asks again instead of reusing an empty answer
    again = FakeProvider(ALL_FIXED)
    transcript, _, _ = refine_session(d, make_settings(tmp_path), "refine", provider=again, clock=Clock())
    assert len(again.prompts) == 1 and transcript.refine.status == "refined"
