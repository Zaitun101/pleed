# Architecture

pleed has two programs that talk over a small versioned HTTP protocol on the loopback interface: a browser **extension** that records each call participant inside the call page, and a local **daemon** that stores the recordings, transcribes them and writes the transcripts.

## The parts

```
 call page (MAIN world)            extension (isolated world / background)             daemon (127.0.0.1:47811)
┌───────────────────────┐        ┌──────────────────────────────────────┐        ┌───────────────────────────────────┐
│ page adapter          │        │ relay                  background     │        │ server (auth, CORS, routes)       │
│  (Meet): lanes, CSRCs │ events │  start mode, exclude,   controller    │ HTTP   │   │                               │
│  directory, titles    ├───────►│  consent banner,        outbox        ├───────►│ store (sessions on disk)          │
│ core: session id,     │ chunks │  10-min buffer          (IndexedDB,   │  JSON  │   │                               │
│  RTCPeerConnection    │ (post  │   │                      backoff)     │  +     │ queue ──► pipeline process        │
│  hook, per-track      │ Message│   ▼                                   │ WebM   │            decode → timeline →    │
│  recorders            │ bridge)│  popup (state, pairing,               │ chunks │            VAD → bleed filter →   │
└───────────────────────┘        │         record/stop, settings)        │        │            utterances → engine →  │
                                 └──────────────────────────────────────┘        │            clean-up → outputs     │
                                                                                 └───────────────────────────────────┘
```

In order, from the call to the transcript:

1. **Page adapter** (`extension/src/page/adapters/<platform>/`). The only platform-specific code. It watches the call's WebRTC objects and page data and tells the core: which audio tracks exist (`recordTrack`), who is audible on a shared track right now (`activity` events with platform source ids), who the participants are (`directory`), the title, and when the call is over. A lane that mixes several people is marked `mixed` when it is recorded, with how late its activity signal is. An adapter may also tell the popup something about the page (`notice`: a Discord disconnect, a Zoom meeting that blocks recording tools). Nothing here may throw into the host page.
2. **Core and recorder** (`page/core.ts`, `page/recorder.ts`). Run in the page's own JavaScript world, because that is where the `RTCPeerConnection` objects are. The core hooks `RTCPeerConnection` (the hooked class behaves like the native one), owns the session id (`<platform>-<YYYYMMDDTHHMMSS>-<4 base32 chars>`), and starts one recorder per track: a `MediaRecorder` over WebM/Opus at 32 kbit/s, 2000 ms chunks. A recorder only starts after the relay has said `allow`, and each stream announces itself with `stream_added` (with the time audio really started to flow) before its chunks are sent.
3. **Relay** (`content/relay.ts`, `content/consent.ts`). Runs in the extension's isolated world and is the only page-side part that may talk to the background. Anything in the page can post a message that looks like ours, so the relay validates every message (`shared/bridge.ts`) and forwards only events and chunks. It applies the platform's start mode (`always`, `ask`, `manual`), the exclude list and the pairing state; in `ask` it shows the consent banner. Until the user agrees, events and audio wait in memory for at most 10 minutes (also capped at 64 MiB of buffered audio and event data and 10 000 events; the flush on consent goes to the background in messages of at most 1 MiB, and the outbox stores `session_start` alone and other events in records of at most 1 MiB); on "No", on timeout or on overflow they are dropped and nothing is sent. It stamps `ext_version` itself and writes the `consent` event itself: the page cannot. Where the call runs in an iframe (Telemost's `/private-join/<room>`, Zoom's `/wc/<id>/join` inside the PWA shell), both content scripts are registered with `all_frames` and each frame has its own page core and relay; the background remembers which frame a session belongs to, so a session in one frame is never ended by another frame's page.
4. **Background and outbox** (`background/`). The controller tracks the daemon's state (ok, unpaired, unreachable, protocol mismatch, forbidden origin), drives the toolbar badge (`REC` only once the daemon has taken audio of the call, `…` before that, `!` for trouble or a call that cannot be heard) and drains the outbox. The outbox is an IndexedDB queue (events and chunks), so recordings survive a daemon that is down, a service-worker restart and a browser crash. Uploads are ordered per session: the `session_start` batch first, then by time. A network, auth or protocol error stops the drain and retries with a backoff of 1 s up to 30 s (and once a minute from an alarm).
5. **Daemon server** (`daemon/src/pleed/server/`). A Starlette app bound to `127.0.0.1`. Checks the `Host` header, the `Origin` and the bearer token (see Security), accepts events and chunks, and serves settings, engines, status and the static settings page.
6. **Store** (`store.py`). A crash-safe on-disk store: one directory per session, events appended verbatim, chunks concatenated in sequence order. Handles duplicate chunks, chunks that arrive ahead of a gap, rejoins and the decision that a session is finished.
7. **Queue** (`queue.py`). A restart-safe job queue over the store. Sessions move `recording → ended → queued → processing → done | failed`, each move a compare-and-set. Each job runs the pipeline in a **subprocess** (`python -m pleed.pipeline.run <session dir>`) so a crash or a hung model never takes the daemon down and a job can be killed on shutdown.
8. **Pipeline** (`pipeline/`). Turns one stored session into a transcript:
   - `decode`: each stream is decoded once into a 16 kHz mono PCM cache (`streams/<stream>.pcm16`); audio time is mapped to wall-clock time with a drift factor fitted to the chunk timestamps against the audio time at each chunk's end, read from the WebM packets (a chunk holds whole Opus frames: 2040 ms with Chrome's 60 ms frames, not the 2000 ms timeslice); a step of the wall clock (the laptop slept, NTP set the clock) splits the mapping into segments with their own offsets, and a time inside a sleep has no audio. One undecodable packet becomes at most 3 s of silence.
   - `timeline`: from the events, who is audible on which stream and when. A `mic` stream is entirely the self participant and a `participant` stream entirely the participant it names (attribution `stream`); a `lane` mixes several people, so the platform's activity signal cuts it up and the directory names the sources (attribution `signal`); a source the directory never mapped becomes `src:<id>` (attribution `unresolved`). A stretch of a lane the signal says nothing about is listed too: `pipeline/unnamed.py` looks for speech there (loud enough, voice activity, at least 1 s in one utterance) and keeps it as `unattributed`, so nothing is dropped, given to a neighbour or invented from noise. A lane whose `stream_added` carries `mixed` is one server mix of several people (Telemost, Zoom's WASM mode): `pipeline/mixlane.py` cuts it from the speaking signal after moving every run back by the signal's lag (Telemost: onset about 350 ms late, off-hangover about 1.5 s; the adapter declares 350 and 1200 ms), so every moment of the lane goes to someone. One named person is attribution `mixed`; several named at once (`multi` signal), or quick alternation between people on a one-name signal (`single`, Zoom: runs under 2 s back to back), is one `overlap` speaker listing them in `members` and shown as `A + B`; nobody named is the pseudo-speaker `unattributed` (`Unattributed` / `Не определён`). Nothing on a mixed lane is split or resolved by voice, the self participant is never a speaker there (self has the `mic` stream), and the unnamed and overlap stretches lower `coverage`. The mixed audio stays in the session folder under the normal retention and `events.jsonl` keeps the raw activity timeline, so a later stage could look at the disputed stretches again.
   - `vad`: Silero VAD (ONNX, CPU) finds speech regions per speaker interval.
   - `echo`: drops microphone regions that are only the far end coming out of the speakers.
   - `assemble`: merges a speaker's regions into utterances (gap under 1.2 s joins, up to 28 s each, under 0.35 s dropped) and labels speakers (`Speaker N` / `Участник N` for the unresolved).
   - engines: each utterance goes to the first usable engine of the configured chain (see below).
   - `cleanup`: removes Whisper's stock hallucinations on silence and repeated-loop decoding.
   - `coverage`: the share of speech time whose speaker has a resolved name, stored in the transcript. It is measured against all the speech heard: `unattributed` speech and the scraps under 1 s that are not transcribed (`stats.unattributed_dropped_s`) lower it. `stats.recording_gaps` and `stats.cut_off_ms` say where the recording is missing, and the Markdown output says all of it in a sentence under the title.
   - `meeting_info`: matches the call to a calendar event from the local calendar copy (never the network; see [calendar.md](calendar.md)): the event's title becomes the transcript title, and its invitees and agenda go into `transcript.calendar`. A calendar never names a speaker.
9. **Engines** (`engines/`). Speech to text for one utterance, behind a small protocol and a registry (see [adding-an-engine.md](adding-an-engine.md)).
10. **Outputs and hooks** (`outputs/`, `hooks.py`). Markdown (Jinja template), JSON, SRT, VTT (one cue per segment, shared in `cues.py`) and plain-text writers. Files are named from a template, written atomically, and a manifest in the session directory remembers what was written, so reprocessing overwrites the same files instead of creating copies and never touches a file you edited. After the outputs, the hooks run: the run-command (an argument list, never a shell) and the webhook (three attempts); a failing hook is recorded on the session but never fails it.
11. **Calendars** (`calendar/`). A refresher thread in the daemon syncs every enabled calendar every 10 minutes: `feeds` downloads the secret iCal address (read from the keychain) within 20 s and 10 MB, HTTPS only, and expands recurring events into the instances from 2 days back to 14 days ahead; `cache` keeps the last good copy per calendar in `data/calendar/<id>.json`; `match` picks the event of a call (link first, else a single overlapping event).
12. **Setup and distribution.** `pleed setup` (`wizard*.py`) runs ten steps either as the express path (the default: no questions, answers from the current settings or the recommendation, never changing a stored value; the person only types the pairing code into the extension; the settings page opens at the end) or as the full wizard (`--custom`), over two injected seams, the machine (`wizard_system.py`: service, downloads, keychain, browsers) and the screen (`wizard_ui.py`), so tests drive it offline. The package carries the built extension (`extension_dist/`, made by `extension/scripts/bundle.mjs` and committed, so a git install needs no Node.js; `extension/tests/bundle.test.ts` fails when the committed copy differs from a fresh build); `extension_install.py` copies the right build into `data/extension/<family>/` and prints the steps to load it in the browser `browsers.py` found.

## Data on disk

Config directory (`PLEED_HOME/config`, else the OS config directory):

```
config.toml      settings
pairing.json     sha256 of pending pairing codes (10-minute expiry, single use)
tokens.json      sha256 of issued tokens (extension tokens do not expire; settings-page tokens last 1 hour)
```

Data directory (`PLEED_HOME/data`, else the OS data directory):

```
daemon.log                                      service log (macOS, Windows)
calendar/<id>.json                              last good copy of each calendar (events -2 .. +14 days)
extension/chromium/  extension/firefox/          the bundled extension, copied for the browser to load
sessions/aliases.json                           new session id -> canonical id (rejoins)
sessions/<sid>/session.json                     metadata, replaced atomically
sessions/<sid>/events.jsonl                     every protocol event, verbatim
sessions/<sid>/batches.log                      recent batch ids (retry de-duplication)
sessions/<sid>/streams/<stream>.webm            chunks concatenated in sequence order
sessions/<sid>/streams/<stream>.chunks.jsonl    {seq, t, offset, len} per stored chunk
sessions/<sid>/streams/.pending/<stream>/<seq>  chunks that arrived ahead of a gap
sessions/<sid>/streams/<stream>.pcm16           decode cache (written by the pipeline; `.pcm16.meta` holds the source size + mtime it was decoded from)
sessions/<sid>/transcript.json                  the internal transcript
sessions/<sid>/outputs.json                     which user-visible files were written
```

Output files go where `[[outputs]]` say (default `~/pleed/transcripts`). Audio (`streams/`) is deleted by the hourly retention sweep once a `done` session is older than `recording.retention_days`; events, `session.json` and transcripts stay. The audio of a session that is not `done` is never removed, because a retry needs it. API keys are not on disk at all: they are in the OS keychain.

## Protocol

[protocol.md](protocol.md) is the wire contract (version 1): the events, the chunk upload, the HTTP routes and CORS. The reference implementation is `daemon/src/pleed/protocol.py` and `extension/src/shared/protocol.ts`; both are tested against the same fixtures in `tests/fixtures/protocol/`. A `session_start` with another protocol version is refused with HTTP 426 and the popup tells the user which side to update.

## Security model

- **Loopback only.** The daemon binds `127.0.0.1` and refuses any `Host` header that is not a loopback name (against DNS rebinding).
- **Pairing.** `pleed pair` creates a 6-digit code, valid 10 minutes, usable once. The extension trades it at `POST /v1/pair` for a 32-byte random bearer token. Only SHA-256 hashes of codes and tokens are stored, in files readable only by your user (mode 0600 on macOS, your profile's permissions on Windows). Failed attempts are rate-limited (10 per window, then locked). Every route except `/v1/health`, `/v1/pair` and the static `/ui/` needs `Authorization: Bearer <token>`.
- **CORS pins.** A request that carries an `Origin` is accepted only from `chrome-extension://<id>` for the two known ids (the unpacked build's, fixed by a public key in the manifest, and the Chrome Web Store's; `docs/release.md`), any `moz-extension://*`, or the daemon's own origin (the settings page). Anything else is answered 403. Requests without an `Origin` (the CLI, curl) are judged by the token alone.
- **Settings page.** `pleed settings` mints a short-lived token and opens `/ui/#token=...`; the token is in the URL fragment, never sent to the server in a URL. The page moves it to the origin's `localStorage` (so other tabs, a bookmark and a reopened window share it until the daemon expires it) and forgets it when the daemon refuses it. The page is served with a strict Content-Security-Policy (no inline script, no framing). `hooks` (run command, webhook) cannot be changed over the API, only in the TOML file.
- **Keys.** API keys and calendar addresses (`calendar:<id>`) are stored with `keyring` under the service name `pleed` and are read only by the code that needs them. They never appear in the config, logs or API responses (the engines list only says whether a key is set; a calendar shows only its host).
- **The page cannot command the extension.** Page messages are validated and limited to events and chunks; a `consent` event never comes from the page; popup commands are accepted only from the extension itself.
- **Third-party text is data.** Names, titles and pasted content from a call are escaped wherever they are shown (settings page, Markdown) and file names are sanitized.

## Failure handling

| Situation | What happens |
|---|---|
| Daemon is down or restarting | The outbox keeps everything in IndexedDB and retries with backoff; nothing is lost. |
| Outbox reaches its cap (500 MB) | The chunk that does not fit is refused, and so is every later chunk of the same stream (a stream with a gap cannot be decoded). The session is flagged; a `raw` event of kind `lost_audio` goes out at the next upload and the badge warns. Events are never refused: they are small and attribution depends on them. |
| Data arrives after a session was queued or processed (a backlog replayed late) | A `queued` session goes back to `ended` and waits for its quiet time again. A `processing` or `done` session is marked `stale` and runs once more after its job; if retention already removed its audio, it stays `done`, the late chunk is not stored, and its outputs are rewritten with `incomplete: true`. |
| A server 5xx on one session | The outbox moves on to the next session; an item that has failed for 10 minutes while others get through is given up on (a given-up chunk ends its stream: later chunks of that stream are dropped and a `lost_audio` marker is sent). A 4xx the daemon will never accept drops that item so it cannot block the queue. |
| Re-sent chunk or batch | A chunk with a stored `seq` answers `200 {"duplicate": true}` and is not appended; batch ids make event retries idempotent. |
| Chunk arrives ahead of a gap | Kept in `streams/.pending/` until the gap is filled. |
| User answers "No", or the 10-minute buffer runs out | The relay closes the session: nothing is sent, and a refusal is sticky for that page session (the adapter does not ask again). |
| Page reloads, or the user leaves and rejoins | The extension makes a new session id on every page load. The store treats a `session_start` for the same platform and meeting code as a rejoin when the previous session ended less than 2 minutes ago (or is still `recording` but silent for 10 s) on the daemon's clock, and the new start follows the previous session's last timestamp by at most 2 minutes on the browser's clock, 15 minutes when that session never ended (so a backlog replayed after a daemon outage never merges two calls), and merges it into the original session; streams of later joins are stored as `<stream>~<k>`. |
| Browser killed mid-call | No `session_end` arrives. After 15 minutes without a write the daemon closes the session as `incomplete`, and it is processed with what it has. A session that ended normally is processed after 2 quiet minutes. |
| Tab closed or navigated away without the page's last message | The background remembers which sessions each tab has open (in session storage, so a service-worker restart keeps it) and sends `session_end` with reason `page_closed` itself for any that never ended. A tab that starts loading is not forgotten at once: Meet's same-document navigations (admitting guests, for one) fire the same event. When the load completes, the background asks the page's relay which session it is on; a page that still has the session keeps it (and its badge), a replaced page ends the old sessions, and a tab closed for good ends them all. A new session in the same tab ends that tab's older open ones. |
| Service worker cold-starts with a big backlog | The outbox starts from a small header record per item, never reading the queued audio. A config request the background does not answer in 5 s is not a refusal: the page records into the relay's buffer (nothing leaves it) and the relay asks again (1 s doubling to 15 s) until the answer decides, within the usual 10-minute limit. |
| An extension update is ready mid-call | The background listens to `runtime.onUpdateAvailable`, which makes the browser wait, and restarts the extension only when no tab has a call being recorded or waiting for an answer. |
| Extension reloaded under an open page | Firefox puts the new content scripts into the open page: the page core tells the new relay which session it is recording, the relay does not know it and asks for a restart, and the core records the same tracks on under a new session that `continues` the old one. The daemon joins the two; a second or two is lost. The start mode and the exclude list decide again. Chrome does not inject into open pages: the orphaned content script stops that page's recording; reload the page. |
| Audio stops arriving while a call goes on, for whatever reason | The daemon (`watchdog.py`) shows a system notification after 45 s: the recording stopped, reload the page. One reminder after 3 minutes, and one message when audio arrives again. An open stream sends a chunk every 2 s even when nobody talks, so a silent call does not trigger it; nor does an ended session, one with no open stream, a closed browser, or time the computer slept. macOS and Linux (`notify-send`); on Windows it is only logged. |
| Service worker restarting mid-call | The relay retries what the background did not take (250 ms doubling to 5 s), in order; it holds up to 96 MiB meanwhile, past that a stream's audio is dropped from that chunk on and a `lost_audio` marker is sent. |
| Daemon crash or restart during processing | Sessions left `processing` go back to `queued` when the queue starts. A job still running at shutdown gets 3 s, then its pipeline process is killed and the session is retried at the next start. |
| An engine fails | The utterance goes to the next engine of the chain; an engine that raises `PermanentEngineError` (revoked key, exhausted quota, missing model) or fails 3 utterances in a row is dropped for the rest of the run. If nothing was transcribed the job fails with the reason per engine (`failed`; `pleed retry <id>`). If some utterances failed the transcript is written and marked `incomplete`. |
| An output cannot be written | The others are still written. The job fails with the reason (`failed`), `transcript.json` is kept and marked with `outputs.failed`, and `pleed retry <id>` redoes only the outputs, not decoding or transcription. |
| Stream cannot be decoded | The stream is skipped, the transcript is marked `incomplete` and the problem is listed in its `stats`. |

## Where things live

```
extension/
  manifest.base.json  build.mjs  key.pub.txt        manifest base, build for chrome|firefox, pinned key
  src/page/core.ts  recorder.ts  main.ts            core, recorders, entry (MAIN world)
  src/page/tap.ts  opus.ts                          Chrome: encoded-frame tap and Opus decoding of Meet's audio
  src/page/adapters/types.ts                        Adapter and AdapterContext
  src/page/adapters/meet/                           the Google Meet adapter
  src/page/adapters/telemost/                       Telemost: goloom signalling parser, server mix + slot voice activity
  src/page/adapters/discord/                        Discord: voice-gateway parser, participant tracks, names from the DOM
  src/page/adapters/zoom/                           Zoom: audio-mode detection (WebRTC 1.0 / 2.0 / WASM), conference-socket parser, playback tap, energy gate, DOM signals
  src/page/adapters/common/mic.ts                   the microphone follower shared by the adapters (`mic`, `mic2`, ...)
  src/page/ws.ts                                    read-only WebSocket hook (rosters and speaking signals of Telemost, Discord, Zoom)
  src/content/relay.ts  consent.ts                  relay (isolated world), consent banner
  src/content/join-off.ts                           turns the camera / microphone off when a Meet or Telemost call is joined (independent of recording)
  src/background/                                   controller, outbox, api client, badge, settings store
  src/popup/                                        toolbar popup (state, pairing, record/stop, recent calls), i18n
  src/onboarding/                                   welcome page opened on install (install, pair, test call)
  src/ui/                                           UI pieces and styles shared by popup and onboarding
  scripts/bundle.mjs                                builds both targets into daemon/src/pleed/extension_dist/
  src/shared/                                       protocol types, page<->relay bridge, messages
daemon/src/pleed/
  cli.py  cli_calendar.py  cli_extension.py         CLI (typer)
  config.py  paths.py  secrets.py  client.py
  doctor.py  doctor_text.py  deps.py                checks and their texts (en/ru), installed-package check
  wizard.py  wizard_*.py                            pleed setup
  browsers.py  extension_install.py  install_method.py  browser detection, extension copy, install commands
  calendar/feeds  cache  match                      calendar sync and matching
  hooks.py  exclude.py  reveal.py                   hooks, exclude rules, show a file in the file manager
  protocol.py  model.py                             event models, transcript model
  store.py  queue.py  retention.py
  watchdog.py  notify.py                            alert when a recording's audio stops arriving
  server/app.py  auth.py
  pipeline/decode  timeline  mixlane  vad  echo  assemble  cleanup  meeting_info  run
  pipeline/unnamed  rebuild                         lane speech without a name; `pleed rebuild`
  engines/base  __init__ (registry)  catalog  mlx_whisper  faster_whisper  gigaam
  engines/_cloud  openai_api  groq  deepgram  elevenlabs  fake
  outputs/__init__ (write_all)  base  naming  markdown  json_out  srt  vtt  txt  cues  templates/
  service/base.py  macos.py  windows.py             ServiceManager interface, launchd, Task Scheduler
  web/                                              settings page (vanilla JS modules, tokens.css, en/ru)
  extension_dist/                                   built extension (committed; rebuild with bundle.mjs)
tests/fixtures/protocol/                            messages shared by daemon and extension tests
tests/e2e/                                          live acceptance harness and grader (guests.py for Meet; telemost.py and zoom.py join the scripted guests to Telemost and Zoom)
docs/                                               this folder
```
