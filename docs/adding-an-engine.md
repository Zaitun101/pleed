# Adding a speech-to-text engine

An engine turns the audio of **one utterance** into text. The pipeline has already cut the call into utterances per speaker (voice activity detection, up to about 28 seconds each, 16 kHz mono float32), so an engine needs no diarization, no timestamps and no voice activity detection of its own. Everything lives in `daemon/src/pleed/engines/`.

## The interface

`engines/base.py` defines the contract (a `typing.Protocol`):

```python
class Engine(Protocol):
    info: EngineInfo                                   # class attribute

    def available(self) -> tuple[bool, str]: ...       # (usable now, reason when not)
    def prepare(self, progress: Progress) -> None: ... # download / load what transcribe needs
    def transcribe(self, audio: np.ndarray, language: str | None) -> str: ...
```

`EngineInfo` fields: `name` (registry key and the name users put in `transcription.engines`), `kind` (`"local"` or `"cloud"`), `languages` (list of ISO 639-1 codes, or `"*"`), `platforms` (tags such as `darwin-arm64`, `windows-amd64`, or `"any"`; see `current_platform()`), `needs_key` (the keychain entry name holding its API key, or `None`).

The constructor takes one argument, the engine's options: `cls(options)`, where `options` is the `[transcription.options.<name>]` table of the user's config (a mapping, possibly empty).

Rules for each method:

- **`available()`** is cheap and never imports heavy dependencies or touches the network. Check that the package is installed with `_whisper.module_available("name")` (it does not import), that the platform fits, and that a needed key is present (`secrets.get(...)`). When it is not usable, return a reason that tells the user the fix, for example `"foo is not installed: pip install 'pleed[foo]'"`. The reason is shown by `pleed engines list`, `pleed doctor` and the settings page.
- **`prepare(progress)`** downloads or loads whatever `transcribe` needs and reports through `progress(done_bytes, total_bytes, message)` (the byte counts are `None` when there is nothing to count). It runs in `pleed setup`, `pleed engines test` and at the start of a pipeline run. For models from Hugging Face use the helpers in `engines/_hf.py` (`fetch`, `model_cached`).
- **`transcribe(audio, language)`** returns the text of the utterance (`""` for silence or empty input). `language` is an ISO code, or `None` to detect. Calls are sequential, one job per pipeline process, so an engine need not be thread-safe, but it must keep a loaded model between calls. Import heavy dependencies inside the method or in `prepare`, never at module import time: the module is imported whenever the daemon starts, with or without the extra installed.
- Optional **`model_cached() -> bool`**: whether the local model is on disk. When present it feeds `engines list` and the `model_cached` doctor check.

## Errors

- Raise **`PermanentEngineError`** when the engine cannot work for the rest of this run: a revoked or missing key, an exhausted quota, a model that cannot load. The pipeline stops using the engine and moves to the next one of the chain, instead of failing every remaining utterance.
- Raise any other exception (`RuntimeError` with a useful message) when only this call failed. The utterance goes to the next engine of the chain; an engine that fails three utterances in a row is dropped for the run as well.
- Retry transient failures inside the engine (timeouts, 429, 5xx) with a bounded backoff, as `_cloud.py` does for the REST engines, and only then raise.
- **Never put a key, a token or audio content in an exception message or a log line.** Messages end up in `session.json`, `pleed sessions`, the settings page and logs.

If every engine of the chain fails for every utterance the job fails with the reasons per engine (`pleed retry <id>` runs it again after the fix).

## Keys

An engine that needs a key sets `needs_key` to a short keychain entry name (the existing ones use the engine name, such as `"openai"`), and reads the key with `pleed.secrets.get(needs_key)`. Keys live only in the OS keychain under the service `pleed`; never in the TOML config, in logs, or in API responses. `pleed engines key <name>` and `pleed setup` prompt for it with hidden input and store it for you, based on `needs_key`; `describe_all` reports only whether a key is set. A cloud engine must be honest about what it sends: say so in its docstring and in [engines.md](engines.md).

## Steps

1. **Write the engine** in `engines/<module>.py` as a class with the interface above (see `_cloud.py` and `openai_api.py` for a cloud engine and `mlx_whisper.py` / `faster_whisper.py` for local ones; `fake.py` is the scripted engine used by tests).
2. **Register it** in `engines/__init__.py`: import the class and add `"<name>": <Class>` to `registry`. The name is what users put in `transcription.engines`. Settings, the engine list, `engines test`, `engines key` and the doctor all pick it up from the registry, no other wiring is needed.
3. **Make the dependency optional.** Add an extra to `[project.optional-dependencies]` in `daemon/pyproject.toml` (existing: `mlx`, `faster`, and the empty `openai`, `groq`, `deepgram`, `elevenlabs` of the cloud engines, which need only `httpx`), keep the base install free of it, and make `available()` say `pip install 'pleed[<extra>]'` when it is missing. A package with no usable PyPI release can be installed by a separate command instead, as GigaAM is (`install_method.ENGINE_REQUIREMENTS`). Add a local engine's models with their download sizes to `engines/catalog.py` if the wizard and the settings page should offer them.
4. **Document it** in [engines.md](engines.md): a row of the engine table (where it runs, languages, install, default model, what leaves the machine), its options, and for a cloud engine the provider's official data-use page. Add its options to [settings.md](settings.md#transcription).
5. **Test it** in `daemon/tests/test_engines.py` (see the existing tests for the patterns):
   - it implements `Engine`; `available()` says why it is not usable (missing package, missing key, wrong platform);
   - `transcribe` on empty audio returns `""`;
   - the request or call shape and the options (`model`, language passed only when set);
   - error mapping: a key/quota/model failure raises `PermanentEngineError`, a bad single call raises a plain error, transient failures are retried and then raised;
   - the key never appears in an exception message or in the logs;
   - a test that needs a real model is marked `local` and skipped when the model is absent. Cloud engines are tested with a fake transport, never with the network.
6. **Run** `cd daemon && uv run pytest && uv run ruff check`, then `pleed engines list` and `pleed engines test <name>` by hand.

## Language and quality notes

The pipeline gives an engine one speaker's utterance at a time, already trimmed to speech, and applies its own clean-up afterwards (`pipeline/cleanup.py` removes Whisper's stock hallucinations on silence and decoding loops). A Whisper-family engine should still pass `condition_on_previous_text=False` and drop segments that are both likely non-speech and low-confidence, as `engines/_whisper.py` (`keep_segment`, `TEMPERATURES`) shows, so a hallucinated sentence does not repeat across the rest of an utterance.
