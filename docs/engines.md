# Speech-to-text engines

English · [Русский](engines.ru.md)

An engine turns speech into text. pleed has already split the call into utterances per speaker (up to about 28 seconds each), so an engine only ever hears one person at a time and never decides who is speaking. You can use one engine or a chain of them, the same for every call or different per platform.

## Which one

| Engine | Runs | Languages | Install | Default model | What leaves your computer |
|---|---|---|---|---|---|
| `mlx-whisper` | on this Mac, on the Apple silicon GPU | about 100 (Whisper) | extra `mlx` | `mlx-community/whisper-large-v3-turbo` | nothing |
| `faster-whisper` | on this computer, CPU (CUDA on Windows where it is set up) | about 100 (Whisper) | extra `faster` | `large-v3-turbo` | nothing |
| `gigaam` | on this computer | Russian only | separate command, see [GigaAM](#gigaam) | `v4_rnnt` | nothing (the model is downloaded once from Sber) |
| `openai` | OpenAI's servers | many | included | `gpt-4o-transcribe` | the audio of each utterance |
| `groq` | Groq's servers | many (Whisper) | included | `whisper-large-v3-turbo` | the audio of each utterance |
| `deepgram` | Deepgram's servers | many | included | `nova-3` | the audio of each utterance |
| `elevenlabs` | ElevenLabs' servers | many | included | `scribe_v3` | the audio of each utterance |

- **Apple silicon Mac:** `mlx-whisper`. This is what `auto` means on such a Mac.
- **Any other computer:** `faster-whisper` (what `auto` means there). On a slow CPU pick `small` or `medium` instead of the default model.
- **NVIDIA card on Windows:** `faster-whisper` can use it through CUDA, and setup recommends the card only when all three hold: the driver supports CUDA 12 or newer (`nvidia-smi` is on your `PATH` and reports `CUDA Version: 12` or higher), the card has at least 3500 MiB of video memory (a 4 GB card reports a little less), and Windows can load the cuBLAS library `cublas64_12.dll` and the cuDNN 9 library (`cudnn_ops64_9.dll` or `cudnn64_9.dll`). The Python packages do not bring those libraries on Windows: install them from NVIDIA and keep their folder on your `PATH`. If any is missing, setup picks the CPU model instead.
- **Russian calls:** `gigaam` is an option next to Whisper; keep a Whisper engine after it in the chain for calls in other languages.
- **Slow machine, or no room for a model:** a cloud engine. You need an account and an API key with the provider, and the provider bills you.

`pleed engines list` shows every engine, whether it can run here, why not, and which one your settings use:

```sh
pleed engines list
```

The extras (`mlx`, `faster`, `openai`) are chosen when you install pleed ([install-macos.md](install-macos.md#1-install-pleed)). When an engine is missing, `pleed engines list`, `pleed doctor` and the settings page print the exact command that adds it to your install.

## Local models

`mlx-whisper` and `faster-whisper` download their model from Hugging Face on first use (into the Hugging Face cache, `~/.cache/huggingface`). `pleed setup` does the download with a progress bar; `pleed engines test <name>` does the same at any time. Sizes measured on 2026-12-04; speed relative to `large-v3` (from OpenAI's Whisper table):

| Model | `mlx-whisper` value | `faster-whisper` value | Download | Speed |
|---|---|---|---|---|
| small | `mlx-community/whisper-small-mlx` | `small` | about 480 MB | 4x |
| medium | `mlx-community/whisper-medium-mlx` | `medium` | about 1.5 GB | 2x |
| large-v3-turbo (default) | `mlx-community/whisper-large-v3-turbo` | `large-v3-turbo` | about 1.6 GB | 8x |
| large-v3 | `mlx-community/whisper-large-v3-mlx` | `large-v3` | about 3.1 GB | 1x |

The `model` option also takes any other Hugging Face repository id, or a folder on disk (a path starting with `~` is in your home folder):

```toml
[transcription.options.mlx-whisper]
model = "mlx-community/whisper-large-v3-turbo"

[transcription.options.faster-whisper]
model = "medium"           # a size, a Hugging Face repo id, or a folder such as "~/models/whisper"
device = "auto"            # auto, cpu or cuda
compute_type = "auto"      # CTranslate2 compute type, e.g. int8, float16
```

The settings page offers the same models (with "Other…" for a repo id or folder) on each engine's card.

## GigaAM

[GigaAM](https://github.com/salute-developers/GigaAM) is Sber's open speech recognition for Russian. It runs on your computer and is trained for Russian only. Know three things before you install it:

- **Russian only.** GigaAM is used only when the spoken language is set to Russian (`general.language = "ru"`, "Spoken language" on the settings page). With `auto` or another language it is skipped for that call and the next engine of the chain takes over, so put a Whisper engine after it.
- **A heavy install.** It is not an extra of pleed (its release on PyPI is outdated), it is installed from a pinned commit of its repository, and it pulls in PyTorch: several GB of downloads. It also needs `ffmpeg` on your `PATH` (`brew install ffmpeg` on macOS, `winget install ffmpeg` on Windows).
- **Unchecked weights.** On first use the `gigaam` package downloads its model (about 490 MB for `v4_rnnt`) from Sber's servers into `~/.cache/gigaam`. pleed cannot check those files against a known hash; you trust Sber's server and the connection to it.

The install command depends on how you installed pleed: `pleed engines list` prints yours on the `gigaam` line. For the uv install from git it looks like this (with your extras in the brackets):

```sh
uv tool install --force "pleed[mlx,openai] @ git+https://github.com/Zaitun101/pleed#subdirectory=daemon" --with "gigaam[torch] @ git+https://github.com/salute-developers/GigaAM@e9bbf2e773eedd217c6f0d3b89b9728c41332b7d"
```

`pleed setup` shows the command but does not run it. Then:

```toml
[general]
language = "ru"

[transcription]
engines = ["gigaam", "auto"]

[transcription.options.gigaam]
model = "v4_rnnt"          # also v4_ctc and v3_e2e_rnnt
# device = "cuda"          # default: chosen by the gigaam package
# download_root = "~/models/gigaam"   # default ~/.cache/gigaam
```

## Cloud engines

A cloud engine sends the audio of each utterance (16 kHz mono WAV, up to about 28 seconds) to the provider over HTTPS, with the model name and, when you set one, the language. The call's title, the participants' names and the meeting link are never sent. The provider bills your account for the audio it transcribes.

Store the key once; it goes into the system keychain (service `pleed`, entry named after the engine), never into the settings file or logs:

```sh
pleed engines key openai
```

The key is asked with hidden input. The same works for `groq`, `deepgram` and `elevenlabs`; `pleed setup --custom` asks for it when you pick a cloud engine. To replace a key, run the command again.

A key that the provider rejects, or an exhausted quota (Groq's per-day limits included), takes the engine out of the chain for the rest of that call, and the next engine takes over.

What each provider says about the audio you send, from its own pages as read on 2026-12-04. These terms change; read the current version before you send other people's voices.

| Engine | Provider's page | What it said on 2026-12-04 |
|---|---|---|
| `openai` | [Your data (OpenAI API)](https://platform.openai.com/docs/guides/your-data) | API data is not used for training unless you opt in; the audio transcription endpoint lists no abuse-monitoring retention and is eligible for zero data retention. |
| `groq` | [Your data (GroqCloud)](https://console.groq.com/docs/your-data) | Inference inputs are not retained by default; inputs and outputs may be logged for up to 30 days when troubleshooting errors or investigating abuse (you can opt out in Data Controls). |
| `deepgram` | [Privacy policy](https://deepgram.com/privacy) | Deepgram may use content to train and improve its models unless you opt out per request; pleed does not set that opt-out. |
| `elevenlabs` | [Privacy policy](https://elevenlabs.io/privacy-policy) | Inputs may be used to train its models; you can opt out in the "Data use" settings of your account. |

Options: `model` for each cloud engine, for example:

```toml
[transcription.options.openai]
model = "gpt-4o-transcribe"

[transcription.options.groq]
model = "whisper-large-v3-turbo"   # whisper-large-v3 is slower and a little more accurate

[transcription.options.deepgram]
model = "nova-3"

[transcription.options.elevenlabs]
model = "scribe_v3"                # scribe_v2 is the previous generation
```

## The chain and per-platform chains

`transcription.engines` is a list tried from the first to the last. For each utterance the first engine that works is used; when one is not available (not installed, no key, wrong language) or fails, the next takes over. An engine that fails three utterances in a row, or reports a problem that will not go away (rejected key, exhausted quota, missing model), is dropped for the rest of that call. If no engine transcribes anything the call is `failed` with the reason of each engine, and `pleed retry <id>` runs it again after you fixed it. If only some utterances failed, the transcript is written and marked `incomplete`.

```toml
[transcription]
engines = ["auto", "openai"]       # local first, the cloud only when the local engine fails
```

`auto` is `mlx-whisper` on Apple silicon and `faster-whisper` elsewhere. An empty list means `["auto"]`.

The chain is a fallback: one engine transcribes each utterance. To have a second engine transcribe every utterance too, so that an AI merges the two texts, use the second opinion of [Improve with AI](ai-refine.md#second-opinion-a-second-engine) (`refine.second_engine`).

A platform can have its own chain, which replaces the main one for its calls:

```toml
[platforms.zoom]
engines = ["deepgram", "auto"]
```

On the settings page: **Transcription → Engine chain** (drag to reorder, or Alt+↑ / Alt+↓) and **Per platform**.

The spoken language (`general.language`) is passed to every engine: `auto` lets the engine detect it per utterance; a code such as `ru` or `en` helps with short utterances. It also decides the label of unnamed speakers (`Участник N` for `ru`, else `Speaker N`).

## Testing an engine

- `pleed engines test <name>` prepares the engine (downloads its model if needed). A local engine then transcribes one second of silence and prints how long it took. A cloud engine is only checked for a stored key: no audio is sent and nothing is billed.
- The **Test** button on the settings page transcribes a 6-second sample of synthetic speech (bundled with pleed, not one of your recordings) and shows the text and the time. For a cloud engine it first asks "Send a sample to <provider>?" and sends nothing unless you confirm; the provider may bill that request. The test uses the saved settings, so save first.

To transcribe a recorded call again with another engine, change the chain and run `pleed process <id>` (needs the call's audio, which is kept for 30 days by default, see [settings.md](settings.md#recording)).

Writing a new engine: [adding-an-engine.md](adding-an-engine.md).
