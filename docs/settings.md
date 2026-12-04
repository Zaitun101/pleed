# Settings reference

English · [Русский](settings.ru.md)

All settings live in one TOML file, `config.toml`, created with the defaults below the first time pleed starts (`pleed setup` fills it in, keeping what is already there).

| OS | `config.toml` |
|---|---|
| macOS | `~/Library/Application Support/pleed/config.toml` |
| Windows | `%LOCALAPPDATA%\pleed\config\config.toml` |

With the environment variable `PLEED_HOME` set, everything moves under that folder instead: the config in `$PLEED_HOME/config/`, recordings in `$PLEED_HOME/data/`, the default transcript folder in `$PLEED_HOME/transcripts/`. Handy for a second, separate setup or for trying things out.

**Two ways to change a setting.** The settings page (`pleed settings`, or **Settings** in the extension popup) edits almost everything and checks it before saving. Or edit the file in any text editor. The last column of each table below says which. The hooks (run command and webhook) are on purpose set only in the file: the settings page shows them read-only, so no web page can ever make your computer run a command, and the command line has no command that changes them (`pleed hooks test` only runs them). Calendars are added and removed with `pleed calendar` or on the settings page, never by hand (their secret address is not in this file).

**When changes apply.** pleed reads the file for each call it processes, so output, engine, name and alias changes apply from the next transcript (`pleed process <id>` redoes an older one). The extension asks for the recording settings whenever a call starts. `[server] port` needs a restart of the background service (`pleed setup` re-registers it).

A setting the file does not mention has its default. Keys pleed does not know are kept as they are when it saves the file. A broken file is reported by `pleed doctor` (check `config_valid`) with the key at fault.

## The default file

```toml
calendars = []

[general]
own_name = ""
language = "auto"
ui_language = "auto"

[recording]
keep_audio = true
retention_days = 30
exclude = []

[platforms.meet]
enabled = true
start = "ask"

[platforms.telemost]
enabled = true
start = "ask"
choose_recorder = false
recorder_name = "pleed"

[platforms.discord]
enabled = true
start = "ask"

[platforms.zoom]
enabled = true
start = "ask"

[transcription]
engines = ["auto"]

[transcription.options]

[[outputs]]
type = "markdown"
dir = "~/pleed/transcripts"
filename = "{date} {time} {platform} {title}"

[[outputs]]
type = "json"
dir = "~/pleed/transcripts"
filename = "{date} {time} {platform} {title}"

[aliases]

[hooks]
run_timeout_s = 120

[hooks.webhook_headers]

[server]
port = 47811
```

(The file pleed writes has the full path of your home folder in `dir`.)

## general

| Key | Default | Allowed | What it does | Settings page |
|---|---|---|---|---|
| `own_name` | `""` | any text | Your name on your own microphone track. Empty: the name the call page shows for you, else `Me` (`Я` in Russian transcripts). | Names → Your name |
| `language` | `"auto"` | `"auto"` or a language code (ISO 639-1: `en`, `ru`, `de`, …) | The language spoken in your calls, passed to the engine. `auto` detects it per utterance. `ru` also makes unnamed speakers `Участник N` and is required for GigaAM. | Transcription → Spoken language |
| `ui_language` | `"auto"` | `"auto"`, `"en"`, `"ru"` | Language of the settings page and of `pleed setup` and `doctor`. `auto` follows the browser or system. | the language menu at the top right |

```toml
[general]
own_name = "Alex"
language = "en"
ui_language = "auto"
```

## recording

| Key | Default | Allowed | What it does | Settings page |
|---|---|---|---|---|
| `keep_audio` | `true` | `true`, `false` | Keep the audio of a finished call, so it can be transcribed again later (`pleed process <id>`). `false` deletes it as soon as the transcript is written. | Recording → Keep the audio after transcribing |
| `retention_days` | `30` | whole number, 0 or more | Days after processing until the audio is deleted (checked every hour). `0` deletes it right away. Transcripts are never deleted. The audio of a call that is not `done` is never deleted, a retry needs it. | Recording → Delete the audio after |
| `exclude` | `[]` | list of texts | A call whose title or meeting code contains one of these (any case) is never recorded: nothing is kept, in the browser or on disk. Telemost and Zoom never show a title, so only the meeting code can match there. | Recording → Never record |

```toml
[recording]
keep_audio = true
retention_days = 14
exclude = ["1:1 with HR", "abc-defg-hij"]
```

## platforms

One table per call platform: `meet`, `telemost`, `discord`, `zoom`. All four platforms have an adapter, each tested live in at least one browser (see the [README](../README.md#platform-limits) for what works where).

| Key | Default | Allowed | What it does | Settings page |
|---|---|---|---|---|
| `enabled` | `true` | `true`, `false` | Record calls on this platform at all. | Recording → Platforms → On (also the switch in the extension popup) |
| `start` | `"ask"` | `"always"`, `"ask"`, `"manual"` | How a recording starts: **always** records every call; **ask** shows a banner "Record this call?" in each call; **manual** records only when you press **Record this call** in the popup. With `ask` and `manual` nothing leaves the page until you agree, see [privacy.md](privacy.md#consent-and-start-modes). | Recording → Platforms → Start |
| `engines` | not set | list of engine names | The engine chain for this platform's calls, replacing `transcription.engines`. Not set or empty: the main chain. | Transcription → Per platform |
| `telemost.choose_recorder` | `false` | `true`, `false` | Show the recording chooser in the popup for Telemost. Each call waits for a mode selection, even with `start = "always"`. Both modes respect the platform switch and meeting exclusions. | Recording → Telemost recording mode |
| `telemost.recorder_name` | `"pleed"` | 1–24 characters | Name shown for the visible guest, with a transcription notice at the front. The prefix is `Стенограмма ·` by default and `Transcribing ·` when `general.ui_language = "en"`. The settings page shows the full name before saving. | Recording → Telemost recording mode |

```toml
[platforms.meet]
enabled = true
start = "always"

[platforms.zoom]
enabled = true
start = "ask"
engines = ["deepgram", "auto"]
```

## transcription

| Key | Default | Allowed | What it does | Settings page |
|---|---|---|---|---|
| `engines` | `["auto"]` | list of `auto`, `mlx-whisper`, `faster-whisper`, `gigaam`, `openai`, `groq`, `deepgram`, `elevenlabs` | Engines tried in order for each utterance; the next one takes over when one is unavailable or fails. `auto` = `mlx-whisper` on Apple silicon, `faster-whisper` elsewhere. Empty: `["auto"]`. | Transcription → Engine chain |
| `options.<engine>` | `{}` | table | Options of one engine (below). | the model field on each engine's card |

Engine options (all optional; full details in [engines.md](engines.md)):

| Engine | Key | Default | What it is |
|---|---|---|---|
| `mlx-whisper` | `model` | `mlx-community/whisper-large-v3-turbo` | Hugging Face repo id or a folder (`~/…` allowed) |
| `faster-whisper` | `model` | `large-v3-turbo` | size (`small`, `medium`, `large-v3-turbo`, `large-v3`, …), repo id or folder |
| | `device` | `auto` | `auto`, `cpu` or `cuda` |
| | `compute_type` | `auto` | CTranslate2 compute type, e.g. `int8`, `float16` |
| `gigaam` | `model` | `v4_rnnt` | also `v4_ctc`, `v3_e2e_rnnt` |
| | `device` | chosen by the `gigaam` package | e.g. `cpu`, `cuda` |
| | `download_root` | `~/.cache/gigaam` | where the model is kept |
| `openai` | `model` | `gpt-4o-transcribe` | |
| `groq` | `model` | `whisper-large-v3-turbo` | `whisper-large-v3` is the slower one |
| `deepgram` | `model` | `nova-3` | |
| `elevenlabs` | `model` | `scribe_v3` | `scribe_v2` is the previous one |

API keys are never in this file: `pleed engines key <name>` puts them in the system keychain.

```toml
[transcription]
engines = ["auto", "openai"]

[transcription.options.faster-whisper]
model = "medium"
device = "cpu"
compute_type = "int8"
```

## outputs

Each `[[outputs]]` block writes one file per call. Use several blocks for several formats or folders.

| Key | Default | Allowed | What it does | Settings page |
|---|---|---|---|---|
| `type` | required | `markdown`, `json`, `srt`, `vtt`, `txt` | The format. Markdown: front matter and one block per run of speech. JSON: the full transcript with timings and attribution. SRT and WebVTT: subtitles, one cue per segment, `Name: text`. Plain text: a short header and `[HH:MM:SS] Name: text` lines. | Outputs → Formats |
| `dir` | required (`~/pleed/transcripts` in the default file) | an absolute path, or one starting with `~` | The folder; created when missing. | Outputs → Folder |
| `filename` | `"{date} {time} {platform} {title}"` | text with placeholders | File name without the extension. Placeholders: `{date}` (2026-12-04), `{time}` (start time, 1030), `{platform}` (meet), `{title}` (calendar or page title), `{code}` (meeting code), `{session}` (session id). Unsafe characters are replaced; a name already taken by another call gets ` (2)`. | Outputs → File name (with a preview) |
| `template` | not set (built-in) | path to a Jinja2 file | Markdown only: your own template. | Outputs → Markdown template |

Reprocessing a call overwrites the files it wrote before, but never a file you have edited since: that one is left alone and the new transcript gets a new name.

```toml
[[outputs]]
type = "markdown"
dir = "~/Notes/Calls"
filename = "{date} {title}"
template = "~/Notes/templates/call.md.j2"

[[outputs]]
type = "srt"
dir = "~/pleed/subtitles"
filename = "{date} {time} {code}"
```

### Your own Markdown template

The template runs in a sandbox (it cannot read files or change the transcript) and an unknown name is an error, reported in `pleed sessions --json` and on the settings page. What it gets:

| Name | What |
|---|---|
| `meta` | `title`, `date`, `duration`, `platform`, `meeting_code`, `engine`, `model`, `participants` (display names), `attribution_coverage`, `incomplete`, `calendar` (`label`, `event_title`, `invitees`, `agenda`, or none) |
| `blocks` | runs of one speaker: `name`, `speaker_id`, `start` and `end` (`HH:MM:SS` from the call start), `text` |
| `speakers` | speaker id → display name (after aliases) |
| `transcript` | the whole transcript (as in the JSON output) |

Filters: `yaml` (a safe YAML value, for front matter) and `md_escape` (for names and titles in the text). The built-in template is `daemon/src/pleed/outputs/templates/default.md.j2`; a minimal one:

```jinja
# {{ meta.title | md_escape }} ({{ meta.date }})
{% for b in blocks %}
[{{ b.start }}] **{{ b.name | md_escape }}**: {{ b.text }}
{% endfor %}
```

## aliases

Show a participant under another name, in every output. The left side is the name exactly as the call shows it (case and extra spaces do not matter), the right side the name to write.

| Key | Default | Settings page |
|---|---|---|
| `"<name in the call>" = "<name to write>"` | none | Names → Aliases |

```toml
[aliases]
"Alexander Petrov" = "Sasha"
"Conference Room 4" = "Office"
```

## hooks

Run after each transcript is written. Set only in this file: the settings page shows them read-only, and the command line cannot change them. Its one hooks command, `pleed hooks test [--session <id>]`, runs both against a finished call (default: the newest one) exactly as a real run would, sending a real `transcript.ready` payload, and leaves the session unchanged. A failing hook never fails the call: the transcript is `done`, the failure shows in `pleed status`, `pleed sessions` and on the settings page, and `pleed retry <id>` runs the hooks again without transcribing.

| Key | Default | Allowed | What it does |
|---|---|---|---|
| `run_command` | not set | list of strings | A command and its arguments, run directly (never through a shell). Environment: `PLEED_TRANSCRIPT` (the first Markdown or JSON output, or empty), `PLEED_SESSION` (the session id), `PLEED_OUTPUTS` (JSON list of every file written). Working directory: the first output's folder. Use absolute paths: the background service has a short `PATH`. |
| `run_timeout_s` | `120` | whole number, 1 or more | The command is stopped after this many seconds. |
| `webhook_url` | not set | `https://…` or `http://…` | Receives a `POST` with JSON: `event` (`transcript.ready`), `session`, `title`, `platform`, `started_at` (UTC, ISO 8601), `duration_s`, `outputs` (paths), `transcript` (the JSON output). Timeout 15 s; up to 3 attempts (2 s and 8 s apart) on network errors and HTTP 408, 429, 500, 502, 503, 504. The same call can be delivered more than once (data that arrived late is processed again; a stop during the hooks reruns them): deduplicate by `session`. |
| `webhook_headers` | `{}` | table of header name → value | Extra headers. A value `keychain:<name>` is read from the system keychain (service `pleed`) when the webhook is sent, so tokens stay out of this file. |

```toml
[hooks]
run_command = ["/usr/local/bin/notify-transcript", "--quiet"]
run_timeout_s = 60
webhook_url = "https://example.com/hooks/pleed"

[hooks.webhook_headers]
Authorization = "keychain:webhook-token"
```

Store the keychain value with the `keyring` package that comes with pleed, using the Python of the pleed install (for a uv install it is in `uv tool dir`):

```sh
"$(uv tool dir)/pleed/bin/python" -c "import keyring, getpass; keyring.set_password('pleed', 'webhook-token', getpass.getpass('Header value: '))"
```

It asks for the value (for example `Bearer <token>`) without showing it and keeps it out of your shell history. On Windows, in PowerShell, the interpreter is in a different place:

```powershell
& "$(uv tool dir)\pleed\Scripts\python.exe" -c "import keyring, getpass; keyring.set_password('pleed', 'webhook-token', getpass.getpass('Header value: '))"
```

Or use the system's own tool: on macOS the Keychain Access app (a password item with the service `pleed` and the account `webhook-token`); on Windows the value lives in the Credential Manager, where `keyring` puts it. The resolved value is never logged or shown; the settings page shows plain header values masked.

```sh
pleed hooks test                    # run both against the newest finished call
pleed hooks test --session <id>     # or a given one
```

## server

| Key | Default | Allowed | What it does | Settings page |
|---|---|---|---|---|
| `port` | `47811` | 1 to 65535 | The port pleed listens on, on `127.0.0.1` only. | shown in About, not editable |

Change it only if another program holds 47811 (`pleed doctor`, check `port_owner`). The browser extension is built for port 47811: with another port it cannot reach pleed unless you build it yourself for that port.

## calendars

One `[[calendars]]` block per connected calendar, written by `pleed calendar add` or the settings page. Details in [calendar.md](calendar.md).

| Key | Default | Allowed | What it does | Settings page |
|---|---|---|---|---|
| `id` | made from the label | lowercase letters, digits, `-`, up to 32 characters | Names the calendar and its keychain entry (`calendar:<id>`). Do not change it by hand. | not shown |
| `label` | `""` (the calendar's own name) | any text | The name shown for it and written into transcripts. | Calendar → Name and your addresses |
| `self_emails` | `[]` | list of addresses | Your addresses in this calendar: events you declined are ignored. | Calendar → Name and your addresses |
| `enabled` | `true` | `true`, `false` | `false` keeps the calendar but stops syncing and using it. | Calendar → the switch on its card |

The secret address is never in this file; a `url` key is refused with a message that says how to store it.

```toml
[[calendars]]
id = "work"
label = "Work"
self_emails = ["you@example.com"]
enabled = true
```
