"""The GigaAM engine: Russian only, windows of at most 25 s cut at pauses (fake ``gigaam`` module)."""

from __future__ import annotations

import subprocess
import sys
import types
import wave
from pathlib import Path

import numpy as np
import pytest

from pleed import engines, install_method
from pleed.config import Settings
from pleed.engines import gigaam as gigaam_engine
from pleed.engines.base import Engine, PermanentEngineError
from pleed.engines.fake import FakeEngine
from pleed.engines.gigaam import MAX_WINDOW_S, GigaAMEngine, is_russian, pack_regions
from pleed.pipeline.run import _Chain

SR = 16_000
SPEECH = Path(__file__).parent / "fixtures" / "audio" / "speech_ru.wav"
TONE = (np.sin(np.linspace(0, 400, SR * 2)) * 0.3).astype(np.float32)


class FakeResult:
    def __init__(self, text: str) -> None:
        self.text = text


class FakeModel:
    """Stands in for ``gigaam.load_model(...)``: records the WAV file of every call."""

    def __init__(self, texts: list[str] | None = None, dual: bool = True) -> None:
        self.texts = list(texts or [])
        self.dual = dual
        self.calls: list[tuple[int, int, int]] = []  # (rate, channels, frames) of each file

    def transcribe(self, path: str) -> object:
        with wave.open(path) as w:
            self.calls.append((w.getframerate(), w.getnchannels(), w.getnframes()))
        text = self.texts.pop(0) if self.texts else f"part{len(self.calls)}"
        if self.dual:  # v4: two heads
            return {"e2e": FakeResult(text), "raw": FakeResult(text.lower() + " raw")}
        return FakeResult(text)


@pytest.fixture
def gigaam(monkeypatch):
    """A fake ``gigaam`` module and an ffmpeg on PATH; ``module.loads`` records each ``load_model``."""
    module = types.ModuleType("gigaam")
    module.model = FakeModel()
    module.loads = []
    module.preprocess = types.SimpleNamespace(run=subprocess.run)

    def load_model(name, **kwargs):
        module.loads.append((name, kwargs))
        return module.model

    module.load_model = load_model
    monkeypatch.setitem(sys.modules, "gigaam", module)
    monkeypatch.setattr(gigaam_engine.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    return module


def regions_vad(monkeypatch, regions):
    monkeypatch.setattr(gigaam_engine, "_speech_regions", lambda audio: regions)


# ---------------------------------------------------------------- metadata and availability


def test_registered_as_a_local_russian_engine():
    assert engines.registry["gigaam"] is GigaAMEngine
    e = GigaAMEngine()
    assert isinstance(e, Engine)
    assert (e.info.name, e.info.kind, e.info.needs_key, e.info.provider) == ("gigaam", "local", None, None)
    assert e.info.languages == ["ru"] and e.info.platforms == ["any"]
    assert e.model == "v4_rnnt"
    assert GigaAMEngine({"model": "v3_e2e_rnnt"}).model == "v3_e2e_rnnt"


REQUIREMENT = (
    "gigaam[torch] @ git+https://github.com/salute-developers/GigaAM@e9bbf2e773eedd217c6f0d3b89b9728c41332b7d"
)


def test_gigaam_is_a_pinned_requirement_not_an_extra_and_not_one_click():
    assert "gigaam" not in install_method.ENGINE_EXTRAS  # setup must not offer to run it
    assert install_method.ENGINE_REQUIREMENTS["gigaam"] == (REQUIREMENT, "gigaam")


def test_not_installed_names_the_exact_command_for_this_install(monkeypatch):
    monkeypatch.setitem(sys.modules, "gigaam", None)

    def uv_tool(requirement):
        assert requirement == REQUIREMENT
        return install_method.InstallPlan(
            "uv-tool", ["uv", "tool", "install", "--force", "pleed", "--with", requirement]
        )

    monkeypatch.setattr(install_method, "current_requirement_plan", uv_tool)
    ok, why = GigaAMEngine().available()
    assert not ok
    assert why == f"gigaam is not installed: uv tool install --force pleed --with '{REQUIREMENT}'"


def test_not_installed_falls_back_to_plain_pip_when_the_install_is_unknown(monkeypatch):
    monkeypatch.setitem(sys.modules, "gigaam", None)

    def unknown(requirement):
        raise OSError("cannot tell")

    monkeypatch.setattr(install_method, "current_requirement_plan", unknown)
    assert GigaAMEngine().available() == (False, f"gigaam is not installed: pip install '{REQUIREMENT}'")


def test_needs_ffmpeg_on_the_path(gigaam, monkeypatch):
    monkeypatch.setattr(gigaam_engine.shutil, "which", lambda name: None)
    ok, why = GigaAMEngine().available()
    assert not ok and why.startswith("ffmpeg is not on PATH") and "GigaAM" in why


@pytest.mark.parametrize("language", ["ru", "RU", "ru-RU", "ru_RU", " Ru-ru "])
def test_every_spelling_of_russian_is_accepted(gigaam, language):
    assert is_russian(language) and GigaAMEngine().available(language) == (True, "")
    assert GigaAMEngine().language_reason(language) is None


@pytest.mark.parametrize("language", [None, "auto", "en", "uk", "ruby", "en-RU", ""])
def test_auto_and_every_other_language_is_declined_with_the_way_out(gigaam, language):
    assert not is_russian(language)
    ok, why = GigaAMEngine().available(language)
    assert not ok and why.startswith("GigaAM transcribes Russian only")
    assert "set the spoken language to Russian to use GigaAM" in why
    assert why == GigaAMEngine().language_reason(language)


def test_available_without_a_language_does_not_judge_it(gigaam):
    assert GigaAMEngine().available() == (True, "")
    assert "auto" in GigaAMEngine().language_reason(None)
    assert "'en'" in GigaAMEngine().language_reason("en")


def test_the_card_notes_are_declared_for_the_wizard_and_the_settings_page():
    assert GigaAMEngine.info.notes == ["russian_only", "heavy_install", "unverified_weights"]
    assert all(not cls.info.notes for name, cls in engines.registry.items() if name != "gigaam")


def test_describe_all_lists_it_without_a_key_or_cache(gigaam, monkeypatch, tmp_path):
    monkeypatch.setattr(gigaam_engine, "CACHE_DIR", tmp_path)
    row = next(r for r in engines.describe_all(Settings()) if r["name"] == "gigaam")
    assert row["kind"] == "local" and row["languages"] == ["ru"]
    assert row["available"] is True and row["model_cached"] is False and row["key_set"] is None
    assert row["notes"] == ["russian_only", "heavy_install", "unverified_weights"]
    assert row["install_command"] is None  # installed


def test_describe_all_gives_the_install_command_when_it_is_missing(monkeypatch):
    monkeypatch.setitem(sys.modules, "gigaam", None)
    monkeypatch.setattr(
        install_method,
        "current_requirement_plan",
        lambda r: install_method.InstallPlan("pip", ["pip", "install", r]),
    )
    row = next(r for r in engines.describe_all(Settings()) if r["name"] == "gigaam")
    assert row["available"] is False
    assert row["install_command"] == f"pip install '{REQUIREMENT}'"


def test_model_cached_looks_for_the_checkpoint(monkeypatch, tmp_path):
    monkeypatch.setattr(gigaam_engine, "CACHE_DIR", tmp_path)
    e = GigaAMEngine()
    assert e.model_cached() is False
    (tmp_path / "v4_rnnt.ckpt").write_bytes(b"x")
    assert e.model_cached() is True
    assert GigaAMEngine({"model": "v4_ctc"}).model_cached() is False


def test_importing_engines_needs_no_gigaam_or_torch():
    code = (
        "import sys\n"
        "for m in ('gigaam','torch','torchaudio'):\n"
        "    sys.modules[m] = None\n"
        "import pleed.engines as e\n"
        "eng = e.registry['gigaam']()\n"
        "ok, why = eng.available()\n"
        "assert not ok and 'gigaam is not installed' in why, why\n"
        "assert eng.model_cached() is False or eng.model_cached() is True\n"
        "print('ok')\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=False
    )
    assert out.returncode == 0 and out.stdout.strip() == "ok", out.stderr


# ---------------------------------------------------------------- loading


def test_prepare_loads_the_model_once_with_the_options(gigaam):
    seen = []
    e = GigaAMEngine({"model": "v4_ctc", "device": "cpu", "download_root": "/models"})
    e.prepare(lambda done, total, message: seen.append(message))
    e.transcribe(TONE, "ru")
    e.transcribe(TONE, "ru")
    assert gigaam.loads == [("v4_ctc", {"device": "cpu", "download_root": str(Path("/models"))})]
    assert any("v4_ctc" in m for m in seen)


def test_the_default_load_passes_no_device_and_no_download_root(gigaam):
    GigaAMEngine().transcribe(TONE, "ru")
    assert gigaam.loads == [("v4_rnnt", {})]


def test_prepare_says_when_it_downloads(gigaam, monkeypatch, tmp_path):
    monkeypatch.setattr(gigaam_engine, "CACHE_DIR", tmp_path)
    seen = []
    GigaAMEngine().prepare(lambda done, total, message: seen.append(message))
    assert any("download" in m for m in seen)


def test_an_unknown_model_name_is_permanent(gigaam):
    def unknown(name, **kwargs):
        raise ValueError("Model 'nope' not found")

    gigaam.load_model = unknown
    with pytest.raises(PermanentEngineError, match="gigaam: unknown model 'nope'.*not found"):
        GigaAMEngine({"model": "nope"}).transcribe(TONE, "ru")


@pytest.mark.parametrize(
    "error", [OSError("network unreachable"), RuntimeError("Download failed after 3 attempts")]
)
def test_a_download_that_fails_is_a_plain_error_and_the_next_call_tries_again(gigaam, error):
    attempts = []

    def flaky(name, **kwargs):
        attempts.append(name)
        if len(attempts) == 1:
            raise error
        return FakeModel(["привет"])

    gigaam.load_model = flaky
    e = GigaAMEngine()
    with pytest.raises(RuntimeError, match="gigaam: could not load the model 'v4_rnnt'") as err:
        e.transcribe(TONE, "ru")
    assert not isinstance(err.value, PermanentEngineError)
    assert e.transcribe(TONE, "ru") == "привет"  # nothing is cached from the failure
    assert attempts == ["v4_rnnt", "v4_rnnt"]


def test_gigaam_installed_without_pytorch_is_permanent(monkeypatch):
    monkeypatch.setitem(sys.modules, "gigaam", None)  # ``import gigaam`` raises ImportError
    monkeypatch.setattr(gigaam_engine, "module_available", lambda name: True)
    with pytest.raises(PermanentEngineError, match="gigaam: cannot import it"):
        GigaAMEngine().transcribe(TONE, "ru")


# ---------------------------------------------------------------- transcribing


def test_gigaam_ffmpeg_uses_windows_no_window_during_inference(gigaam, monkeypatch):
    seen = []

    def run(cmd, **kwargs):
        seen.append((cmd, kwargs))

    def transcribe(path):
        gigaam.preprocess.run(["ffmpeg", "-i", path], capture_output=True, check=True)
        return FakeResult("тихо")

    flags = 0x08000000
    gigaam.preprocess.run = run
    gigaam.model.transcribe = transcribe
    monkeypatch.setattr(gigaam_engine, "no_window", lambda: {"creationflags": flags})
    assert GigaAMEngine().transcribe(TONE, "ru") == "тихо"
    assert seen[0][0][:2] == ["ffmpeg", "-i"]
    assert seen[0][1] == {"capture_output": True, "check": True, "creationflags": flags}
    assert gigaam.preprocess.run is run


def test_gigaam_restores_its_runner_after_inference_fails(gigaam, monkeypatch):
    def fail(_path):
        assert gigaam.preprocess.run is not subprocess.run
        raise RuntimeError("decoder failed")

    gigaam.model.transcribe = fail
    monkeypatch.setattr(gigaam_engine, "no_window", lambda: {"creationflags": 0x08000000})
    with pytest.raises(RuntimeError, match="decoder failed"):
        GigaAMEngine().transcribe(TONE, "ru")
    assert gigaam.preprocess.run is subprocess.run


def test_gigaam_keeps_its_original_runner_off_windows(gigaam, monkeypatch):
    def transcribe(_path):
        assert gigaam.preprocess.run is subprocess.run
        return FakeResult("тихо")

    gigaam.model.transcribe = transcribe
    monkeypatch.setattr(gigaam_engine, "no_window", dict)
    assert GigaAMEngine().transcribe(TONE, "ru") == "тихо"


def test_gigaam_with_another_audio_loader_can_still_transcribe(gigaam, monkeypatch):
    monkeypatch.delattr(gigaam, "preprocess")
    monkeypatch.setattr(gigaam_engine, "no_window", lambda: {"creationflags": 0x08000000})
    assert GigaAMEngine().transcribe(TONE, "ru") == "part1"


def test_gigaam_ffmpeg_does_not_fail_when_caller_passes_creationflags(gigaam, monkeypatch):
    seen = []

    def run(cmd, **kwargs):
        seen.append((cmd, kwargs))

    def transcribe(path):
        gigaam.preprocess.run(["ffmpeg", "-i", path], capture_output=True, creationflags=0x10)
        return FakeResult("тихо")

    gigaam.preprocess.run = run
    gigaam.model.transcribe = transcribe
    monkeypatch.setattr(gigaam_engine, "no_window", lambda: {"creationflags": 0x08000000})
    assert GigaAMEngine().transcribe(TONE, "ru") == "тихо"
    assert seen[0][1] == {"capture_output": True, "creationflags": 0x10}
    assert gigaam.preprocess.run is run


def test_empty_audio_loads_nothing(gigaam):
    assert GigaAMEngine().transcribe(np.zeros(0, np.float32), "ru") == ""
    assert gigaam.loads == []


@pytest.mark.parametrize("language", [None, "en"])
def test_a_call_not_set_to_russian_is_refused_before_anything_loads(gigaam, language):
    with pytest.raises(PermanentEngineError, match="set the spoken language to Russian"):
        GigaAMEngine().transcribe(TONE, language)
    assert gigaam.loads == []


@pytest.mark.parametrize("language", ["ru", "ru-RU"])
def test_russian_is_transcribed(gigaam, language):
    gigaam.model = FakeModel([" привет мир "])
    assert GigaAMEngine().transcribe(TONE, language) == "привет мир"


@pytest.mark.parametrize("language", [None, "en"])
def test_in_the_pipeline_a_call_not_set_to_russian_falls_through_without_loading_gigaam(gigaam, language):
    chain = _Chain([GigaAMEngine(), FakeEngine()])
    assert chain.transcribe(TONE, language) == f"<{len(TONE)}>"
    assert chain.fallbacks == 0 and chain.used.info.name == "fake"  # the next engine is simply the primary
    assert gigaam.loads == []  # never downloaded or loaded for this call
    assert "GigaAM transcribes Russian only" in chain.failure_summary()


def test_the_next_call_in_russian_still_uses_gigaam(gigaam):
    gigaam.model = FakeModel(["привет"])
    english = _Chain([GigaAMEngine(), FakeEngine()])
    english.transcribe(TONE, "en")
    russian = _Chain([GigaAMEngine(), FakeEngine()])  # the pipeline builds a chain per call
    assert russian.transcribe(TONE, "ru-RU") == "привет"
    assert russian.used.info.name == "gigaam"


def test_the_settings_page_test_sends_russian_so_gigaam_is_not_refused(gigaam, monkeypatch, tmp_path):
    from pleed import engine_sample

    monkeypatch.setattr(gigaam_engine, "CACHE_DIR", tmp_path)
    (tmp_path / "v4_rnnt.ckpt").write_bytes(b"x")
    gigaam.model = FakeModel(["тест"])
    answer = engine_sample.run_sample("gigaam", Settings())
    assert answer["ok"] is True and answer["text"] == "тест"


def test_a_short_utterance_is_one_16k_mono_file_and_the_e2e_head_wins(gigaam):
    gigaam.model = FakeModel(["Привет, мир."])
    assert GigaAMEngine().transcribe(TONE, "ru") == "Привет, мир."
    assert gigaam.model.calls == [(SR, 1, len(TONE))]


def test_a_single_head_model_result_is_read_too(gigaam):
    gigaam.model = FakeModel(["привет"], dual=False)
    assert GigaAMEngine({"model": "v3_e2e_rnnt"}).transcribe(TONE, "ru") == "привет"


def test_an_unreadable_result_is_a_plain_error(gigaam):
    gigaam.model.transcribe = lambda path: object()
    with pytest.raises(RuntimeError, match="gigaam: unexpected result") as err:
        GigaAMEngine().transcribe(TONE, "ru")
    assert not isinstance(err.value, PermanentEngineError)


def test_a_long_utterance_is_cut_at_pauses_into_windows_of_at_most_25_s(gigaam, monkeypatch):
    audio = np.full(SR * 60, 0.1, np.float32)
    regions_vad(monkeypatch, [(0, 14 * SR), (15 * SR, 30 * SR), (31 * SR, 50 * SR), (52 * SR, 58 * SR)])
    gigaam.model = FakeModel(["один", "два", "три", "четыре"])
    assert GigaAMEngine().transcribe(audio, "ru") == "один два три четыре"
    assert [f for _, _, f in gigaam.model.calls] == [14 * SR, 15 * SR, 19 * SR, 6 * SR]


def test_a_long_utterance_without_any_vad_region_is_still_split(gigaam, monkeypatch):
    regions_vad(monkeypatch, [])
    audio = np.full(SR * 60, 0.1, np.float32)
    assert GigaAMEngine().transcribe(audio, "ru")
    frames = [f for _, _, f in gigaam.model.calls]
    assert sum(frames) == 60 * SR and all(f <= MAX_WINDOW_S * SR for f in frames)


# ---------------------------------------------------------------- packing regions into windows


def test_regions_that_fit_share_a_window():
    assert pack_regions([(0, 5 * SR), (6 * SR, 12 * SR)], 12 * SR, 25 * SR) == [(0, 12 * SR)]


def test_a_new_window_starts_when_the_next_region_would_not_fit():
    regions = [(0, 14 * SR), (15 * SR, 30 * SR), (31 * SR, 50 * SR), (52 * SR, 58 * SR)]
    # 0-30 s would be 30 s, 15-50 s 35 s, 31-58 s 27 s: every region ends up alone
    assert pack_regions(regions, 60 * SR, 25 * SR) == regions
    close = [(0, 10 * SR), (11 * SR, 20 * SR), (30 * SR, 40 * SR)]
    assert pack_regions(close, 40 * SR, 25 * SR) == [(0, 20 * SR), (30 * SR, 40 * SR)]


def test_a_region_longer_than_a_window_is_cut_in_equal_pieces():
    windows = pack_regions([(0, 60 * SR)], 60 * SR, 25 * SR)
    assert windows == [(0, 20 * SR), (20 * SR, 40 * SR), (40 * SR, 60 * SR)]


def test_no_regions_means_the_whole_signal_in_equal_pieces():
    windows = pack_regions([], 60 * SR, 25 * SR)
    assert windows[0][0] == 0 and windows[-1][1] == 60 * SR
    assert all(0 < b - a <= 25 * SR for a, b in windows)
    assert all(x[1] == y[0] for x, y in zip(windows, windows[1:], strict=False))


# ---------------------------------------------------------------- the real model on this machine


def _ready() -> bool:
    if not gigaam_engine.module_available("gigaam") or not gigaam_engine.shutil.which("ffmpeg"):
        return False
    return GigaAMEngine().model_cached()


@pytest.mark.local
@pytest.mark.skipif(not _ready(), reason="needs the gigaam extra, ffmpeg and the cached v4_rnnt model")
def test_gigaam_transcribes_the_fixture():
    with wave.open(str(SPEECH)) as w:
        assert w.getframerate() == SR and w.getnchannels() == 1
        audio = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
    engine = GigaAMEngine()
    assert engine.available() == (True, "")
    engine.prepare(lambda *a: None)
    text = engine.transcribe(audio, "ru").lower()
    assert any(word in text for word in ("встреч", "план", "недел", "начн")), text


@pytest.mark.parametrize(
    ("heard", "written"),
    [
        ("Mm-hmm.", "Угу."),
        ("Okay.", "Окей."),
        ("Yeah, yeah.", "Ага. Ага."),
        ("Okay, давай.", "Okay, давай."),
        ("Look.", "Look."),
        ("Pull request смёржил.", "Pull request смёржил."),
        ("Привет.", "Привет."),
    ],
)
def test_an_english_reaction_alone_is_written_in_russian(gigaam, heard, written):
    gigaam.model = FakeModel([heard])
    assert GigaAMEngine().transcribe(TONE, "ru") == written
