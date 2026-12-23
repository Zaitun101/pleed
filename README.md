# pleed

[Русская версия](README.ru.md)

pleed turns your browser calls into transcripts where every line is under the right name, made on your own computer. A browser extension records each participant of the call as a separate audio track from inside the call page; a small background program on your machine transcribes each track and writes the transcript to a folder you choose, as Markdown, JSON, subtitles or plain text. No meeting bot joins the call, nothing is uploaded unless you pick a cloud engine or a cloud AI to improve the text, and a speaker is never guessed from a voice.

![The settings page: recent calls with their state, duration, speakers and the share of speech with a named speaker](docs/img/section-sessions.png)

## Why

- **Attribution by construction, not by voice.** A transcriber that works from one mixed recording has to guess who spoke from how voices sound, and it gets that wrong when two people sound alike, talk over each other or a new person joins. pleed takes the speaker from the call platform itself: a track that belongs to one participant, or the platform's own "who is speaking" signal. A speaker the platform did not name is written as `Speaker N` (`Участник N` in Russian transcripts), never as a guess. Every transcript says how each speaker was attributed (`stream`: a track of their own; `signal`: picked out of a shared track by the platform's signal; `mixed`: cut out of one mixed recording by the platform's speaking signal; `overlap`: the signal named several people at once, so the line carries all their names; `unresolved`: the platform never named them) and which share of the speech has a named speaker (`attribution_coverage`).
- **Local first.** Recording, storage and transcription happen on your computer. The local engines (Whisper on Apple silicon or on any CPU/GPU, GigaAM for Russian) never send audio anywhere. Cloud engines are optional and clearly marked.
- **No bot in the call.** Nobody is invited, there is no "recorder joined" tile: pleed records what your browser already hears.
- **Optional AI clean-up, never a summary.** [Improve with AI](docs/ai-refine.md) (off by default) has a language model correct what the engine misheard: terms from your glossary, names, invented «Thank you.»s; with a second engine it merges two independent recognitions. Speakers and times never change, the text stays verbatim, and if the model is unavailable you still get the transcript. It runs through Claude Code, Codex, an OpenAI-compatible API (local Ollama or LM Studio included) or your own command; the settings page says where the call's text goes before you turn it on.
- **Yours to plug in.** Several output folders and formats, your own Markdown template, a webhook or a command after each transcript, calendar event titles for calls.

## What works today

| Call platform | Chromium family (Chrome 116+, Edge, Brave, Arc, Vivaldi, Opera, Yandex Browser) | Firefox family (Firefox 128+, Zen, LibreWolf, Floorp) |
|---|---|---|
| Google Meet | Works: tested live in Chrome on 2026-12-04 ([an early-end bug found there is fixed](docs/troubleshooting.md#chrome-a-call-is-marked-as-ended-while-it-goes-on), not yet re-tested live) | Works: tested live in Zen on 2026-12-04. With Meet in a language other than English or Russian, Zen's transcript can come up to 15 minutes late ([why](docs/troubleshooting.md#the-transcript-comes-15-minutes-after-a-call-in-zen)) |
| Yandex Telemost | Recorded in a limited live test in Chrome on Windows 11 ([results](docs/testing.md#telemost), [limits](#platform-limits)) | Works: tested live in Zen on 2026-12-04. 16 of 16 guest phrases under the right speaker; leaving and rejoining, or reloading the page, gives one transcript ([limits](#platform-limits)) |
| Discord (web) | Built; not yet tested live ([limits](#platform-limits)) | Works: tested live in Zen on 2026-12-04. A track per person, speakers attributed right; leaving and rejoining gives one transcript ([limits](#platform-limits); needs Firefox 142+) |
| Zoom (web client) | Works: tested live in Chrome on 2026-12-04, in the mixed-recording mode (one recording cut by Zoom's active-speaker signal: approximate, [limits](#platform-limits)). Every guest phrase went to one consistent speaker; the ends of turns after a pause went to `Unattributed`, a timing bug fixed since and not yet re-tested live | Records: tested live in Zen on 2026-12-04, in the same mixed-recording mode, with the speaker attributed; not graded ([limits](#platform-limits)) |

| Operating system | Status |
|---|---|
| macOS (Apple silicon or Intel) | Supported. Apple silicon uses `mlx-whisper` on the GPU, Intel uses `faster-whisper`. The background service starts at login. |
| Windows 11 (10 not tested) | Works: Meet tested live in Chrome on Windows 11 on 2026-12-04 (all 20 guest phrases it transcribed under the right speaker; the `small` model on the CPU missed 4 of 24). `faster-whisper` on the CPU (CUDA where the card and libraries allow). The background service is a Task Scheduler task that starts at sign-in. Telemost was recorded in a limited live test with Chrome and GigaAM v4 ([results](docs/testing.md#telemost)). Discord, Zoom, the Firefox family and the service across a reboot still await Windows tests ([install](docs/install-windows.md)) |

Safari is not supported. Browsers of the two families other than Chrome and Zen use the same builds but have not been tested.

| Improve with AI | Status |
|---|---|
| Through Claude Code or Codex | Works: tested live on macOS on 2026-12-09, on a recorded one-hour Russian Meet call with GigaAM v4 as the main engine and `mlx-whisper` as the second, Claude Code Haiku and Codex Luna (low): one improved file per format with its header line, «What was corrected», «Undo AI» and «Improve again», the hooks run once per action, and Claude Code logged out gives the transcript without AI and the reason. **Check** on the settings page was clicked live with Claude Code on 2026-12-09 (not clicked with Codex). Not yet tested on Windows |
| Through an OpenAI-compatible API (OpenAI, OpenRouter, Ollama, LM Studio) or your own command | Built; passes its automated tests, not yet tested live with a real service |
| Accuracy | Measured only on Russian work calls with local engines ([numbers](docs/ai-refine.md#how-well-it-works)) |

### Platform limits

«Works: tested live» means a real call in that browser on macOS gave a transcript with the right speakers. What was tested on Windows is in the Windows row below. «Built; not yet tested live» means the adapter is in the extension and passes its automated tests on synthetic calls, but no live call has been run in that browser family yet. Google Meet has passed live in both families. Telemost was tested in Zen and in a limited Chrome run on Windows. Discord was tested in Zen. Zoom was tested in both families in its mixed-recording mode ([the rule](docs/adding-a-platform.md#testing-expectations), [the checklists](docs/testing.md#live-acceptance-telemost-discord-and-zoom)).

- **Telemost** (`telemost.yandex.ru`, `telemost.360.yandex.ru`): Telemost sends the extension one mixed recording of everyone else, so pleed cuts it up by Telemost's own "who is speaking" signal. When two people talk at once the line is one segment named `Anna + Boris`. With more than 12 people, or during a screen share in a narrow window (Telemost then has no speaking slot for some participants), their speech is `Unattributed`. Your own microphone is a separate track, as everywhere.
- **Discord** (`discord.com`, `ptb`, `canary`, in the browser; not the desktop app): one track per person, as on Meet. Needs Firefox 142 or newer in the Firefox family (Discord's own requirement for its encrypted voice). A user you have muted locally is not recorded, because Discord stops sending their audio. A user with a default avatar may stay `Speaker N`, because the name is found through the avatar. Audio of someone's Go Live stream is not recorded.
- **Zoom** (web client on `*.zoom.us`): Zoom picks the audio mode for each meeting, so the result differs between calls. When Zoom uses WebRTC, every person has a track of their own and is named from Zoom's participant list. Otherwise pleed records one mixed recording and cuts it by Zoom's active-speaker signal: approximate, with overlaps and quick exchanges marked (`Anna + Boris`) and `Unattributed` where the signal is missing. Screen-share audio is not recorded. Some meetings block recording tools in the browser; the popup then says so ([details](docs/troubleshooting.md#zoom-the-popup-says-this-meeting-cannot-be-recorded)).

### Not yet

- Yandex «Конспект» (Telemost's own server transcript) as a second source for Telemost calls.
- Telling apart overlapping or quickly alternating speakers by voice. pleed never does this today; the data a later stage would need is kept (the mixed recording stays in the session folder for the usual retention, the raw activity timeline in `events.jsonl`, and every overlap segment lists its speakers).
- Discord Go Live audio.

## Install

### macOS

You need [uv](https://docs.astral.sh/uv/) (`brew install uv`, or `curl -LsSf https://astral.sh/uv/install.sh | sh`) and git. The step-by-step guide is [docs/install-macos.md](docs/install-macos.md).

**1. Install pleed.** On Apple silicon:

```sh
uv tool install "pleed[mlx,openai] @ git+https://github.com/Zaitun101/pleed#subdirectory=daemon"
```

On an Intel Mac, use `pleed[faster,openai]` instead of `pleed[mlx,openai]`. The built browser extension comes with it; Node.js is not needed.

**2. Run the setup.**

```sh
pleed setup
```

It asks nothing. It checks the machine, picks the speech engine and model recommended for it and downloads the model (it shows the size first), takes the defaults (the language detected per call, transcripts in `~/pleed/transcripts` as Markdown and JSON, "ask" before every recording, no calendar), installs the background service, and opens the [Chrome Web Store](https://chromewebstore.google.com/detail/pleed/jnpkgbafoigdbcekfmcpllmlhaiapoff) for Chrome or [addons.mozilla.org](https://addons.mozilla.org/firefox/addon/001046fe250c47e2b3ad/) for Firefox and Firefox-based browsers, or shows installation steps for your other browser. The one thing it needs from you: load the extension and type the 6-digit pairing code it shows into the extension's toolbar popup; keep the terminal open until then. At the end it opens the settings page in your browser: the engine, model, language, your name, folders, formats, recording per platform and the calendar are changed there. `pleed setup --custom` asks about each of them in the terminal instead.

**3. Done.** Join a Google Meet call (try [meet.new](https://meet.new)), press "Record" on the pleed banner, say a few sentences and leave. A few minutes after the call the transcript is in `~/pleed/transcripts`. `pleed doctor` checks everything at any time.

### Windows

Windows: follow [docs/install-windows.md](docs/install-windows.md) (the same steps in PowerShell, with `uv tool install --python 3.12`).

## What you get

A transcript per call, in every format you chose, named like `2026-12-03 1015 meet Weekly sync.md`. The Markdown file (the names are made up):

```markdown
---
date: 2026-12-03
duration: 31min
platform: meet
meeting_code: abc-defg-hij
engine: mlx-whisper
model: mlx-community/whisper-large-v3-turbo
participants: [Alex, Anna, Boris, Speaker 1]
attribution_coverage: 0.93
incomplete: false
calendar:
  label: Work
  event_title: Weekly sync
  invitees: ["anna@example.com", "boris@example.com"]
  agenda: ""
---

# Weekly sync

**Alex**
Morning. Let's go through the release first.

**Anna**
The build is green. Two bugs left, both in the export, I'll have them fixed by Thursday.

**Boris**
I can take the second one, I wrote that part.

**Speaker 1**
Sorry, joined late. Is the demo still on Friday?
```

`Speaker 1` is someone the platform never named: pleed says so instead of guessing. The calendar block appears only when a calendar event matched the call; invitees are listed there, apart from the speakers. SRT and WebVTT subtitles hold one timed cue per segment of speech (`Anna: The build is green…` under its start and end time); the plain-text file has one line per run of speech (`[00:00:06] Anna: The build is green…`); the JSON file holds the full transcript with timings and per-speaker attribution.

## Configuration

Everything is in one TOML file, and almost everything is also on the settings page (`pleed settings`, or **Settings** in the extension popup), in English or Russian, light or dark. The extension popup also has two switches of its own: turn the camera and / or the microphone off whenever you join a Google Meet or Telemost call ([details](docs/settings.md#turn-off-when-joining-extension)).

| What | Where to read |
|---|---|
| Every setting with its default and an example; which ones the settings page edits | [docs/settings.md](docs/settings.md) |
| Speech engines: local or cloud, models, API keys, the fallback chain, what leaves the machine | [docs/engines.md](docs/engines.md) |
| Improve with AI: providers, models, second engine, glossary, statuses, what leaves the machine | [docs/ai-refine.md](docs/ai-refine.md) |
| Calendar titles for calls: Google, Outlook, iCloud, Yandex | [docs/calendar.md](docs/calendar.md) |
| What is stored where, retention, consent modes | [docs/privacy.md](docs/privacy.md) |
| Every `pleed doctor` check, its cause and its fix | [docs/troubleshooting.md](docs/troubleshooting.md) |

The commands you will use most:

| Command | What it does |
|---|---|
| `pleed setup` | sets everything up without questions; run it again any time to repair. `--custom` asks every question |
| `pleed doctor` | checks the installation; every problem comes with the command that fixes it |
| `pleed settings` | opens the settings page |
| `pleed sessions` | recorded calls and their state |
| `pleed retry <id>` / `pleed process <id>` | process a failed call again / transcribe a call again from its audio |
| `pleed rebuild <id> --out <folder>` | transcribe a call again into another folder, leaving its own files alone (`--all` for every call that has audio) |
| `pleed engines list` | which engines can run here and which one is in use |
| `pleed refine status` / `pleed refine test` | whether Improve with AI is on and can run / a sample through the chosen provider |
| `pleed glossary import <file>` | adds glossary terms from a `term: variant, variant` list |
| `pleed pair` | a code to pair another browser |
| `pleed extension open` | opens the Chrome Web Store or the addons.mozilla.org page for the selected browser |

## Privacy and consent

- Audio goes from the call page to the extension and over `127.0.0.1` to the program on the same computer. The program listens only on the loopback address and every request needs a token made by pairing.
- Nothing leaves your machine unless you configure a cloud engine (the audio of each utterance goes to that provider), Improve with AI with a cloud provider (the text of the call, never the audio, goes to Anthropic, OpenAI or the service you picked), a webhook, or a calendar (its feed is downloaded from your calendar provider). No telemetry, no accounts.
- API keys and calendar links live in the system keychain, never in the settings file or logs.
- Recording others may require their consent where you or they are. pleed does not announce itself in the call; whether and how to tell the other participants is up to you. The default start mode `ask` asks before every call, and nothing leaves the page until you press "Record" on the banner.

Details: [docs/privacy.md](docs/privacy.md).

## FAQ

**Does it work with headphones, or when people talk over each other?**
Yes. On Meet, Discord and Zoom in its per-person modes, each remote participant comes from the platform's own tracks and speaking signal, so overlapping speech is still split by person. On Telemost, and on Zoom when it sends one mix, overlapping speech cannot be split without guessing by voice, so it is one segment named after everyone who spoke (`Anna + Boris`). Your own microphone is a separate track; when you use speakers instead of headphones, the far end leaking into your microphone is filtered out.

**Can it tell who is speaking from their voice?**
No, on purpose. A voice guess is wrong often enough to make a transcript untrustworthy. When the platform does not say who someone is, the transcript says `Speaker N`.

**Does the browser have to stay open until the transcript is ready?**
No. The extension hands the audio to the background program during the call; processing happens there after the call ends. If the program is not running, the extension keeps the recording (up to 500 MB) and sends it when the program is back.

**How long does transcription take?**
It depends on the machine and the engine: an Apple silicon Mac with `mlx-whisper` is the fast case, an older CPU with a large model the slow one (pick a smaller model then, or a cloud engine). Processing starts after 2 quiet minutes; `pleed sessions` shows where each call is.

**Can I use my existing folder structure or notes app?**
Yes: set the output folder, the file name pattern and, for Markdown, your own Jinja template. A webhook or a command can pass each transcript on. See [docs/settings.md](docs/settings.md).

**Which engine should I pick?**
On Apple silicon, the default `mlx-whisper` (fast, local). On other machines, `faster-whisper`. For Russian calls, `gigaam` is an option. Cloud engines help on slow machines. See [docs/engines.md](docs/engines.md).

**What if I record a call by mistake?**
Press **Stop recording** in the popup. Add the meeting title or code to "Never record" (`recording.exclude`) to keep it out for good.

**Is it in the Chrome Web Store or on addons.mozilla.org?**
Install pleed from the [Chrome Web Store](https://chromewebstore.google.com/detail/pleed/jnpkgbafoigdbcekfmcpllmlhaiapoff) for Chrome. Install it from [addons.mozilla.org](https://addons.mozilla.org/firefox/addon/001046fe250c47e2b3ad/) for Firefox, Zen, LibreWolf and Floorp ([instructions](docs/install-macos.md#3-load-the-extension-in-your-browser)).

## Documentation

| Document | For |
|---|---|
| [Install on macOS](docs/install-macos.md) · [Windows](docs/install-windows.md) | users |
| [Settings](docs/settings.md) · [Engines](docs/engines.md) · [Improve with AI](docs/ai-refine.md) · [Calendar](docs/calendar.md) · [Privacy](docs/privacy.md) · [Troubleshooting](docs/troubleshooting.md) | users |
| [Architecture](docs/architecture.md) · [Protocol](docs/protocol.md) · [Testing](docs/testing.md) · [Releasing](docs/release.md) | developers |
| [Contributing](CONTRIBUTING.md): adding a call platform, an engine or an output format | contributors |

The user guides are also in Russian: [README.ru.md](README.ru.md) and the `*.ru.md` files next to each guide ([index](docs/README.md)).

## License

MIT, see [LICENSE](LICENSE). The bundled Silero VAD model is MIT as well (see [daemon/README.md](daemon/README.md)).
