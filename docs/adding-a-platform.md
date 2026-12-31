# Adding a call platform

A platform is supported by an **adapter**: the only platform-specific code in pleed. It lives in the page, watches the call, and tells the page core what exists and who is speaking. The core owns everything else (session, recorders, consent, upload), and the daemon needs no change unless the platform needs special decoding. The Google Meet adapter (`extension/src/page/adapters/meet/`) is the reference for per-track platforms with a shared lane; the three newer ones show the other shapes (below).

## The one rule: attribution by construction

A speaker is named because the **platform says so** (a track that belongs to one participant, or an activity signal the platform itself provides), never because a voice sounded like someone. An adapter must not guess. What the platform does not say is emitted as unknown: the daemon shows the speaker as `Speaker N` and marks the attribution `unresolved`. If a platform gives no per-speaker streams, look for structural signals (active-speaker events, per-participant levels) before giving up; if there are none, document the platform as unsupported and say why.

## The interface

`extension/src/page/adapters/types.ts`:

```ts
interface Adapter {
  platform: string;                       // "meet": also the key in config and in the session id
  matches(loc: Location): boolean;        // does this page belong to the platform?
  attach(ctx: AdapterContext): void;      // hook the page; called once, never throws out
}

interface AdapterContext {
  emit(event: ProtocolEvent): void;
  recordTrack(stream: string, kind: StreamKind, track: MediaStreamTrack, participant?: string, mixed?: MixedSpec): void;
  stopTrack(stream: string): void;
  audioTap?: AudioTap | null;             // only when the adapter sets encodedTap
  onPeerConnection(callback: (pc: RTCPeerConnection) => void): void;
  now(): number;                          // epoch ms
  sessionId(): string | null;
  notice(kind: PageNoticeKind, code?: number): void;  // tell the popup something about this page
  soundMissing(missing: boolean, meetingCode?: string): void;  // the user is in a call that cannot be heard
  startSession(meta: { meeting_code: string; title?: string; url?: string }): string;
  endSession(reason: "left" | "page_closed" | "no_media" | "user_stop"): void;
}
```

`Adapter` also has two optional members: `encodedTap` (see below) and `idle()`, which resolves once every payload received so far was handled (tests only).

How it fits together: the core (`page/core.ts`) is started in the page's own JavaScript world at `document_start`, attaches the **first** adapter whose `matches` returns true, and hooks `RTCPeerConnection` so every connection the page creates is passed to `onPeerConnection` callbacks after its constructor ran. `startSession` sends `session_start` and asks the relay whether recording is allowed (start mode, exclude list, pairing); `recordTrack` can be called straight away: the core remembers tracks and starts recording only when allowed, and announces each stream with `stream_added` when audio really flows. Stream ids must be unique per session (the core refuses and logs a reused name, even after `stopTrack`); use a new name for a new recording.

## What the adapter reports

Events are listed in [protocol.md](protocol.md). The adapter uses these:

| What | How |
|---|---|
| A track per participant | `recordTrack("p1", "participant", track, "<participant id>")`: everything on the stream belongs to that participant. Best case, no signal needed. |
| Your own microphone | `recordTrack("mic", "mic", track)`: the whole stream is the self participant (the daemon takes the self id from the directory entry with `is_self: true`). |
| A mixed track | `recordTrack("lane0", "lane", track)`: several people share it, and the platform has to say who is audible on it. |
| A server mix with a speaking signal | `recordTrack("mix", "lane", track, undefined, {signal, on_lag_ms, off_lag_ms})` (the `mixed` argument, `MixedSpec` in `shared/protocol.ts`; it becomes `stream_added.mixed`). `signal: "multi"` when the activity set may hold several people at once (Telemost's slot voice activity), `"single"` when it names at most one (Zoom's active speaker). `on_lag_ms` / `off_lag_ms` (0 to 10 000) say how late the signal turns on and off after the speech does; measure them live and keep them in a named constant. See [protocol.md](protocol.md). |
| Something the user must know | `ctx.notice(kind, code?)`: a line in the popup for this page, posted at once, whatever the session phase. `kind` is one of `PAGE_NOTICES` in `shared/messages.ts` (`discord_dropped`, `zoom_blocked`); a new kind needs its `notice_<kind>` strings in `popup/i18n.ts` and a branch in `popup.ts`. |
| A call you cannot hear | `ctx.soundMissing(true, code)` when the user is in the call's sound and you have had nothing to record for 10 to 15 s, `ctx.soundMissing(false)` when that is over. pleed then says «Cannot record» on the page, `!` on the toolbar icon and the reason in the popup. It works without a session, which is the case that matters: a platform changed its audio and the adapter noticed no call. Never report silence, a join page, a waiting room or a user who has not joined the sound; if the platform's quiet looks the same as a broken hook, do not report it. Only Zoom does this today. |
| Who is audible on a lane | `emit({type: "activity", t, changes: [{stream, sources: [...]}]})`: the set of platform source ids audible on each stream **right now**, only on change (Meet: CSRCs as decimal strings). Convert platform clock readings to epoch ms (Meet: `performance.timeOrigin`). |
| Who the participants are | `emit({type: "directory", t, entries: [{participant, name?, is_self?, sources?}]})`: an upsert; `sources` maps platform source ids to this participant, `is_self` marks you. Send it whenever the platform reveals or changes names. Unknown extra fields are kept. |
| The title | `startSession({title})` and later `emit({type: "title", t, title})`. The title is also what the exclude list is matched against, so give it as early as you can. |
| The end | `endSession("left" | "page_closed" | "no_media" | "user_stop")` when the call is over (leave button, page hide, no live media for a few seconds). |
| Diagnostics | `emit({type: "raw", t, kind, data})`: platform payloads kept for diagnostics and reprocessing; bounded in size. |

The daemon's timeline (`pipeline/timeline.py`) combines them: `participant` and `mic` streams are attributed `stream`; on a `lane` the activity signal cuts the lane up and the directory names the sources (attribution `signal`); a source with no directory entry becomes `src:<id>` (`unresolved`). Intervals are widened by 250 ms on each side, a lane carries one speaker at a time, and when a mapped source is audible on a lane, unmapped ones on it are treated as platform helper streams and ignored.

A `mixed` lane is cut by `pipeline/mixlane.py` instead: every run of the activity signal is moved back by its declared lag, and every moment of the lane then goes to someone. One named source: attribution `mixed`. Several at once (`multi`), or quick alternation on a one-name signal (`single`, runs under 2 s back to back): one `overlap` speaker with the people in `members`, shown as `A + B`. No source named: the pseudo-speaker `unattributed`. Nothing is split or resolved by voice; the self participant is never a speaker on a mixed lane (give the owner's voice its own `mic` stream); `coverage` drops for the unnamed and overlap stretches. The mixed audio stays in the session folder under the normal retention and `events.jsonl` keeps the raw timeline, so a later stage could tie-break disputed stretches. Do not build that stage into an adapter.

If the platform needs a different notion of "source", the vocabulary of `sources` is yours (opaque strings), as long as `activity` and `directory` agree.

## Helpers an adapter can use

- **`encodedTap`** (`Adapter.encodedTap = true`, opt-in). The core installs the encoded-frame tap (`ctx.audioTap`, `page/tap.ts`) before the page script runs. Only for a platform whose page takes the receivers' encoded audio and leaves the tracks silent (Meet in Chrome). The tap puts a stream between the page and its frames, so a platform that decrypts or transforms frames itself must not set it: Discord (its end-to-end voice decryption runs in that path), Telemost and Zoom do not.
- **`hookWebSockets(win, watch, log)`** (`page/ws.ts`). Watches the page's sockets read-only: `watch(url)` returns a tap (`onMessage`, `onSend`, `onClose`, `onClosing`) for the sockets the adapter recognises, or `null` to leave one alone. The hooked class is a subclass of the native one; every call goes to the native implementation first and its result and exceptions stay the page's. A window is hooked once however many adapters run. Used for Telemost's goloom roster and slot voice activity, Discord's voice gateway (who joined, which channel) and Zoom's conference socket (roster, active speakers, mid bindings). Parse with a **whitelist** parser that returns only the fields the adapter needs: the same sockets carry credentials (goloom `hello`, Discord op 0/7 `token` and `session_id`, Zoom event 12039 `encryptKey`) that must never be logged, stored or emitted.
- **`MicFollower`** (`adapters/common/mic.ts`). Records the audio track a peer connection sends as the stream `mic`; a swapped microphone becomes `mic2`, `mic3`, and a mic that no sender carries any more is stopped. Call `reset()` when a session starts and `follow(senderAudioTrack(pcs, report))` every second while it is active.
- **Page notices**: see `ctx.notice` above.
- **Call frames in iframes.** Telemost runs the call in an iframe (`/private-join/<room>` inside `/j/<room>`), Zoom's PWA shell (`/wc/home`) runs the meeting in one. Register both content scripts with `all_frames: true` for the call frame's address only (not the shell's: `exclude_matches` in the manifest), and expect one core and relay per frame. The background is frame-aware (it remembers which frame a session belongs to), so the adapter needs nothing special; `matches()` must then pick the call frame by its path.
- **Platform-specific hooks** stay in the adapter's folder: Zoom's `hookDataChannels` (reads only the label of `createDataChannel`), `hookAudioGraph` (fan-out from Zoom's playback node, before the page's volume control, whether it is connected to the output directly or through a `GainNode`; never disconnects or replaces anything of the page's) and the `getUserMedia` observer. The same read-only rule applies: the original runs first with its own `this` and arguments, its return value and exceptions are the page's.

## The three newer adapters, as references

| Adapter | Shape | Read it for |
|---|---|---|
| `adapters/telemost/` | One selected server mix (usually `audio_AA`) plus the goloom roster and per-slot voice activity: a `mixed` lane with a `multi` signal, microphone separate. | `parseGoloom` whitelist, mix handover when the current receiver stops carrying audio, slot count diagnostics. |
| `adapters/discord/` | One decrypted track per user: participant streams `p0`, `p1`…, as Meet (Discord's own MediaStream id `<userId>-<ssrc>` only tells which user a track belongs to). Names from the DOM, lifecycle from the call's connections, never from the URL. | Following the oldest call connection and ignoring Go Live, the `CONTINUE_MS` grace period, `notice("discord_dropped")`. |
| `adapters/zoom/` | Three audio stacks chosen by Zoom per meeting (WebRTC 1.0 per-user tracks, WebRTC 2.0 mids bound to users, WASM one mixed playout): detect the mode from evidence and record from exactly one, so the same voices are never recorded twice. | `ModeTracker`, the playback tap and energy gate, the mix lane with a `single` signal that is only believed while the mix has sound. |

In Telemost, the extra audio receivers are normally silent. Once the relay allows page capture (including the existing bounded buffer in ask or manual mode), the adapter can use instantaneous Web Audio levels to recover a mixed lane when the selected receiver is silent and another receiving track has sound. An extra audio MID must belong to a connection with a known mix and have a remote speaking signal. The regular mix must stay quiet for 2 s first: the server keeps a speaker marked for about 1.5 s after a phrase, and an extra receiver may be carrying shared-screen audio. The adapter keeps the selected receiver whenever both have sound, except that it leaves an extra receiver as soon as a regular mix has sound again, so a shared video never replaces speech. The probe does not encode, retain or send audio; it is closed when page capture stops. Level measurements do not identify a speaker or prove that two receiver tracks carry the same mix. A handover starts a uniquely named mixed lane with the current speaking set and closes the old lane at `stream_removed`, without inserting an artificial voice-activity change. `telemost.mix_switch` records only the technical MID categories and the reason for the handover. `telemost.mix_silent` is noted once per episode when the server reports remote speech for 3 s and the selected mix has no sound, even if there is no other receiver: look for it first when a recording has no remote voices.

## Rules for adapter code

- **Never throw into the host page.** Every hook, listener and timer is wrapped; a failure is logged once per kind (`report`) and the page keeps working. When wrapping a page function (`createDataChannel`, `fetch`, `XMLHttpRequest`), the original must be called with the original `this` and arguments, and its own errors must stay the page's.
- **Read, do not change.** Read clones of responses; do not modify page state or media.
- **No extension APIs, no injected `<script>`, no AudioWorklet** in the page script: the platform's CSP and a hostile page both make them unsafe, and the build test checks that the page bundle contains none.
- **Nothing is sent before it is allowed.** The core and the relay enforce consent; an adapter must not send data around them.
- **Keys and secrets**: never log or emit tokens, cookies or other credentials from the platform's payloads; keep `raw` payloads to what the pipeline or a bug report needs.
- **One call at a time per page.** A new call after `endSession` is a new session; do not carry participants from one meeting to another (Meet clears its directory when the meeting code changes).
- Platform schemas change without notice: parse defensively (the Meet adapter walks protobuf messages for known field numbers instead of fixed paths), and make an unexpected shape degrade to `unresolved`, not to a wrong name.

## Steps

1. **Recon first.** In a real browser (automated browsers are often refused by call platforms), find: how remote audio arrives (one track per participant, or a few mixed lanes), what maps a track or an audio source to a person (SFU track, a signalling WebSocket, a data channel, the DOM), and how names reach the page. Keep real captures only in `extension/tests/fixtures/private/` (gitignored): never commit recordings or payloads of real people.
2. **Write the adapter** in `extension/src/page/adapters/<platform>/index.ts` (split helpers into files next to it, as Meet does: `lanes`, `csrc`, `collections`, `dom`, ...), exporting `create<Platform>Adapter()`.
3. **Register it** in `extension/src/page/main.ts` (the `adapters` array) and in `extension/src/shared/protocol.ts` (`Platform` type and `SUPPORTED_PLATFORMS`).
4. **Permissions.** Add the site to `host_permissions` and to the `matches` of **both** content scripts (`page.js` in the MAIN world and `relay.js`) in `extension/manifest.base.json`.
5. **Labels and defaults.** Add `platform_<name>` to the popup strings in `extension/src/popup/i18n.ts` (English and Russian; `meet`, `telemost`, `discord` and `zoom` exist there). The settings page keys `platform.<name>` in `daemon/src/pleed/web/i18n.js` already exist for `telemost`, `discord` and `zoom` (add one for any other name). Also add the platform to the fallback `DEFAULT_CONFIG.platforms` in `extension/src/background/settings.ts`, which the extension uses until it has asked the daemon once.
6. **Daemon config.** The platform name must be in `PLATFORM_NAMES` in `daemon/src/pleed/config.py` (`meet`, `telemost`, `discord`, `zoom` are already there); its `enabled` and `start` settings are served to the extension through `GET /v1/extension-config` with no further work. Add decoding to the daemon only if neutral events cannot express the platform.
7. **Tests** (below).
8. **Docs.** Update the support table in `README.md` and `README.ru.md`, with the browsers and the known limits, and the platform's call link in [calendar.md](calendar.md#how-a-call-is-matched-to-an-event) if calendar matching knows it. Add a live checklist to [testing.md](testing.md#live-acceptance-telemost-discord-and-zoom): every selector, constant and payload shape you could not verify without a live call (they live as named constants with the comment `unverified (<source>); pin at the first live run`) is a line in it with its expected result.

## Not built yet

Written down so nobody builds them by accident: Yandex «Конспект» (Telemost's server transcript) as a second source for Telemost; telling apart overlapping or quickly alternating speakers by voice (adapters keep the data a later stage needs, and build nothing); Discord Go Live audio.

## Testing expectations

- **Adapter tests** in `extension/tests/<platform>/`, on synthetic fixtures built with fakes (see `tests/meet/fakes.ts`: fake peer connections, receivers, tracks, data channels and an `AdapterContext` that records calls) and encoders for the payloads. Cover: the session starts when media appears and ends for each end reason; a stream is recorded per track; activity is emitted only on change and with epoch-ms times; the directory resolves names, `is_self`, and renames; an unmapped source stays unmapped; a second call does not inherit the first one's people; every hook survives a throwing page function and a malformed payload without throwing into the page.
- **Integration**: the adapter attached to a real `Core` and `Relay` with the fake window helpers (`tests/page-helpers.ts`), as `tests/meet/adapter.test.ts` does.
- **Protocol fixtures**: if you add event shapes, add them to `tests/fixtures/protocol/` and make both the daemon and the extension tests pass on them.
- **Build test** (`tests/build.test.ts`) must stay green: the manifest names only files that exist and the page bundle uses no extension API.
- `cd extension && npm test && npm run typecheck && npm run build`, and `cd daemon && uv run pytest` if the daemon changed.
- **Live acceptance**: a real call with scripted guests, graded as in [testing.md](testing.md): every guest phrase under the right speaker, none of your own lines under someone else, coverage at least 0.95. A platform is marked supported in the README only after that run passes in at least one Chromium-family and one Firefox-family browser. Until then the README cell of a browser family without a live run says «Built; not yet tested live» (the Chromium family of Telemost and Discord today).
