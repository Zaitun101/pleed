# Testing

Two layers: automated tests that run on every push (no browser, no microphone, no network), and a live acceptance run on a real Mac with a real call, done by hand with the help of scripted guests: Google Meet first, then Telemost, Discord and Zoom ([their checklists](#live-acceptance-telemost-discord-and-zoom) are below the Meet results).

## Automated tests (CI)

| Suite | Where | Run | What it covers |
|---|---|---|---|
| Daemon | `daemon/tests/` | `cd daemon && uv run pytest` | protocol, store and queue, decode/timeline/VAD/echo/assemble pipeline, engines (fake engine; real models are marked `local` and skipped when absent), outputs, server and auth, CLI, the macOS and Windows service managers and Windows helpers, doctor. Also `uv run ruff check`. |
| Extension | `extension/tests/` | `cd extension && npm test`, `npm run typecheck`, `npm run build` | page core and recorder, relay, background outbox and API client, popup, consent banner, the committed bundle, and the Meet, Telemost, Discord and Zoom adapters on synthetic fixtures. |
| Shared fixtures | `tests/fixtures/protocol/` | used by both of the above | one set of protocol messages that the daemon accepts and the extension produces. |
| Acceptance grader | `tests/e2e/test_*.py` | `cd tests/e2e && uv sync && uv run pytest` | the script file, the cue list, the grader on synthetic transcripts (right speaker, wrong speaker, missing phrase, STT-noisy phrase, owner line to someone else, coverage), the CPU sampler's parser, and the guests' mute check on a fake page. No network, no macOS needed. |

CI has six jobs. Four run on every push and pull request and must pass before a pull request can merge ([CONTRIBUTING.md](../CONTRIBUTING.md#pull-requests)): `daemon` (the daemon tests and lint on a Linux runner), `extension` (type-check, tests, build), `package` (builds the wheel and checks that it carries the extension, the model, the licence and the settings page) and `e2e-harness` (the acceptance grader's tests). `daemon-windows` (`windows-latest`) runs on every push and pull request too, but is not required. `daemon-macos` runs only when started by hand (Actions, ci, Run workflow).

`tests/fixtures/private/` (gitignored) is the only place for real captured payloads. `tests/e2e/audio/` (gitignored) holds the generated guest wavs.

## Documentation links

`python3 scripts/check_links.py` checks every relative link and `#anchor` in `README*.md`, `CONTRIBUTING.md` and `docs/` and exits 1 on a broken one. `--external` also tries every `http(s)` link with a short timeout and only reports failures, so a flaky network never fails the run. Standard library only, no install needed.

## Committed extension bundle

`extension/tests/bundle.test.ts` (part of `npm test`) builds the extension into a temporary folder and compares it byte for byte with the committed `daemon/src/pleed/extension_dist/`. esbuild's output is deterministic, so any difference means an extension change was committed without `node scripts/bundle.mjs`. `daemon/tests/test_extension_cmd.py` checks that the bundle is present and not git-ignored.

## Local Telemost receiver handover check

With Chrome installed, run `cd tests/e2e && uv run python telemost_mix.py`. Use `--bundle <page.js>` to exercise another built revision. The check creates a fresh browser context, intercepts every page request and supplies a synthetic Telemost call page in memory. Two actual local WebRTC receivers carry generated tones. It verifies the recorded WebM after a change of audible receiver, a quiet pause, direction changes, track disabling, overlapping tones, duplicate and independent audible receivers, sound on the extra receiver alone and under speech (as shared-screen audio), a silent mix under reported speech, and Stop. It also checks the transfer of the platform speaking set and release of the audio contexts. No real meeting or daemon is used. This reproduces a receiver-selection failure on demand; it is not evidence that every real Telemost call uses both receivers in the same way.

## Live acceptance on macOS

What is checked: on a real Meet call, every guest phrase lands under the right speaker, none of the owner's lines goes to someone else, attribution coverage is at least 0.95, the pipeline survives a daemon restart, a browser kill, a closed tab, a cold start with a big backlog and a laptop sleep, and the extension costs less than 5 % of one core.

The harness (`tests/e2e/`):

| File | Role |
|---|---|
| `script_ru.txt` | the 5-minute script: 34 Russian phrases for Анна, Борис and «Ведущий» (the owner). Every phrase names its speaker («Говорит Анна, фраза три …»), so grading needs no timing alignment. |
| `make_audio.py` | renders Анна's and Бориса's phrases to 48 kHz mono 16-bit wavs with macOS `say` or Windows SAPI (silence everywhere else), into `audio/`. Refuses overlapping slots. `--cues-only` rewrites `owner_cues.md`. |
| `owner_cues.md` | the owner's printed cue list: his lines and the time to read each. |
| `guests.py` | two Chromium guests (Playwright, fake camera, the wav as microphone) that knock on the Meet, Telemost or Zoom link (the platform comes from the link; `telemost.py` and `zoom.py` hold their join flows, `fakemic.py` the microphone those two use). Discord has no scripted guests: its guests are run by hand. |
| `grade.py` | scores a transcript `.json` against the script. Exit 0 pass, 1 fail, 2 unreadable input, `--json` for machines. |
| `cpu.py` | samples one process's CPU for N seconds: mean, p95, max. |

How `grade.py` matches (details in its docstring): text is case-folded, `ё` becomes `е`, punctuation is dropped, number words become digits («фраза три» equals «фраза 3»). Two words match when equal, or both are 4+ letters with difflib ratio >= 0.8. Words are aligned in order (longest common subsequence) against every run of 1 to 4 consecutive transcript segments; a run counts at token F1 >= 0.6, and a segment at the end of a run must hold at least 3 matched words (so a neighbouring phrase sharing «говорит» and «фраза» never joins).

Every counting run is judged, not only the best one. A guest phrase is under the right speaker when >= 80 % of the matched words of each run sit in segments of the expected speaker (the guest, matched by exact name); an owner phrase needs 100 % under the speaker with `is_self`. A copy of a phrase under another speaker (echo, bleed), before or after the real one, therefore makes the phrase wrong and is shown as `a copy under <name>`. A guest phrase with 80 to 99 % under its speaker is right but printed as a `warning ... partly under`.

Two different numbers are reported, and both must pass:

- Attribution quality: right speaker = guest phrases under the right speaker / guest phrases **found**. A phrase the engine never produced is a transcription miss, not a misattribution, so it is not in this ratio. Target >= 99 %.
- Recall: phrases found / phrases in the script, for the guests and (separately) for the owner. Gate >= 90 % each (`--min-found`), so a transcript that lost most of the speech cannot pass on the strength of the few phrases it kept.

Overall pass: right speaker >= 99 %, owner misattributed 0, `coverage` >= 0.95, guest recall >= 90 %, owner recall >= 90 %. Owner phrases the engine did not hear are listed as `not heard`; they are not misattributions, but too many fail the owner recall gate.

### Preparation (once)

```sh
cd tests/e2e
uv sync
uv run playwright install chromium
uv run make_audio.py
```

`playwright install chromium` downloads Playwright's own Chromium for the guests; it does not touch your browsers. `make_audio.py` needs a Russian voice (Milena ships with macOS; add Yuri under System Settings > Accessibility > Spoken Content > System voice > Manage Voices for a male guest). With only one Russian voice both guests share it at different speeds; attribution never depends on the voice. On Windows the SAPI voice Irina (Windows Settings > Time & language > Speech > Manage voices, Russian) is enough; Playwright's Chromium must not live under a packaged app's redirected AppData, so set `PLAYWRIGHT_BROWSERS_PATH` to a plain folder if the guests fail with `spawn UNKNOWN`.

Print `tests/e2e/owner_cues.md` or keep it on a second screen: the owner reads his ten lines from it.

Build the extension: `cd extension && npm ci && npm run build` (outputs `extension/dist/chrome` and `extension/dist/firefox`).

### Step 1: install and set up

```sh
cd daemon
uv tool install -e '.[mlx,openai]'
pleed setup
pleed doctor
```

`setup` installs the launchd service, prepares the engine (auto picks mlx-whisper; the first run downloads the model) and prints a pairing code. Expected: `doctor` reports every check ok. Note any that are not.

### Step 2: load and pair both browsers

- Chrome: `chrome://extensions`, Developer mode, Load unpacked, choose `extension/dist/chrome`.
- Zen: `about:debugging#/runtime/this-firefox`, Load Temporary Add-on, choose `extension/dist/firefox/manifest.json` (a temporary add-on is gone after a restart of Zen).
- Pair each: `pleed pair` prints a fresh code (valid 10 minutes, single use); enter it in the extension popup. `pleed status` should then show `paired browsers: 2`.
- Start modes: `pleed settings` opens the settings page. Use `always` for the Chrome run (Step 3) and `ask` for the Zen run (Step 5).

### Step 3: Chrome call with the scripted guests

1. In Chrome, start a new Meet (the owner is the host). Copy the link.
2. In a terminal: `cd tests/e2e && uv run guests.py <meet-url>`
3. Two Chromium windows open and knock. In Meet admit both (people icon, Admit). Guests are named Анна and Борис.
4. When the terminal prints `GO`, start the clock and read the owner's lines from `owner_cues.md` at their times. Do not talk over a guest.
5. The script ends at about 5:10. Leave the Meet; `guests.py` stops itself 320 s after `GO` (Ctrl-C leaves the guests cleanly sooner).
6. Wait until the session is processed: `pleed sessions` shows `done` for the newest one (poll every 30 s).

What to look at: the guests' log lines (`in the call`, `microphone is off in the call` or `microphone came on at admission: muting it`, `microphone on: the wav starts now`; `GO` is printed only after every guest's microphone state is known, and `WARNING: microphone still on` means a wav may already be playing, so note it; a `WARNING: could not find the button` means the Meet labels changed, so fix the regexes at the top of `guests.py` and note it), and that nobody was left in the lobby.

### Step 4: grade

```sh
cd tests/e2e
uv run grade.py "$(ls -t ~/pleed/transcripts/*.json | head -1)"
```

(The default output folder is `~/pleed/transcripts`; the settings page shows the real one.) Expected: PASS, with right speaker >= 99 %, owner misattributed 0, coverage >= 0.95. Copy the numbers into the results table. If it fails, keep the transcript and the session folder (`pleed sessions --json` shows the id) for debugging; do not retune the thresholds to pass.

Meaning of the lines: `WRONG` is a phrase found under a speaker other than the script's; `MISSING` is a guest phrase the transcript does not contain (an engine or recording gap); `not heard` is an owner phrase the engine lost (not counted against attribution, but a lot of them points at the mic stream).

### Step 5: Zen call with start mode `ask`

Set Meet's start mode to `ask` (settings page), then repeat Step 3 in Zen (the owner hosts in Zen). The consent prompt appears when the call starts. Admit the guests quickly (the `ask` buffer holds 10 minutes from the start of the call), then answer `yes` 2 minutes after `GO` (after the owner's phrase four at 1:53, before phrase five at 2:29). Then grade (Step 4).

Extra check: the transcript must include minute 0 to 2 (the page buffers audio until consent). The grade shows it if the phrases spoken before 2:00 (owner one to four, Анна one to five, Борис one to four) are not MISSING or `not heard`. Also look at the first segment: `jq '.segments[0]' <transcript.json>` should be the owner's phrase one.

### Step 6: resilience

Run each as a normal Step 3 call (Chrome, mode `always`) with the guests.

On Windows the service is the Task Scheduler task `pleed`: `pleed status` shows `service: running` or `stopped`, and `schtasks /Query /TN pleed` lists the task. Where a step below uses `launchctl` or macOS paths (PowerShell; these commands come from the code and have not been run on Windows yet):

- Stop the daemon the way the service manager does, with the Python of the pleed install: `& "$(uv tool dir)\pleed\Scripts\python.exe" -c "from pleed.service.windows import request_stop; print(request_stop())"` prints `True` when the daemon heard it. Task Scheduler starts the daemon again by itself within 5 minutes; to keep it down longer (step d), run `schtasks /Change /TN pleed /DISABLE` first.
- Start it again with `schtasks /Run /TN pleed` (after `schtasks /Change /TN pleed /ENABLE` if you disabled it).
- The session folder `S` is `%LOCALAPPDATA%\pleed\data\sessions\<sid>`. The hard browser kill in step b is `taskkill /F /IM chrome.exe`.

a. Daemon restart. At about minute 2:

```sh
launchctl bootout gui/$(id -u)/io.github.pleed
```

At about minute 4:

```sh
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/io.github.pleed.plist
```

Finish the call and grade. Expected: no gap, that is no MISSING (and no `not heard`) phrase between 2:00 and 4:00 (the extension keeps its outbox while the daemon is down). Record any gap with its time span.

b. Browser kill. At about minute 3 kill the browser hard: `killall -9 "Google Chrome"`. The guests keep running; stop them with Ctrl-C. Do not reopen the browser. After 15 minutes without any event the daemon closes the session itself:

```sh
pleed sessions --json | jq '.[0] | {state, incomplete}'
```

Expected: `state: done` and `incomplete: true` about 15 to 20 minutes after the kill, and a transcript with the first 3 minutes in it.

The checks below use the session folder: `S=~/Library/Application\ Support/pleed/sessions/<sid>` (the newest is `pleed sessions --json | jq -r '.[0].id'`).

c. Tab close. At about minute 2 close the Meet tab (Cmd-W) and keep the browser open. Expected: within a minute the session leaves `recording` (`pleed sessions --json | jq '.[0].state'`), the last line of `$S/events.jsonl` is a `session_end` with `reason: "page_closed"`, and the transcript has the first 2 minutes. Not expected: waiting 15 minutes for the idle close.

d. Cold start with a big backlog. Stop the daemon (`launchctl bootout`, as in a) and run calls with the guests until the extension's outbox holds about 300 MB (Chrome: `chrome://extensions` > pleed > service worker > DevTools > Application > Storage). Quit Chrome fully (Cmd-Q), start it again and at once join a new Step 3 call, daemon still down. Expected: the popup shows the new call recording within about 10 s of joining, the tab stays responsive, and the service worker console has no errors. Then `launchctl bootstrap` the daemon. Expected: the backlog drains (the outbox goes to 0), every old call and the new one end up `done`, and the new call's grade has no gap at its start.

e. Laptop sleep. At about minute 2 close the lid for about 1 minute, open it and finish the call. (The guests sleep with the Mac; that is fine.) Expected: one session, not two; the phrases after the wake under the right speakers; segment times after the wake later than the ones before it by about the length of the sleep, with no overlap; `stats.lost_audio` absent in `$S/transcript.json`.

f. Activity rate before consent. Start mode `ask` (as in Step 5), join with the guests talking and leave the consent prompt unanswered for 2 minutes, then accept. Count the `activity` events stamped before the consent:

```sh
jq -s '(map(select(.type=="consent"))[0].t) as $c | [.[] | select(.type=="activity" and .t < $c)] | length' "$S/events.jsonl"
```

Divide by the seconds before consent and record the rate (events/s) in Notes. Expected: the buffer did not overflow: no `raw` event with `kind: "lost_audio"` in `$S/events.jsonl` and no `lost_audio` in `$S/session.json`, and the grade has minute 0 to 2.

### Step 7: CPU cost of the extension

Goal: the Meet tab's renderer process, with and without the extension, same kind of call. Target: the difference of the means < 5 % of one core.

1. Find the renderer PID of the Meet tab.
   - Chrome: Window menu > Task Manager (or More tools > Task Manager). Right-click the header and enable `Process ID`. Take the row `Tab: Google Meet`.
   - Zen: open `about:processes`; the Meet tab appears under its content process (`Google Meet`), with the PID next to it.
2. Start a Step 3 call with the guests (the extension on). While the guests speak (from about 0:30 on):

   ```sh
   cd tests/e2e
   uv run cpu.py <pid> --seconds 120 --label with-extension
   ```

3. Repeat with the extension disabled (Chrome: toggle it off in `chrome://extensions` and reload the Meet tab; Zen: remove the temporary add-on), a fresh call, the new renderer PID, `--label without-extension`.
4. The delta is `mean(with) - mean(without)`. Put both means, the p95 and the delta in the table. The guests run as separate Chromium processes and do not count. The extension's background process is not measured here; if the delta looks high, also sample it (Chrome Task Manager: `Extension: pleed`).

### Step 8: record the results

Fill the table below (date, browser, start mode, the numbers of the run) and commit it.

## Acceptance results

Targets: right speaker >= 99 % (of the guest phrases found), guest and owner recall >= 90 %, owner misattributed 0, coverage >= 0.95, no gap after a daemon restart, a killed browser gives an `incomplete` session after 15 min, a closed tab ends its session within a minute, a cold start with a 300 MB backlog records a new call and drains, a laptop sleep keeps one session in order, no lost audio before consent (activity events/s in Notes), CPU delta < 5 % of one core.

| Date | Browser | Start mode | Guests right speaker % | Owner misattributed | Coverage | Resilience (a restart / b kill / c tab close / d cold backlog / e sleep / f pre-consent) | CPU delta | Notes |
|---|---|---|---|---|---|---|---|---|
| 2026-12-04 (Meet, run 1) | Chrome 158, host | ask | not graded | not graded | not graded | not run | not run | FAILED: every remote lane was digital silence and no `activity` events were emitted. Root cause: Meet in Chrome takes the receivers' encoded audio (`createEncodedStreams`) and decodes it in its own worker, so the receiver track is silent. Fixed afterwards: the extension now reads the encoded audio frames itself (the encoded-frame tap). Re-run: run 3. |
| 2026-12-04 (Meet, run 2) | Zen | ask | 24/24 phrases right, 24/24 found (100 %) | 0 (owner 10/10 heard) | 1.0 | not run | not run | PASS. The owner left the call but no `session_end` came (the likely cause is that Zen sends no `pagehide` and keeps the peer connection; not confirmed. Closing the tab did not send it either); the session was closed by hand, which is the manual `session_end` workaround used (`POST /v1/sessions/<id>/events` with a JSON array holding one `session_end`, reason `page_closed`, which is what the recorded log shows). Fixed afterwards (the adapter ends on the post-call screen, or after every lane is `muted` and the mic is gone for 15 s; the background closes the session when the tab closes). |
| 2026-12-04 12:14 (Meet, run 3) | Chrome 158, host, with the encoded-frame tap | always | 24/24 phrases right, 24/24 found (100 %) | 0 (owner 10/10 heard) | 1.0 | not run | not run | PASS. Known issue: when the host admitted the guests, Chrome sent a spurious early `session_end` (reason `page_closed`) during the call. The transcript was not affected. Fixed afterwards (the background no longer forgets a tab on Meet's same-document navigations); not yet re-tested live. |
| 2026-12-04 (Windows 11 laptop, 8 GB; Meet with the scripted guests) | Chrome, host | not recorded | 20/20 phrases right, 20 of 24 found (100 % of the found) | 0 (the owner's own phrases were not part of the run) | not recorded | not run | not run | The full gate was not run. Guest recall was 20/24: the 4 missing phrases were not transcribed by the `small` model, which setup picked for this laptop (CPU). The owner's phrases were not part of the run (the host's microphone was off), so owner recall and the owner's attribution were not measured. |

Known issues from these runs:

- Chrome, run 3: a spurious `session_end` with reason `page_closed` arrived during the call, when the host admitted the guests. The transcript was not affected. Fixed afterwards: the background forgets a tab only when it is closed or its page is replaced (checked against the page's relay after each load); not yet re-tested live.

## Live acceptance: Telemost, Discord and Zoom

The three adapters are built and pass their automated tests on synthetic calls built from recon facts (invented names and ids). Everything below needs a live call. The first live calls ran on 2026-12-04 (Telemost and Discord in Zen, Zoom in Chrome and Zen, Zoom only in its WASM mixed-recording mode); their results are in the table under each checklist, and a cell those runs did not measure says «not graded» or «not recorded». A browser family without a live run is «Built; not yet tested live» in the README, and a platform is «supported» only after a graded run in one Chromium-family and one Firefox-family browser ([the rule](adding-a-platform.md#testing-expectations)). Each line has an expected result. A fact you pin goes into the code in the same commit: replace the `unverified (<source>); pin at the first live run` comment of the constant by where and when you saw it, and add a synthetic fixture with invented names and ids (real payloads only in the gitignored `extension/tests/fixtures/private/`). Payloads of these platforms carry credentials (Telemost `hello`, Discord voice op 0 and 7, Zoom event 12039): look at their shape in DevTools, write down key names and types, never values.

### All platforms: a browser must run the current build

After rebuilding the extension (`cd extension && npm run build`, then `node scripts/bundle.mjs` for the committed copy), toggle it off and on in `about:addons` (Zen) or `chrome://extensions` (Chrome), and reload the call tab. A browser left open on an old build silently records nothing: this lost the first 45 s of a Meet call on 2026-12-04. Expected: the first `session_start` of the run in `events.jsonl` carries the new `ext_version`, and the popup shows the call.

Setup is Steps 1 and 2 above (service, both browsers paired). Start mode `always` for the Chrome run, `ask` for the Zen run. Grade with `uv run grade.py "$(ls -t ~/pleed/transcripts/*.json | head -1)"` as in Step 4. `S` is the session folder, as in Step 6.

### Telemost

Host in Chrome (the owner creates the Telemost call and copies its `/j/<digits>` link), then `cd tests/e2e && uv run guests.py <telemost-url>`; admit both guests in the waiting room, read the owner's lines from `owner_cues.md` after `GO` (Steps 3 and 4). Repeat with the owner in Zen and start mode `ask`.

| # | Check | How | Expected |
|---|---|---|---|
| T1 | Grade | `grade.py` on the transcript, Chrome and Zen | Same gate as Meet: right speaker >= 99 %, owner misattributed 0, coverage >= 0.95, recall >= 90 %. Do not retune the gate; if only turn edges fail, do T2 first and run again. |
| T2 | Calibrate `TELEMOST_MIX` | First or last words of a turn under the wrong speaker or `Unattributed`: for a few phrases take the time of the `activity` event that names the guest (`jq -c 'select(.type=="activity")' "$S/events.jsonl"`) minus the phrase's real start (time of `GO` plus the phrase start in `script_ru.txt`) | Onset about 350 ms late, off-hangover about 1.5 s (the code declares 350 and 1200: keep the 300 ms margin on the off side). Put the measured values into `TELEMOST_MIX` in `extension/src/page/adapters/telemost/goloom.ts`; a re-run puts the first and last words of every turn under the right speaker. |
| T3 | Overlap | A second device joins under its own name and talks over a guest once | One segment named `Анна + <device name>`, both people listed in `participants`, not split by voice. |
| T4 | The host's own voice | The owner talks while the guests are silent; listen to `$S/streams/mix.webm` and check the `activity` sources against the owner's participant id | The remote mix does not contain the owner's voice, and no `activity` event lists the owner's id (the owner is the `mic` stream only). If it does, say so: self-voice would be double-recorded. |
| T5 | Screen share audio | A second device shares a tab with audio (music) while someone talks: does `audio_AB` carry it? Look for the raw event `telemost.extra_audio` and watch `inbound-rtp` per mid in `chrome://webrtc-internals` | `audio_AB` carries packets only while audio is shared and never a voice (the recon's hypothesis). The adapter keeps recording `audio_AA` while it has sound (no `telemost.mix_switch` away from it during speech); if `audio_AB` ever carries a voice, report it: the design changes. |
| T6 | Other domain | Open the same call at `telemost.yandex.com/j/<digits>` and look at the frame tree | Add `telemost.yandex.com` to `host_permissions`, both Telemost content-script `matches` and `TELEMOST_HOSTS` only if the call runs in the same `/private-join/<digits>` frame there; otherwise leave it out and note that. |
| T7 | `session_end` from the iframe | End the call by the leave button, then in another run close the tab mid-call | Leave: last event of `events.jsonl` is `session_end` with reason `left`. Tab closed: `page_closed` from the iframe's `pagehide` (or, if Zen sends none, from the background when the tab closes) within a minute, not after the 15-minute idle close. Note Chrome and Zen separately. |
| T8 | goloom shapes | DevTools, Network, the call iframe's WebSocket frames: `hello.participantId` is a string, `hello.participantMeta.name` is the display name, `leaveRoom` goes out on leaving | The directory has an `is_self: true` entry carrying the owner's name, and a leave ends the session `left`. Other key names: fix `selfOf` / `isLeave` and their fixtures. |
| T9 | The `/private-join/<digits>` iframe | DevTools frame tree during the call | The call runs in an iframe at `/private-join/<digits>` inside the `/j/<digits>` page, and the session's `meeting_code` is those digits. Also try `telemost.360.yandex.ru` if you have an account. |
| T10 | Switching rooms | In the same tab open another Telemost call without closing the tab | The old session ends `left`; the new one starts with an empty roster (names of the first call are not in the second call's `directory`) and records the second room's audio. If no second session starts (Telemost kept the same audio track across rooms), note it: the adapter currently starts a session only on a new incoming track. |
| T11 | No title wait | Join in `ask` mode and watch the page and the popup | Telemost never sends a title, so the relay does not wait for one: the consent banner appears and the popup shows the call within a second or two of the media starting. A title-based exclude rule does not apply to Telemost; a rule with the room code does. |
| T12 | Guest harness selectors | Read the guests' log lines | `CONTINUE_IN_BROWSER`, `ONBOARDING_CONFIRM`, `ENTER`, `TOOLBAR`, `LEAVE` (Vexa) and `CAMERA_OFF` (a guess) in `tests/e2e/telemost.py` find their elements; pin the real ones and the real camera label. |

| Date | Browser | Start mode | Guests right speaker % | Owner misattributed | Coverage | T2 measured on / off lag (ms) | Findings pinned (T3 to T11) | Notes |
|---|---|---|---|---|---|---|---|---|
| 2026-12-04 (run 1) | Zen | not recorded | not graded (speakers attributed right when read) | not graded | not graded | not measured | not recorded | Leaving and rejoining the call merged into one transcript. |
| 2026-12-04 18:58–19:02 (run 2) | Zen | not recorded | 16/16 guest phrases (100 %), bot guests Anna and Boris | 0 | 1.0 | not measured | not recorded | A page reload mid-call merged into one transcript. The first ~70 s were missing: recording started late because the extension's host permissions were not granted after an update (fixed since: the popup shows a card asking for them). Recall not graded. |
| 2026-12-05 | Chrome 158.0.8127.38 on Windows 11 | manual | 12/12 with the longer pause before Stop | not graded (recorder mic off) | 1.0 in the longer-pause run | not measured | T3 checked in a separate call | Limited run with two scripted Russian-speaking guests and local GigaAM v4 RNN-T. In the overlap check, a shared segment listed both names, and the text mixed the two voices. See [manual stop timing](#telemost-manual-stop-on-windows). |

#### Telemost manual stop on Windows

On Windows 11 25H2 with Chrome 158.0.8127.38 and pleed 0.1.1 at `668bf49`, two guests played scripted Russian speech with virtual microphones. The recorder joined with its microphone off. Each run ended with the same synthetic sentence, «Отчёт будет готов к семи часам.» An independent recording of the same receiving WebRTC track continued for about eight seconds after Stop. The speech times below are estimates relative to the click, measured against the synthetic WAV.

| Wait after the sender finished playing the final WAV | Final speech on the receiving track relative to Stop | Saved pleed WebM | Local GigaAM v4 RNN-T |
| --- | --- | --- | --- |
| 0 s (about 20 ms in this run) | +1.08 to +3.09 s | Absent | Absent |
| 1.2 s | −0.14 to +1.86 s | About 0.11 s of the onset | Absent |
| 8.5 s | −7.40 to −5.40 s | Complete | «Отчёт будет готов к 7 часам.» under the correct speaker |

pleed stored the last chunk in all three runs. At 1.2 s, the last 100 ms of the saved WebM matched the same interval on the independently recorded track with a waveform correlation of 0.990. The rest of the sentence arrived after the click. GigaAM transcribed the complete independently captured utterance with the expected words. The source of the sender-to-receiver delay was outside the scope of this measurement.

### Discord

Manual with the owner's two accounts; never script an account. Account A (the owner's) records in Chrome with start mode `always`. Account B joins the same voice channel from a second browser started by hand, with its own profile folder so the flags apply:

```sh
open -na "Google Chrome" --args --user-data-dir="$(mktemp -d)" --use-fake-device-for-media-stream --use-file-for-fake-audio-capture="$PWD/tests/e2e/audio/anna.wav"
```

Give B the server nickname «Анна». B talks the wav (it loops); A reads the owner's lines from `owner_cues.md`. A third account (a friend) with `boris.wav` and the nickname «Борис» makes the full two-guest run; with two accounts `grade.py` reports the Борис phrases as `MISSING` and fails its recall gate: expected and not counted, read the per-phrase lines (every Анна phrase right, owner misattributed 0).

| # | Check | How | Expected |
|---|---|---|---|
| D1 | Grade | The run above, Chrome | Every Анна phrase under «Анна», owner misattributed 0, coverage >= 0.95 (with a third account: the full gate of Step 4). |
| D2 | A silent participant | B joins and stays silent for 2 minutes, then talks | No stream for B while silent, the session stays `recording` (it does not end for lack of media), and B's first words are not clipped. |
| D3 | Leave and rejoin | B leaves the channel and rejoins | A new participant stream for B (`p1` after B's first `p0`), the same participant, both parts under «Анна», one session. |
| D4 | Browsing mid-call | A opens other channels, servers and DMs during the call | The session continues (the lifecycle follows the call's connections, not the URL): one session, no `session_end`, no gap; names still resolve. |
| D5 | The same account in the desktop app | A joins the same account in the Discord desktop app | The popup shows «Discord disconnected this tab from the call (code …)» and the session ends `left`. Record the close code in the table and in [troubleshooting.md](troubleshooting.md#discord-the-popup-says-the-tab-was-disconnected). |
| D6 | Pin the DOM selectors | DevTools on the call page: `document.querySelectorAll(CALL_REGION_SELECTOR)` and `NAME_SELECTOR` (`extension/src/page/adapters/discord/index.ts` and `dom.ts`) | The region is the call panel / video grid (not the chat or the member list) and the names come from the call panel: B's server nickname is what the transcript shows, even after B writes a chat message. If the region selector matches nothing, names are read from the whole document (a chat avatar could then supply another display name): fix the selector. |
| D7 | A default-avatar user | An account with no custom avatar joins | Expected limit: the user stays `Speaker N` / «Участник N» (a default avatar has no user id in the DOM). Record what the DOM shows; if it exposes the id elsewhere, that is a new task. |
| D8 | Self-deafen | A self-deafens mid-call | Record whether audio is still received: if Discord stops sending it, the transcript has a gap for that time and the README limit says so. |
| D9 | Voice socket resume | A turns the network off for 5 to 10 s and back on | The session continues (no second `session_start`). In DevTools, the client's op 7 Resume carries `server_id` (key names and types only, never `token` or `session_id`); if the shape differs, fix `resumeOf` and its fixture. |
| D10 | Go Live ignored | B starts Go Live (screen share with audio) while talking, and A clicks **Watch Stream** on B's stream (a viewer opens the Go Live connection only while watching) | The Go Live connection is ignored: B's voice appears once, not twice; the raw event `discord.extra_pc` is present; the Go Live audio is not recorded. |
| D11 | ICE `failed` that recovers | Cut the network for 20 to 30 s (Network Link Conditioner, 100 % loss), then restore it | The adapter treats `failed` as closed (`isDead`): if the same connection recovers to `connected` after `failed`, the call must not end. Record the connection states seen; if it recovers, change `isDead`. Today a `failed` with no new connection within `CONTINUE_MS` (3 s) ends the session `left`. |
| D12 | Firefox 142+ | Repeat D1 with A in Zen (a Firefox 142+ build) | The same grade; names resolve; the mic is recorded. In an older Firefox Discord's voice does not work at all. |
| D13 | Three people | With the third account, B and C talk at once | Per-user tracks: each phrase under the right speaker even while both talk. |
| D14 | Channel switch | A moves to another voice channel mid-call, where B talks | The first session ends `left`, then a second `session_start` with the new channel's code; the new session records B's participant stream, not only A's mic. In DevTools, record whether the old peer connection is `closed` before the new `RTCPeerConnection` is constructed (the adapter relies on that order; if the new one comes first, it is ignored as `discord.extra_pc` and only the mic is recorded). |
| D15 | Normal hang-up | A leaves the call with Discord's hang-up button | The session ends `left` and the popup shows no `discord_dropped` notice. |
| D16 | DM call | A calls B in a direct message | `meeting_code` is `@me/<dm channel id>`. In DevTools, the client's op 0 has `server_id` equal to `channel_id` in a DM (key names and types only, never `token` or `session_id`): that assumption comes from desk research. Also check that the session title is the DM's name, without B's status or activity text. |

| Date | Browser | Close code (D5) | Guests right speaker % | Owner misattributed | Coverage | Selectors pinned (D6) | Default avatar (D7) | Deafen (D8) | Resume shape (D9) | ICE failed (D11) | Switch order (D14) | DM op 0 (D16) | Notes |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 2026-12-04 | Zen | not run | 100 % (attribution) | not graded | not graded | not recorded | not run | not run | not run | not run | not run | not run | PASS, the owner and a second account: a track per person, attribution 100 %, a leave and rejoin merged into one transcript (`join 1`, D3). |
| not run | Chrome | | | | | | | | | | | | |

### Zoom

Host in Chrome on a meeting from the owner's own account (a meeting whose host has switched on Zoom's protection against automated clients refuses the scripted guests), then `cd tests/e2e && uv run guests.py <zoom-url>`; admit the guests, read the owner's lines after `GO`. Repeat in Zen, and on at least two different meetings: Zoom chooses the audio mode per meeting and user (it is A/B tested), so one run shows one mode.

| # | Check | How | Expected |
|---|---|---|---|
| Z1 | The audio mode and its evidence | `jq -c 'select(.type=="raw" and .kind=="zoom.mode")' "$S/events.jsonl"` per browser; Zoom's debug token «A\|B2.0 / B1.0 / WA» if it is visible; `chrome://webrtc-internals` for peer connections, transceivers and DataChannel labels | One raw `zoom.mode` value (`webrtc1`, `webrtc2` or `wasm`) per run unless Zoom fails over mid-call (then one per mode; record each), and what decided it (per-user tracks, an `rt_channel`, `ZoomWebclientAudioDataChannel`, or playback energy). Write down both browsers' modes. |
| Z2 | The conference socket is on the main thread | Look for raw `zoom.active_speakers` and named `directory` entries in `$S/events.jsonl` (roster `7937`, active speakers `12033`) | Both appear while people talk. If `zoom.active_speakers` never does but `zoom.no_speaker_signal` (`source: "asn"`) does, Zoom runs the socket in a worker and the DOM flag is the signal: record it. |
| Z3 | `asn2` / `asn3` | Two people talk at once; read `asn1`, `asn2`, `asn3` of the raw `zoom.active_speakers` events | If `asn2` / `asn3` are the other concurrent speakers, switch the lane to `signal: "multi"` (`ZOOM_ASN_MIX`) and publish all of them; if they mean something else (earlier speakers), keep `single` and note the meaning. |
| Z4 | WebRTC 1.0 | A run in `webrtc1` | Every participant stream's id parses (`<userId>+…`) and the node id matches a roster entry: every `participant` stream has a `directory` name, no `src:` speaker in the transcript. |
| Z5 | WebRTC 2.0 `associate` | A run in `webrtc2`: DevTools, the conference socket frames (events `32769` / `32770`) and the `rt_channel` DataChannel | Pin where `associate[]` arrives, its exact nesting, the detach shape (`user_id.is_current === false`) and whether a mid is re-bound to another user (`associateLists` / `associationsOf` in `rwg.ts`); fix them and their fixtures to the real shape. Never copy event `12039`. |
| Z6 | A loudest-N cap | A meeting with 4 or more people talking | Record whether Zoom delivers only the loudest N (as tracks, mids or in the mix) and what N is; people beyond it go to the README limits. |
| Z7 | The owner's own voice | The owner talks alone | It never comes back as a remote track: no remote participant stream for the owner, and the WASM mix is silent. |
| Z8 | Share audio | A second device shares a tab with audio | The raw event `zoom.share_audio` appears once (the 512 flag), no stream is recorded for it, and voices are not duplicated. |
| Z9 | Grade per mode | `grade.py` for each run | WebRTC modes: same gate as Meet. WASM: expect lower coverage because quick turns and overlaps are marked `A + B` or `Unattributed`: record the numbers, do not retune the gate. |
| Z10 | Calibrate the WASM lags | In WASM, per turn: time of the `activity` event that names the speaker minus the phrase's real start, for `asn1` and for the DOM flag separately | Put the measured `on_lag_ms` into `ZOOM_ASN_MIX` and `ZOOM_DOM_MIX` (provisional 500 and 800 today); the first words of every turn then land under the right speaker. |
| Z11 | Views | In WASM switch to gallery view, then to screen share, during the run | Gallery: the DOM flag still names the speaker (`ACTIVE_SELECTORS`). Screen share: no active tile exists, so the signal comes from `asn1` alone, or the speech is `Unattributed`. Record which source worked in each view. |
| Z12 | DOM selectors | DevTools in the meeting: pin the name label (`NAME_SELECTORS`), `selfName` (the marker after your own name: «(You)», «(Я)»?) and the footer audio button (`FOOTER_SELECTOR`, its `aria-label`) | The names, the own name and `micMuted` read correctly in English and Russian. The code reads the dedicated audio button (`AUDIO_BUTTON_SELECTORS`) first and accepts Russian «Выключить» / «Отключить» звук/микрофон and «Включить …» (short forms too), and skips buttons acting on everyone (`OTHERS_LABEL`: «Mute All», «Отключить звук всем»); the Russian wording is a guess, unverified live. Check against a host's «Mute All» and a Russian Zoom, and put the real labels into `MUTED_LABEL`, `UNMUTED_LABEL`, `OTHERS_LABEL` (`dom.ts`). Also check whether roster `7937` updates carry your own mute state (a locale-free signal to prefer later; whitelist only that field). |
| Z13 | No bot wall for a real browser | Join as a normal user, extension on, in Chrome and in Zen; note whether the host's protection ever shows the wall to a non-automated browser | No `zoom_blocked` notice, the meeting loads normally: none of our read-only page hooks (`WebSocket`, `RTCPeerConnection`, `createDataChannel`, `AudioNode.prototype.connect`, `getUserMedia`; their `toString()` is not `[native code]`) triggers Zoom's anti-bot checks. If a wall shows, say which browser, which meeting setting and the text it showed. |
| Z14 | Firefox analyser | Zen in WASM mode: does the playback tap's analyser keep producing levels while nothing downstream is connected to it? | Raw `zoom.mode` is `wasm`, and `activity` events name speakers while the mix has speech, about as often as in Chrome. If they never do in Zen, Firefox starves the unconnected analyser: connect it to a silent gain node. |
| Z15 | The PWA | Join once through the PWA shell (`/wc/home`) | The call iframe records: one session, with participants; the shell itself is not recorded. |
| Z16 | Console | The console of the page and of the call iframe during a whole run | No error from `page.js` under Zoom's Document-Isolation-Policy, and Zoom's own audio and video work as without the extension. |
| Z17 | CPU | Step 7, on a WASM run and on a WebRTC run | Delta of the means < 5 % of one core. |
| Z18 | Guest harness selectors | Read the guests' log lines | `IN_MEETING` (a guess), `JOIN_AUDIO`, the name field and `JOIN_BUTTON` in `tests/e2e/zoom.py` find their elements. The line «no Join Audio button: this guest may be silent» is false when Zoom joined the audio by itself: check that the guest's phrases are in the transcript, then drop or soften the warning. |
| Z19 | WASM session end | In WASM, leave the meeting and stay on Zoom's «you left» screen for 30 s; repeat in a meeting where Z2 found the conference socket in a worker | The session ends `left` within a few seconds. If it does not (no socket on the main thread, and the playback worklet stays connected after leaving), the mix keeps recording silence until the tab closes: record it; the fix is a DOM end signal (the «meeting has ended» / «you left» text, pinned first). |
| Z20 | The WASM microphone | In WASM, unmute and talk | The owner's mic stream is recorded. If not, check whether Zoom clones its `getUserMedia` track before connecting it (`track.clone()`): the adapter accepts only the page's own `getUserMedia` tracks, so a clone is never recorded. |
| Z21 | ICE restart after `failed` | Cut the network for 20 to 30 s, then restore it, in a WebRTC run | Record the peer connection states. The adapter treats `failed` as terminal and drops its tracks; if the same connection recovers to `connected` (an ICE restart on the same tracks), the per-user streams must come back: then change `pruneTracks`. |
| Z22 | Failover WebRTC → WASM | In a WebRTC run block UDP mid-call (pfctl or Network Link Conditioner) | Raw `zoom.mode` turns `wasm`, the mix lane starts in the same session and the per-user streams stop; voices are never recorded twice. Also note the case where the peer connection stays open for video and its audio transceivers stay `live`: that holds the mode at `webrtc2` and nothing is recorded from the mix. |
| Z23 | A second playout | In WASM, during the run (share audio from another device, a notification sound) | Worklets of one audio context are one recording. If raw `zoom.playouts` appears, a worklet of a second context started playing: the mix lane stays on the one that has sound, moves to the other only when the first is silent, and never records both. Record what the second playout was. |
| Z24 | Footer auto-hide | In a run, leave the mouse still until Zoom hides its toolbar, while unmuted and talking | The owner's mic stays recorded. If Zoom removes the footer from the page when the toolbar hides, `micMuted` reads unknown and the mic is chopped whenever the mouse is idle: record it. |
| Z25 | The page's audio graph | Log `AudioNode.prototype.connect` / `disconnect` before `page.js` runs, join, leave the call's audio and join it again | Today (7.3.0): `AudioWorkletNode → GainNode → MediaStreamAudioDestinationNode`; leaving cuts only the gain from its target, joining again connects the same gain to a new one. Any other wiring needs a case in `audio.test.ts`. |
| Z26 | Leave the call's audio and join it again | Record, «Leave Computer Audio», wait 20 s, join the audio, talk, leave the meeting | One session with `mix` and `mix2`, `mic` and `mic2`, in one transcript; no «Cannot record» while the audio is left on purpose. |
| Z27 | «Cannot record» | A page script that runs before `page.js` and replaces `window.GainNode` makes the wiring unknown; join the audio | After about 12 s: the amber warning on the page, `!` on the icon, the reason in the popup, no REC. Nothing on the join page, in a waiting room, before the audio is joined, or when everybody is silent. |
| Z28 | REC means audio arrived | Record with the daemon running, then with it stopped | `REC` comes only after the daemon has stored a chunk (`…` before); with the daemon stopped it is `!`. |

| Date | Browser | Meeting | Mode (Z1) | Evidence | Guests right speaker % | Owner misattributed | Coverage | asn2/asn3 (Z3) | Associate shape (Z5) | Lags measured (Z10) | CPU delta | Notes |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 2026-12-04 | Chrome | not recorded | `wasm` | one mixed recording, cut by Zoom's DOM active-speaker signal | 7/7 guest phrases under one consistent speaker each (bot guests; their display names were typed by hand and swapped, not an attribution error) | not graded | 76 % | not graded | not applicable (`wasm`) | not measured | not run | Tails of turns after pauses went to `Unattributed`. Root cause: Chrome's 60 ms Opus frames broke the chunk clock. Fixed afterwards (the clock is fit from packet timestamps); not re-run live after the fix. |
| 2026-12-04 (first try) | Zen | not recorded | not recorded | nothing recorded | not graded | not graded | not graded | not graded | not graded | not measured | not run | Did not record: Firefox plays Zoom's audio through a page `MediaStreamAudioDestinationNode` into an off-DOM `<audio>` with `setSinkId`, which the extension did not tap. Fixed. |
| 2026-12-04 (after the fix) | Zen | not recorded | `wasm` | mix lane | not graded | not graded | not graded | not graded | not applicable (`wasm`) | not measured | not run | Records: the consent banner showed and the active speaker was attributed. No mic lane in that session (the owner was muted). Not graded. |
| 2027-01-01 | Zen 1.28b, headless, throwaway profile | Zoom's own test meeting (one participant) | `wasm`, Zoom web 7.3.0 | mix lane and mic lane | no second participant: the test meeting admits one | not graded | not graded | not graded | not applicable (`wasm`) | not measured | not run | Before the fix nothing was recorded (0.1.4 did not see a playout connected through a `GainNode`). After it: the consent banner, REC after the first stored chunk, Z25 to Z27 pass, leaving the page ends the session, and the owner's phrases from before and after the audio was joined again are in one transcript. |
| 2027-01-01 | Chrome for Testing 159, headless | Zoom's own test meeting | not reached | none | none | none | none | none | none | none | not run | Zoom refused the join: «Automated bots aren't allowed to join this meeting». Not worked around, so the current Zoom is untested in Chrome. The audio hook alone was run in that Chrome on a local page with a real `AudioWorkletNode`: direct and through a gain, both connection orders, to the speakers and to a `MediaStream`, reconnected and closed; one tap each time, taken before the gain. |

Not verified live as of 2027-01-01: a second participant's voice on Zoom web 7.3.0, the page after the host ends the meeting or removes the user (a session with no sound then ends within 10 minutes at the latest), a waiting room, and Chrome.
