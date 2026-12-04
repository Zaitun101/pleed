"""Engine interface, registry and the chain resolver."""

from __future__ import annotations

import importlib.util
import logging
import subprocess
import sys
import types
import wave
from io import BytesIO
from pathlib import Path

import httpx
import numpy as np
import pytest
from enginehelp import SILENCE, openai_engine, parse_multipart

from pleed import engines, install_method, secrets
from pleed.config import Settings
from pleed.engines import NoEngineAvailable, _hf, base, resolve_chain
from pleed.engines.base import Engine, EngineInfo, PermanentEngineError
from pleed.engines.fake import FakeEngine
from pleed.engines.faster_whisper import FasterWhisperEngine
from pleed.engines.mlx_whisper import MlxWhisperEngine
from pleed.engines.openai_api import OpenAIEngine


def settings(*names: str, **options) -> Settings:
    return Settings.model_validate({"transcription": {"engines": list(names), "options": options}})


def test_fake_engine_is_registered_and_implements_the_protocol():
    assert engines.registry["fake"] is FakeEngine
    e = FakeEngine()
    assert isinstance(e, Engine)
    assert isinstance(e.info, EngineInfo)
    assert e.info.name == "fake" and e.info.kind == "local" and e.info.needs_key is None
    assert e.available() == (True, "")
    calls = []
    e.prepare(lambda done, total, message: calls.append((done, total, message)))
    assert calls
    assert e.transcribe(np.zeros(1234, np.float32), "ru") == "<1234>"


def test_fake_engine_script_is_consumed_in_order_then_falls_back():
    e = FakeEngine({"script": ["one", "two"]})
    audio = np.zeros(10, np.float32)
    assert [e.transcribe(audio, None) for _ in range(3)] == ["one", "two", "<10>"]


def test_fake_engine_script_can_fail():
    e = FakeEngine({"script": [{"error": "boom"}]})
    with pytest.raises(RuntimeError, match="boom"):
        e.transcribe(np.zeros(10, np.float32), None)


def test_fake_engine_script_can_fail_permanently():
    e = FakeEngine({"script": [{"permanent": "key revoked"}]})
    with pytest.raises(PermanentEngineError, match="key revoked"):
        e.transcribe(np.zeros(10, np.float32), None)
    assert engines.PermanentEngineError is PermanentEngineError


def test_resolve_chain_builds_engines_with_their_options():
    [e] = resolve_chain(settings("fake", fake={"script": ["hi"]}))
    assert isinstance(e, FakeEngine)
    assert e.transcribe(np.zeros(3, np.float32), None) == "hi"


@pytest.mark.parametrize(
    ("platform", "expected"),
    [
        ("darwin-arm64", "mlx-whisper"),
        ("darwin-x86_64", "faster-whisper"),
        ("linux-x86_64", "faster-whisper"),
    ],
)
def test_auto_picks_the_platform_default(monkeypatch, platform, expected):
    monkeypatch.setattr(engines, "current_platform", lambda: platform)
    for name in ("mlx-whisper", "faster-whisper"):
        monkeypatch.setitem(engines.registry, name, type(name, (FakeEngine,), {}))
    [e] = resolve_chain(settings("auto"))
    assert type(e).__name__ == expected


def test_unknown_names_are_skipped_with_a_warning(caplog):
    with caplog.at_level(logging.WARNING):
        chain = resolve_chain(settings("nope", "fake", "fake"))
    assert [type(e) for e in chain] == [FakeEngine]  # duplicates collapse
    assert "nope" in caplog.text


def test_empty_chain_raises_with_every_skipped_name_and_reason():
    with pytest.raises(NoEngineAvailable) as err:
        resolve_chain(settings("nope", "also-nope"))
    text = str(err.value)
    assert "nope" in text and "also-nope" in text and "not installed" in text


def test_auto_without_the_real_engines_registered_explains_itself(monkeypatch):
    monkeypatch.setattr(engines, "current_platform", lambda: "linux-x86_64")
    monkeypatch.delitem(engines.registry, "faster-whisper")
    with pytest.raises(NoEngineAvailable, match="faster-whisper"):
        resolve_chain(settings("auto"))


def test_an_empty_engine_list_means_auto(monkeypatch):
    monkeypatch.setattr(engines, "current_platform", lambda: "linux-x86_64")
    monkeypatch.setitem(engines.registry, "faster-whisper", FakeEngine)
    assert len(resolve_chain(settings())) == 1


# ---------------------------------------------------------------- real engines

SPEECH = Path(__file__).parent / "fixtures" / "audio" / "speech_ru.wav"


def fake_module(monkeypatch, name: str, **attrs) -> types.ModuleType:
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    monkeypatch.setitem(sys.modules, name, module)
    return module


def test_the_real_engines_are_registered_with_their_defaults():
    assert engines.registry["mlx-whisper"] is MlxWhisperEngine
    assert engines.registry["faster-whisper"] is FasterWhisperEngine
    assert engines.registry["openai"] is OpenAIEngine
    assert MlxWhisperEngine().model == "mlx-community/whisper-large-v3-turbo"
    assert FasterWhisperEngine().model == "large-v3-turbo"
    assert OpenAIEngine().model == "gpt-4o-transcribe"
    assert MlxWhisperEngine({"model": "my/model"}).model == "my/model"
    assert MlxWhisperEngine().info.platforms == ["darwin-arm64"]
    assert OpenAIEngine().info.kind == "cloud" and OpenAIEngine().info.needs_key == "openai"
    for cls in (MlxWhisperEngine, FasterWhisperEngine, OpenAIEngine):
        assert isinstance(cls(), Engine)


def test_available_reasons(monkeypatch):
    monkeypatch.setattr(base, "current_platform", lambda: "linux-x86_64")
    assert MlxWhisperEngine().available() == (False, "needs Apple Silicon macOS")
    assert OpenAIEngine().available() == (False, "no API key: run pleed engines key openai")
    secrets.set("openai", "sk-test")
    assert OpenAIEngine().available() == (True, "")


def test_available_reasons_when_the_package_is_missing(monkeypatch):
    """The reason names the command for the way pleed was installed (here: a uv tool)."""
    for name in ("mlx_whisper", "faster_whisper", "httpx"):
        monkeypatch.setitem(sys.modules, name, None)  # import raises ImportError
    monkeypatch.setattr(base, "current_platform", lambda: "darwin-arm64")

    def uv_tool(extra):
        return install_method.InstallPlan("uv-tool", ["uv", "tool", "install", "--force", f"pleed[{extra}]"])

    monkeypatch.setattr(install_method, "current_plan", uv_tool)
    ok, why = MlxWhisperEngine().available()
    assert (ok, why) == (False, "mlx-whisper is not installed: uv tool install --force 'pleed[mlx]'")
    ok, why = FasterWhisperEngine().available()
    assert (ok, why) == (
        False,
        "faster-whisper is not installed: uv tool install --force 'pleed[faster]'",
    )
    secrets.set("openai", "sk-test")
    ok, why = OpenAIEngine().available()
    assert (ok, why) == (False, "httpx is not installed: uv tool install --force 'pleed[openai]'")


def test_available_reasons_fall_back_to_pip_when_the_install_is_unknown(monkeypatch):
    monkeypatch.setitem(sys.modules, "mlx_whisper", None)
    monkeypatch.setattr(base, "current_platform", lambda: "darwin-arm64")

    def unknown(extra):
        raise OSError("cannot tell")

    monkeypatch.setattr(install_method, "current_plan", unknown)
    assert MlxWhisperEngine().available() == (
        False,
        "mlx-whisper is not installed: pip install 'pleed[mlx]'",
    )


def test_available_when_the_package_is_present(monkeypatch):
    fake_module(monkeypatch, "mlx_whisper")
    fake_module(monkeypatch, "faster_whisper")
    monkeypatch.setattr(base, "current_platform", lambda: "darwin-arm64")
    assert MlxWhisperEngine().available() == (True, "")
    assert FasterWhisperEngine().available() == (True, "")


def test_importing_engines_needs_no_extra_installed():
    code = (
        "import sys\n"
        "for m in ('mlx_whisper','mlx','faster_whisper','ctranslate2','huggingface_hub','httpx','openai'):\n"
        "    sys.modules[m] = None\n"
        "import pleed.engines as e\n"
        "assert {'mlx-whisper','faster-whisper','openai'} <= set(e.registry)\n"
        "for name in ('mlx-whisper','faster-whisper','openai'):\n"
        "    eng = e.registry[name]()\n"
        "    ok, why = eng.available()\n"
        "    assert not ok and why, name\n"
        "    if hasattr(eng, 'model_cached'):\n"
        "        assert eng.model_cached() is False\n"
        "print('ok')\n"
    )
    cmd = [sys.executable, "-c", code]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
    assert out.returncode == 0 and out.stdout.strip() == "ok", out.stderr


# ---- shared Whisper behaviour: gating and model cache


def test_a_segment_is_dropped_only_when_it_is_both_non_speech_and_improbable():
    from pleed.engines import _whisper

    keep = _whisper.keep_segment
    assert keep("hello", no_speech_prob=0.1, avg_logprob=-0.2)
    assert keep("hello", no_speech_prob=0.9, avg_logprob=-0.2)  # probably silence, but sure of the words
    assert keep("hello", no_speech_prob=0.1, avg_logprob=-1.5)  # unsure, but it is speech
    assert not keep("hello", no_speech_prob=0.7, avg_logprob=-0.9)
    assert keep("hello", no_speech_prob=0.6, avg_logprob=-0.9)  # the thresholds are strict
    assert not keep("   ", no_speech_prob=0.0, avg_logprob=0.0)
    assert _whisper.join(["a", " b ", "", "c"]) == "a b c"


def test_hf_model_cached_and_fetch_report_progress(monkeypatch, tmp_path):
    calls: list[dict] = []
    cached = {"yes": False}

    class FakeTqdm:
        def __init__(self, *args, **kwargs):
            self.total = kwargs.get("total")
            self.unit = kwargs.get("unit")
            self.n = kwargs.get("initial", 0)

        def update(self, n=1):
            self.n += n

        def close(self):
            pass

    def snapshot_download(repo_id, **kwargs):
        calls.append({"repo_id": repo_id, **kwargs})
        if kwargs.get("local_files_only"):
            if not cached["yes"]:
                raise OSError("not cached")
            return str(tmp_path)
        bar = kwargs["tqdm_class"](total=100, unit="B", initial=0)
        other = kwargs["tqdm_class"](total=4, unit="it")  # the files counter: ignored
        other.update(1)
        for _ in range(4):
            bar.update(25)
        cached["yes"] = True
        return str(tmp_path)

    (tmp_path / "config.json").write_text("{}")
    (tmp_path / "weights.safetensors").write_text("x")
    fake_module(monkeypatch, "huggingface_hub", snapshot_download=snapshot_download)
    fake_module(monkeypatch, "huggingface_hub.utils", tqdm=FakeTqdm)
    required = (("config.json",), ("weights.safetensors", "weights.npz"))

    assert _hf.model_cached("org/model", required=required) is False
    seen: list[tuple] = []
    path = _hf.fetch("org/model", None, lambda *a: seen.append(a), required=required)
    assert path == str(tmp_path) and _hf.model_cached("org/model", required=required) is True
    byte_reports = [a for a in seen if a[0] is not None]
    assert byte_reports[-1][:2] == (100, 100) and all(a[1] == 100 for a in byte_reports)
    assert [a[0] for a in byte_reports] == sorted(a[0] for a in byte_reports)
    assert len(byte_reports) <= 101  # throttled to whole percents

    seen.clear()  # cached now: nothing is downloaded, the callback hears about it once
    assert _hf.fetch("org/model", None, lambda *a: seen.append(a), required=required) == str(tmp_path)
    assert len(seen) == 1 and seen[0][0] is None and "cached" in seen[0][2]
    assert sum(1 for c in calls if not c.get("local_files_only")) == 1

    (tmp_path / "weights.safetensors").unlink()  # an incomplete cache is not a cache
    assert _hf.model_cached("org/model", required=required) is False


def test_hf_local_directory_counts_as_cached(tmp_path):
    assert _hf.model_cached(str(tmp_path)) is True
    assert _hf.fetch(str(tmp_path), None, lambda *a: None) == str(tmp_path)


# ---- mlx-whisper (module faked)


def install_fake_mlx(monkeypatch, segments):
    calls = []

    def transcribe(audio, **kwargs):
        calls.append((audio, kwargs))
        return {"text": "ignored", "segments": segments}

    fake_module(monkeypatch, "mlx_whisper", transcribe=transcribe)
    monkeypatch.setattr(base, "current_platform", lambda: "darwin-arm64")
    monkeypatch.setattr(_hf, "fetch", lambda repo, patterns, progress, required=(): f"/models/{repo}")
    return calls


def test_mlx_passes_the_quality_settings_and_gates_segments(monkeypatch):
    calls = install_fake_mlx(
        monkeypatch,
        [
            {"text": " Привет, мир. ", "no_speech_prob": 0.1, "avg_logprob": -0.3},
            {"text": " шум ", "no_speech_prob": 0.9, "avg_logprob": -1.2},  # dropped
            {"text": "", "no_speech_prob": 0.0, "avg_logprob": 0.0},  # empty
            {"text": "пока", "no_speech_prob": 0.7, "avg_logprob": -0.1},  # kept: confident
        ],
    )
    engine = MlxWhisperEngine()
    engine.prepare(lambda *a: None)
    assert engine.transcribe(SILENCE, "ru") == "Привет, мир. пока"
    audio, kwargs = calls[0]
    assert audio.dtype == np.float32
    assert kwargs["path_or_hf_repo"] == "/models/mlx-community/whisper-large-v3-turbo"
    assert kwargs["language"] == "ru" and kwargs["condition_on_previous_text"] is False
    assert tuple(kwargs["temperature"]) == (0.0, 0.2, 0.4) and kwargs["no_speech_threshold"] == 0.6
    engine.transcribe(SILENCE, None)
    assert calls[1][1]["language"] is None


def test_mlx_resolves_the_model_once_and_skips_empty_audio(monkeypatch):
    calls = install_fake_mlx(monkeypatch, [{"text": "x", "no_speech_prob": 0, "avg_logprob": 0}])
    fetches = []
    monkeypatch.setattr(_hf, "fetch", lambda repo, *a, **k: fetches.append(repo) or "/m")
    engine = MlxWhisperEngine()
    engine.transcribe(SILENCE, "ru")
    engine.transcribe(SILENCE, "ru")
    assert len(fetches) == 1 and len(calls) == 2
    assert engine.transcribe(np.zeros(0, np.float32), "ru") == "" and len(calls) == 2


def test_mlx_model_cached_checks_the_hub_cache(monkeypatch):
    seen = []
    monkeypatch.setattr(_hf, "model_cached", lambda repo, **k: seen.append(repo) or True)
    assert MlxWhisperEngine({"model": "o/m"}).model_cached() is True and seen == ["o/m"]


# ---- faster-whisper (module faked)


class Seg:
    def __init__(self, text, no_speech_prob=0.0, avg_logprob=-0.2):
        self.text, self.no_speech_prob, self.avg_logprob = text, no_speech_prob, avg_logprob


def install_fake_faster(monkeypatch, segments):
    state = {"loads": [], "calls": []}

    class WhisperModel:
        def __init__(self, path, **kwargs):
            state["loads"].append((path, kwargs))

        def transcribe(self, audio, **kwargs):
            state["calls"].append((audio, kwargs))
            return iter(segments), types.SimpleNamespace(language="ru")

    fake_module(monkeypatch, "faster_whisper", WhisperModel=WhisperModel)
    fake_module(monkeypatch, "faster_whisper.utils", _MODELS={"large-v3-turbo": "org/ct2-turbo"})
    fetched = []
    monkeypatch.setattr(
        _hf, "fetch", lambda repo, patterns, progress, required=(): fetched.append((repo, patterns)) or "/m"
    )
    state["fetched"] = fetched
    return state


def test_faster_whisper_loads_once_with_auto_device_and_gates_segments(monkeypatch):
    state = install_fake_faster(
        monkeypatch,
        [Seg("Привет"), Seg("шум", no_speech_prob=0.95, avg_logprob=-1.0), Seg(" мир ")],
    )
    engine = FasterWhisperEngine()
    engine.prepare(lambda *a: None)
    assert engine.transcribe(SILENCE, "ru") == "Привет мир"
    assert engine.transcribe(SILENCE, None) == "Привет мир"
    assert state["loads"] == [("/m", {"device": "auto", "compute_type": "auto"})]
    assert state["fetched"][0][0] == "org/ct2-turbo" and "model.bin" in state["fetched"][0][1]
    _, kwargs = state["calls"][0]
    assert kwargs["language"] == "ru" and kwargs["beam_size"] == 5 and kwargs["vad_filter"] is False
    assert kwargs["condition_on_previous_text"] is False and kwargs["no_speech_threshold"] == 0.6
    assert tuple(kwargs["temperature"]) == (0.0, 0.2, 0.4)
    assert state["calls"][1][1]["language"] is None


def test_faster_whisper_options_override_model_device_and_compute_type(monkeypatch):
    state = install_fake_faster(monkeypatch, [Seg("a")])
    engine = FasterWhisperEngine({"model": "me/custom", "device": "cuda", "compute_type": "float16"})
    engine.transcribe(SILENCE, "en")
    assert state["fetched"][0][0] == "me/custom"
    assert state["loads"] == [("/m", {"device": "cuda", "compute_type": "float16"})]


def test_a_model_option_starting_with_tilde_is_a_home_path(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))  # Windows: what ~ means there
    (tmp_path / "m").mkdir()
    assert FasterWhisperEngine({"model": "~/m"}).model == str(tmp_path / "m")
    assert MlxWhisperEngine({"model": "~/m"}).model == str(tmp_path / "m")
    state = install_fake_faster(monkeypatch, [Seg("a")])
    FasterWhisperEngine({"model": "~/m"}).transcribe(SILENCE, "en")
    assert state["fetched"][0][0] == str(tmp_path / "m")  # a path, not a size name


def test_faster_whisper_unknown_size_falls_back_to_the_systran_repo(monkeypatch):
    state = install_fake_faster(monkeypatch, [Seg("a")])
    FasterWhisperEngine({"model": "small"}).transcribe(SILENCE, "en")
    assert state["fetched"][0][0] == "Systran/faster-whisper-small"


def test_faster_whisper_model_cached(monkeypatch):
    install_fake_faster(monkeypatch, [])
    seen = []
    monkeypatch.setattr(_hf, "model_cached", lambda repo, **k: seen.append(repo) or False)
    assert FasterWhisperEngine().model_cached() is False and seen == ["org/ct2-turbo"]


# ---- OpenAI over REST


def ok(text="привет"):
    return httpx.Response(200, json={"text": text})


def test_openai_request_shape():
    engine, _, requests = openai_engine(lambda r, n: ok(" привет мир "))
    audio = (np.sin(np.linspace(0, 200, 8000)) * 0.5).astype(np.float32)
    assert engine.transcribe(audio, "ru") == "привет мир"
    [request] = requests
    assert request.method == "POST" and str(request.url) == "https://api.openai.com/v1/audio/transcriptions"
    assert request.headers["authorization"] == "Bearer sk-secret-123"
    assert request.headers["content-type"].startswith("multipart/form-data; boundary=")
    parts = parse_multipart(request)
    assert parts["model"] == b"gpt-4o-transcribe" and parts["language"] == b"ru"
    assert parts["response_format"] == b"json"
    with wave.open(BytesIO(parts["file"])) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()) == (16_000, 1, 2, 8000)
    assert request.extensions["timeout"]["read"] == 60


def test_openai_sends_language_only_when_set_and_honours_the_model_option():
    engine, _, requests = openai_engine(lambda r, n: ok(), model="whisper-1")
    engine.transcribe(SILENCE, None)
    parts = parse_multipart(requests[0])
    assert "language" not in parts and parts["model"] == b"whisper-1"
    assert engine.model == "whisper-1"


def test_openai_audio_is_clipped_not_wrapped():
    engine, _, requests = openai_engine(lambda r, n: ok())
    engine.transcribe(np.array([2.0, -2.0, 0.5], np.float32), "en")
    with wave.open(BytesIO(parse_multipart(requests[0])["file"])) as w:
        samples = np.frombuffer(w.readframes(3), np.int16)
    assert samples[0] == 32767 and samples[1] == -32768 and 16000 < samples[2] < 16500


def test_openai_retries_429_and_5xx_with_backoff():
    def handler(request, n):
        return {1: httpx.Response(429), 2: httpx.Response(503)}.get(n) or ok("done")

    engine, sleeps, requests = openai_engine(handler)
    assert engine.transcribe(SILENCE, "en") == "done"
    assert len(requests) == 3 and sleeps == [1.0, 2.0]


def test_openai_gives_up_after_three_tries_with_a_plain_error():
    engine, sleeps, requests = openai_engine(lambda r, n: httpx.Response(500, text="oops"))
    with pytest.raises(RuntimeError, match="500") as err:
        engine.transcribe(SILENCE, "en")
    assert not isinstance(err.value, PermanentEngineError)
    assert len(requests) == 3 and sleeps == [1.0, 2.0]


def test_openai_retry_after_is_honoured_and_capped():
    engine, sleeps, _ = openai_engine(
        lambda r, n: httpx.Response(429, headers={"retry-after": "30" if n == 1 else "3"}) if n < 3 else ok()
    )
    engine.transcribe(SILENCE, "en")
    assert sleeps == [10.0, 3.0]


def test_openai_retries_timeouts():
    def handler(request, n):
        if n == 1:
            raise httpx.ReadTimeout("slow", request=request)
        return ok("late")

    engine, sleeps, requests = openai_engine(handler)
    assert engine.transcribe(SILENCE, "en") == "late"
    assert len(requests) == 2 and sleeps == [1.0]


def test_openai_a_rejected_key_is_permanent_and_never_logged(caplog):
    engine, sleeps, requests = openai_engine(lambda r, n: httpx.Response(401, json={}))
    with caplog.at_level(logging.DEBUG), pytest.raises(PermanentEngineError, match="API key rejected"):
        engine.transcribe(SILENCE, "en")
    assert len(requests) == 1 and sleeps == []
    assert "sk-secret-123" not in caplog.text
    engine, *_ = openai_engine(lambda r, n: httpx.Response(403, json={}))
    with pytest.raises(PermanentEngineError, match="API key rejected"):
        engine.transcribe(SILENCE, "en")


def api_error(status, message="", code="", **headers):
    return httpx.Response(status, json={"error": {"message": message, "code": code}}, headers=headers)


@pytest.mark.parametrize("status", [400, 404, 413, 422])
def test_openai_a_bad_call_fails_that_call_only(status):
    engine, sleeps, requests = openai_engine(lambda r, n: api_error(status, "Audio file is too short"))
    with pytest.raises(RuntimeError, match="Audio file is too short") as err:
        engine.transcribe(SILENCE, "en")
    assert not isinstance(err.value, PermanentEngineError)
    assert len(requests) == 1 and sleeps == []  # not retried


@pytest.mark.parametrize(
    ("message", "code"),
    [
        ("The model `gpt-9` does not exist or you do not have access to it.", ""),
        ("Something", "model_not_found"),
    ],
)
def test_openai_a_missing_model_is_permanent(message, code):
    engine, _, requests = openai_engine(lambda r, n: api_error(404, message, code))
    with pytest.raises(PermanentEngineError, match="openai: "):
        engine.transcribe(SILENCE, "en")
    assert len(requests) == 1


@pytest.mark.parametrize("status", [408, 425, 429, 500, 502, 503])
def test_openai_retryable_statuses_are_retried(status):
    engine, sleeps, requests = openai_engine(lambda r, n: api_error(status, "busy") if n == 1 else ok("fine"))
    assert engine.transcribe(SILENCE, "en") == "fine"
    assert len(requests) == 2 and sleeps == [1.0]


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("nan", 1.0),
        ("inf", 1.0),
        ("-inf", 1.0),
        ("-5", 0.0),
        ("0", 0.0),
        ("2.5", 2.5),
        ("1e9", 10.0),
        ("soon", 1.0),
    ],
)
def test_openai_retry_after_is_finite_and_clamped(header, expected):
    engine, sleeps, _ = openai_engine(
        lambda r, n: api_error(429, "slow down", **{"retry-after": header}) if n == 1 else ok()
    )
    engine.transcribe(SILENCE, "en")
    assert sleeps == [expected]


def test_openai_empty_audio_makes_no_request():
    engine, _, requests = openai_engine(lambda r, n: ok())
    assert engine.transcribe(np.zeros(0, np.float32), "en") == ""
    assert requests == []


def test_openai_an_exhausted_quota_is_permanent_not_retried():
    engine, sleeps, requests = openai_engine(
        lambda r, n: api_error(429, "You exceeded your quota", "insufficient_quota")
    )
    with pytest.raises(PermanentEngineError, match="exceeded your quota"):
        engine.transcribe(SILENCE, "en")
    assert len(requests) == 1 and sleeps == []


def test_openai_prepare_checks_a_key_exists():
    engine = OpenAIEngine()
    with pytest.raises(PermanentEngineError, match="no API key: run pleed engines key openai"):
        engine.prepare(lambda *a: None)
    secrets.set("openai", "sk-x")
    OpenAIEngine().prepare(lambda *a: None)


def test_openai_without_a_key_fails_permanently_at_transcribe():
    with pytest.raises(PermanentEngineError, match="no API key"):
        OpenAIEngine().transcribe(SILENCE, "en")


def test_openai_reads_the_key_once():
    engine, _, requests = openai_engine(lambda r, n: ok())
    engine.transcribe(SILENCE, "en")
    secrets.delete("openai")
    engine.transcribe(SILENCE, "en")
    assert [r.headers["authorization"] for r in requests] == ["Bearer sk-secret-123"] * 2


def test_openai_a_non_json_success_body_is_a_plain_error():
    engine, _, _ = openai_engine(lambda r, n: httpx.Response(200, text="<html>"))
    with pytest.raises(RuntimeError, match="unexpected"):
        engine.transcribe(SILENCE, "en")


# ---- the real model on this machine

_mlx_ready = (
    base.current_platform() == "darwin-arm64"
    and importlib.util.find_spec("mlx_whisper") is not None
    and MlxWhisperEngine().model_cached()
)


@pytest.mark.local
@pytest.mark.skipif(not _mlx_ready, reason="needs Apple Silicon, mlx-whisper and the cached model")
def test_mlx_transcribes_fixture():
    with wave.open(str(SPEECH)) as w:
        assert w.getframerate() == 16_000 and w.getnchannels() == 1
        audio = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
    engine = MlxWhisperEngine()
    assert engine.available() == (True, "")
    engine.prepare(lambda *a: None)
    text = engine.transcribe(audio, "ru").lower()
    assert any(word in text for word in ("встреч", "план", "недел", "начнем")), text


def _hub_with_two_byte_bars(monkeypatch, tmp_path, during=None):
    """huggingface_hub 2.x: snapshot_download makes a transfer bar and a reconstruct bar, both in bytes
    and both with the full size as total."""

    class FakeTqdm:
        def __init__(self, *args, **kwargs):
            self.total = kwargs.get("total")
            self.unit = kwargs.get("unit")

        def update(self, n=1):
            pass

        def close(self):
            pass

    def snapshot_download(repo_id, **kwargs):
        if kwargs.get("local_files_only"):
            raise OSError("not cached")
        cls = kwargs["tqdm_class"]
        transfer = cls(name="huggingface_hub.snapshot_download.transfer", total=0, unit="B")
        reconstruct = cls(name="huggingface_hub.snapshot_download", total=0, unit="B")
        transfer.total = reconstruct.total = 1000  # set as attributes, as the hub does
        for _ in range(10):
            if during:
                during()
            transfer.update(100)
            reconstruct.update(100)
        return str(tmp_path)

    fake_module(monkeypatch, "huggingface_hub", snapshot_download=snapshot_download)
    fake_module(monkeypatch, "huggingface_hub.utils", tqdm=FakeTqdm)


def test_hf_fetch_counts_the_bytes_once_with_two_hub_bars(monkeypatch, tmp_path):
    _hub_with_two_byte_bars(monkeypatch, tmp_path)
    seen: list[tuple] = []
    _hf.fetch("org/model", None, lambda *a: seen.append(a))
    byte_reports = [a for a in seen if a[0] is not None]
    assert byte_reports[-1][:2] == (1000, 1000)  # not 2000 / 2000
    assert all(total == 1000 for _, total, _ in byte_reports)


def test_hf_fetch_stops_at_the_next_chunk_once_cancelled(monkeypatch, tmp_path):
    chunks = []
    _hub_with_two_byte_bars(monkeypatch, tmp_path, during=lambda: chunks.append(1) or _hf.cancel())
    with pytest.raises(_hf.DownloadCancelled):
        _hf.fetch("org/model", None, lambda *a: None)
    assert len(chunks) == 1
    # a new fetch starts uncancelled
    _hub_with_two_byte_bars(monkeypatch, tmp_path)
    assert _hf.fetch("org/model", None, lambda *a: None) == str(tmp_path)


def test_faster_whisper_falls_back_to_the_cpu_when_cuda_libraries_are_missing(monkeypatch):
    """Windows: CTranslate2 finds the GPU but cuBLAS is not installed; the error comes at the first
    transcription. The engine moves to the CPU (int8) for good instead of failing every utterance."""
    state = install_fake_faster(monkeypatch, [Seg("ok")])
    import faster_whisper

    real = faster_whisper.WhisperModel

    class GpuBroken(real):
        def __init__(self, path, **kwargs):
            super().__init__(path, **kwargs)
            self.device = kwargs["device"]

        def transcribe(self, audio, **kwargs):
            if self.device != "cpu":
                raise RuntimeError("Library cublas64_12.dll is not found or cannot be loaded")
            return super().transcribe(audio, **kwargs)

    monkeypatch.setattr(faster_whisper, "WhisperModel", GpuBroken)
    engine = FasterWhisperEngine({"device": "cuda"})
    assert engine.transcribe(SILENCE, "en") == "ok"
    assert engine.transcribe(SILENCE, "en") == "ok"
    assert [kw["device"] for _, kw in state["loads"]] == ["cuda", "cpu"]  # moved once
    assert state["loads"][1][1]["compute_type"] == "int8"


def test_faster_whisper_falls_back_when_the_gpu_model_cannot_load(monkeypatch):
    state = install_fake_faster(monkeypatch, [Seg("ok")])
    import faster_whisper

    real = faster_whisper.WhisperModel

    def load(path, **kwargs):
        if kwargs["device"] == "cuda":
            state["loads"].append((path, kwargs))
            raise ValueError("This CTranslate2 package was not compiled with CUDA support")
        return real(path, **kwargs)

    monkeypatch.setattr(faster_whisper, "WhisperModel", load)
    engine = FasterWhisperEngine({"device": "cuda"})
    engine.prepare(lambda *a: None)
    assert engine.transcribe(SILENCE, None) == "ok"
    assert [kw["device"] for _, kw in state["loads"]] == ["cuda", "cpu"]


def test_faster_whisper_other_errors_are_not_hidden(monkeypatch):
    install_fake_faster(monkeypatch, [Seg("ok")])
    import faster_whisper

    def load(path, **kwargs):
        raise RuntimeError("Unable to open file 'model.bin'")

    monkeypatch.setattr(faster_whisper, "WhisperModel", load)
    with pytest.raises(RuntimeError, match="model.bin"):
        FasterWhisperEngine({"device": "cuda"}).prepare(lambda *a: None)
