# Privacy

English · [Русский](privacy.ru.md)

pleed records other people's voices, so here is exactly what it keeps, where, for how long, and what ever leaves your computer.

## What leaves your computer

Nothing about you or your calls. pleed has no telemetry, no analytics, no accounts and no update check; the only request it makes on its own is the download of the signed Firefox extension described below. Four things you can turn on send data out, each only to the place you chose:

| You configure | What is sent | To whom |
|---|---|---|
| A cloud engine (`openai`, `groq`, `deepgram`, `elevenlabs`) | the audio of each utterance (up to about 28 seconds, 16 kHz mono) and, when set, the language. Never the call title, names or link. | that provider, over HTTPS. Their terms: [engines.md](engines.md#cloud-engines) |
| [Improve with AI](ai-refine.md) (`refine.enabled`) with Claude Code, Codex or a cloud API | the text of each line as recognised, with the speaker's display name; your glossary; your name, aliases, the participants' names, the calendar event's title and invitees. Never the audio. With Ollama, LM Studio or another `localhost` address nothing leaves; your own command gets the same text on its input. A cloud second engine (`refine.second_engine`) sends the audio of each line, like a cloud engine. | Anthropic (Claude Code), OpenAI (Codex) or the service you picked, under your own account or key ([details](ai-refine.md#what-leaves-your-computer)) |
| A webhook (`hooks.webhook_url`) | a summary of each transcript and the full transcript as JSON | the address you set |
| A calendar | nothing about your calls: pleed downloads the calendar feed every 10 minutes | your calendar provider |

A run command (`hooks.run_command`) runs a program on your computer; what it does with the transcript is up to that program. Local engines download their model once (from Hugging Face; GigaAM from Sber's servers) and send nothing. For a Firefox-family browser, `pleed setup`, `pleed extension` and the refresh after an update download the Mozilla-signed extension of their own version from the project's GitHub releases (only while the copy on disk is not that build); the request carries nothing but the version in its address, and GitHub sees it like any download (your IP address and the HTTP client's name).

## Inside your computer

- The extension records in the call page and sends the audio to the extension's background, which sends it over `127.0.0.1` to the pleed program on the same computer. The program listens only on the loopback address, so other machines on your network cannot reach it.
- Every request needs a token created by pairing (a 6-digit code, valid 10 minutes, usable once). Requests from web pages other than the extension and the settings page are refused.
- The call page cannot command the extension: it can only pass audio and call events, and only after recording is allowed.

## What is stored where

| What | Where | How long |
|---|---|---|
| Settings | `config.toml` in the config folder (below) | until you change them |
| Pairings | `tokens.json`, `pairing.json` in the config folder: only SHA-256 hashes of tokens and codes, files readable only by your user (mode 0600 on macOS, your profile's permissions on Windows) | until `pleed uninstall`; settings-page keys expire after 1 hour |
| Recorded audio | `sessions/<id>/streams/` in the data folder, one file per participant track (WebM/Opus, 32 kbit/s) | deleted `recording.retention_days` (default 30) days after the call is processed, or right after with `keep_audio = false`. Audio of a call that is not finished processing is kept, a retry needs it. |
| Call events | `sessions/<id>/events.jsonl` and `session.json` in the data folder: who was in the call and when they spoke, by platform ids and names, the title | not deleted automatically (small; needed to process the call again) |
| Internal transcript | `sessions/<id>/transcript.json` in the data folder | not deleted automatically |
| AI refine progress | `sessions/<id>/refine.partial.jsonl` in the data folder: the model's answers per line, so a stopped pass resumes and **Improve again** needs no new request | not deleted automatically; a new transcription of the call drops it |
| AI refine problems | `sessions/<id>/refine.log` in the data folder: the provider's own error output when the AI pass fell back or stopped part-way (an API key in it is masked) | replaced by the next pass; removed when a pass completes |
| Glossary suggestions | `glossary-suggestions.json` in the data folder: words the AI wrote that no engine heard, and in which calls | not deleted automatically; capped at 2000 words, the least seen go first |
| Your transcripts | the output folders you chose (default `~/pleed/transcripts`) | never deleted by pleed, not even by `pleed uninstall` |
| Calendar copy | `calendar/<id>.json` in the data folder: events from 2 days back to 14 days ahead, with titles, times, invitees and up to 4000 characters of each text field | replaced at each sync; removed with the calendar |
| Bundled extension | `extension/` in the data folder (with `pleed-signed.xpi`, the Mozilla-signed Firefox build, when one was downloaded) | replaced on each update |
| Log | `daemon.log` in the data folder (written by the background service on macOS and Windows) | not rotated yet; delete it any time. It never contains keys, calendar addresses or webhook tokens. |
| API keys, calendar addresses, webhook secrets | the system keychain (macOS Keychain, Windows Credential Manager), service `pleed` | until you remove them; `pleed uninstall` removes the engine keys, the calendar addresses and the [AI refine](ai-refine.md) keys of the preset services (OpenAI, OpenRouter, Ollama, LM Studio) and of the address in your settings. A webhook secret you stored yourself stays, and so does an AI refine key for an address your settings no longer name: remove it with `pleed refine key --for <address> --delete` before uninstalling |
| Recordings waiting to be sent | the browser's extension storage (IndexedDB), up to 500 MB, when the pleed program is not running | sent and removed when it is back |

Folders, per OS:

| OS | Config folder | Data folder |
|---|---|---|
| macOS | `~/Library/Application Support/pleed` | `~/Library/Application Support/pleed` |
| Windows | `%LOCALAPPDATA%\pleed\config` | `%LOCALAPPDATA%\pleed\data` |
| any, with `PLEED_HOME` set | `$PLEED_HOME/config` | `$PLEED_HOME/data` |

To delete one call completely, remove its folder `sessions/<id>/` from the data folder and its files from your output folders. `pleed uninstall` removes the service, pairings, settings, all sessions, the engine keys, the calendar addresses and the AI refine keys it can name (above) in one go; your transcripts stay. Models stay in their caches (`~/.cache/huggingface`, `~/.cache/gigaam`).

## Consent and start modes

Each platform has a start mode (`platforms.<name>.start`, or **Recording → Platforms** on the settings page):

| Mode | What happens |
|---|---|
| `always` | Every call on that platform is recorded from its start. |
| `ask` (the default) | A banner "Record this call? Record / No" appears at the top centre of the call page, with an "always record calls in this platform" switch (it applies only together with **Record**). On **Record** (or **Record this call** in the popup) the recording is kept from the start of the call. On **No** nothing is kept and that page does not ask again. |
| `manual` | Like `ask` without the banner: nothing is kept until you press **Record this call** in the popup. |

In `ask` and `manual` the page holds the audio and call events in memory while it waits, for at most 10 minutes (and at most 64 MB). Until you agree, none of it leaves the page: not to the extension's storage, not to the pleed program. On **No**, after 10 minutes, or when the limit is reached, it is discarded. This is what lets a late **Record** still give you the whole call.

**Stop recording** in the popup stops a running recording at any time. `recording.exclude` ("Never record" on the settings page) keeps calls whose title or meeting code contains one of your patterns out for good: nothing is recorded or kept. `platforms.<name>.enabled = false` switches a platform off.

## Recording laws

Laws about recording conversations differ between countries and regions: some allow recording a call you take part in, others require every participant's consent, and workplaces often have their own rules. pleed does not announce itself in the call and does not tell the other participants; whether and how to inform them is your responsibility. This page is not legal advice; when in doubt, ask everyone first.
