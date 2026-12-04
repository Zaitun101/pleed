# pleed protocol

Wire contract between the browser extension and the local daemon. Reference implementation: `daemon/src/pleed/protocol.py`; shared fixtures: `tests/fixtures/protocol/`.

## Protocol v1

Session id: `<platform>-<YYYYMMDDTHHMMSS>-<4 lowercase base32 chars>`, generated in the page. All `t` values are epoch ms. Adapters convert Chrome `performance.now()`-based CSRC timestamps with `performance.timeOrigin`.

Events (JSON, field `type`):
- `session_start {protocol, session, platform, meeting_code, title, url, started_at, ext_version, browser}`
- For the Telemost chooser, `session_start` can carry both `recording_role: "personal"|"guest"` and `recording_attempt` (32 lowercase hex digits). Rejoin requires the same role and attempt. Older sessions omit both. [Guest fixture](../tests/fixtures/protocol/valid_recorder.json)
- `stream_added {t, stream, kind: "lane"|"participant"|"mic", participant?: string, recorder_start: number}`: for `participant` streams the whole stream belongs to one participant. `mixed` is optional and additive within v1 (like `title.meeting_code`), allowed only on `kind: "lane"`: it says the lane is a mix of several people and how its `activity` signal behaves: `mixed: {signal: "multi"|"single", on_lag_ms: number, off_lag_ms: number}`. `multi`: the activity sets may hold several people at once (Telemost server VAD); `single`: at most one name at a time (Zoom active-speaker flag). `on_lag_ms` / `off_lag_ms` (0..10000): how late the signal turns on / off after the speech does. The daemon refuses `mixed` on a `participant` or `mic` stream; a daemon that predates it keeps it as an unknown field and ignores it. Example: `tests/fixtures/protocol/valid_mixed_lanes.json`.
- `stream_removed {t, stream}`
- `activity {t, changes: [{stream, sources: string[]}]}`: the set of platform source ids audible on each stream right now (Meet: CSRCs as decimal strings). Emitted only on change.
- `directory {t, entries: [{participant, name?, is_self?, sources?: string[]}]}`: upsert. Unknown fields are kept.
- `title {t, title, meeting_code?}`: `meeting_code` is optional and additive: the adapter sends it once when a call that began without a code (Meet's `/new` page) gets one. The daemon stores it only while the session's meeting code is empty; a daemon that predates it keeps it as an unknown field and ignores it.
- `raw {t, kind, data}`: platform payloads kept for diagnostics and reprocessing. The daemon ignores them except `lost_audio`.
  One `kind` is read by the daemon: `lost_audio` (sent by the extension when it had to drop audio of the session, e.g. its buffer was full; `data: {reason, stream, first_seq}`). It marks the session `lost_audio`, and its transcript `incomplete`. Example: `tests/fixtures/protocol/lost_audio_marker.json`.
- `consent {t, mode, decision: "yes"|"no"|"timeout", buffered_from}`
- `session_end {t, reason: "left"|"page_closed"|"no_media"|"user_stop"}`

Audio: `PUT /v1/sessions/{sid}/streams/{stream}/chunks/{seq}?t=<epoch ms at dataavailable>`, body = WebM/Opus bytes, 2000 ms chunks, `seq` from 0. Re-sending a seq returns `200 {"duplicate":true}` and does not append.

HTTP (all except `/v1/health` and `/v1/pair` need `Authorization: Bearer <token>`):
- `GET /v1/health → {ok, version, protocol}`
- `POST /v1/pair {code} → {token}`. The code comes from `pleed pair`: 6 digits, valid 10 minutes, single use.
- `GET /v1/extension-config[?build=<id>&browser=<name>] → {protocol, platforms: {meet: {enabled, start}}, exclude: string[], bundled_builds: {chrome?: string, firefox?: string}, ...}`. `exclude`: the page core does not record a meeting whose title or meeting code contains any of these strings (case-insensitive substring). The query and `bundled_builds` are optional and additive within v1. `build` is the extension's build id, `chrome-<12 hex>` or `firefox-<12 hex>`: a content hash of the built files that `extension/build.mjs` stamps into the scripts and writes to `extension_dist/<target>/BUILD`. `browser` is `<name>/<major>` (`chrome/120`). The daemon remembers the last build per paired browser (keyed by the token's sha256, in `extension_builds.json` next to `tokens.json`) for `pleed doctor` (`extension_build`), and answers with the build ids it carries per target; the popup warns when its own build differs from the one for its target. A missing or malformed `build` means unknown, never an error: an extension that predates build ids keeps working, and a daemon that predates them ignores the query.
- `POST /v1/sessions/{sid}/events` body: JSON array of events
- `POST /v1/recorder {url, role: "guest"}` reserves or returns the managed guest. `GET /v1/recorder?url=…` returns the guest status or `null`. `DELETE /v1/recorder {url}` stops the guest and drains its outbox. `POST /v1/recorder {url, role: "personal", session, title}` returns `{attempt}` for the confirmed session. Control requires a paired extension token. The guest uses a separate, attempt-scoped token for configuration and remote-lane ingest after admission.
- Extensions that honor the recording chooser advertise `recording_chooser=1` on `GET /v1/extension-config`. When the chooser is enabled, extensions without this flag receive Telemost as disabled. The managed guest's config includes its attempt, room code and expected display name.
- `PUT` chunk (above)
- `GET /v1/sessions?limit=20`, `POST /v1/sessions/{sid}/retry`
- `POST /v1/sessions/{sid}/reveal`: body `{path?}`, shows one of the session's output files in the file manager (default: the first). Only a path listed in the session's `outputs` is accepted (`403 not_an_output`).
- `POST /v1/ui-token → {token, expires_in}`: a settings-page token valid for 1 hour (`expires_in` seconds). Only an extension token (from `/v1/pair`) may ask; a page token gets `403 extension_token_required`. The popup opens `/ui/#token=<that token>`, so the extension's permanent token never appears in a URL. Added within v1 (a new endpoint; nothing existing changed).
- `GET /v1/status`, `GET /v1/engines`, `GET|PUT /v1/settings`
- `POST /v1/engines/{name}/test`: runs the bundled speech sample through one engine (`auto` for the one `auto` picks) and returns `{engine, kind, ok, text?, seconds?, audio_seconds?, error_code?, error?, fix?}`. A cloud engine needs the body `{"confirm": "<engine>"}` (`409 confirm_required` otherwise), because the test sends audio to its provider. One test at a time (`409 busy`).
- `GET /v1/doctor[?lang=en|ru] → [{id, ok, warn, message, fix}]`: the `pleed doctor` checks, worded by the daemon.
- Calendars (settings page; added within v1, new endpoints only): `GET /v1/calendars → [{id, label, self_emails, enabled, url_hint, last_sync: {at, ok, error, error_code, fix, event_count} | null}]`; `POST /v1/calendars {url, label?, self_emails?, id?} → 201` (the calendar as listed; the https address is checked with one fetch, `400 bad_feed` with `detail` when it is not an iCalendar feed; `id` of an existing calendar replaces its address); `DELETE /v1/calendars/{id} → {ok}`; `POST /v1/calendars/{id}/test → {ok, error, error_code, fix, at, event_count, next: [{title, start, end, has_call_link}]}` (syncs now). `error_code` is stable for translation (`bad_address`, `link_rejected`, `web_page`, `not_ical`, `unreadable`, `redirects`, `http_error`, `timeout`, `too_large`, `network`, `not_modified`, `no_secret`, `unexpected`); `fix` is the English repair hint (null when the sync worked). The secret address is never returned: `url_hint` is `https://host/…`. `PUT /v1/settings` may edit only a calendar's `label`, `self_emails` and `enabled`: another key (such as `url`) is `400 calendar_field_read_only`, adding or dropping calendars `400 calendars_managed`.
- `GET /ui/` (static settings page; it reads its token from the URL fragment)

CORS: only `chrome-extension://<id>` for the known ids (the unpacked build's pinned id and the Chrome Web Store id, `CHROME_EXTENSION_IDS`), any `moz-extension://*`, and same-origin `/ui`. Any other `Origin` → 403.

## Parsing rules

- Extra fields on any event are accepted and kept. Unknown event `type` values are kept as raw unknown events, never rejected (forward compatibility).
- A `session_start` whose `protocol` is not `1` is refused: `ProtocolMismatch`, mapped to HTTP `426 Upgrade Required` by the server.
- Every other malformed event (missing `t`, bad session id, `kind` outside `lane|participant|mic`, ...) is a validation error (HTTP `422`).
- `t`, `started_at`, `recorder_start` and `buffered_from` are JSON numbers (epoch ms); booleans are not numbers.

## Examples

Session id: `meet-20261203T101530-k3x7`.

```json
{"type": "session_start", "protocol": 1, "session": "meet-20261203T101530-k3x7", "platform": "meet", "meeting_code": "abc-defg-hij", "title": "Weekly sync", "url": "https://meet.google.com/abc-defg-hij", "started_at": 1796292930000, "ext_version": "0.1.0", "browser": "chrome/120"}
{"type": "stream_added", "t": 1796292931100, "stream": "s1", "kind": "participant", "participant": "p-alice", "recorder_start": 1796292931110}
{"type": "directory", "t": 1796292932000, "entries": [{"participant": "p-alice", "name": "Alice", "sources": ["1234567890"]}, {"participant": "p-self", "name": "Me", "is_self": true}]}
{"type": "activity", "t": 1796292933000, "changes": [{"stream": "s0", "sources": ["1234567890"]}, {"stream": "s1", "sources": []}]}
{"type": "consent", "t": 1796292936000, "mode": "ask", "decision": "yes", "buffered_from": 1796292930000}
{"type": "session_end", "t": 1796293000000, "reason": "left"}
```

`POST /v1/sessions/meet-20261203T101530-k3x7/events` takes these as one JSON array. A complete valid session is in `tests/fixtures/protocol/valid_session.json`; the `invalid_*.json` files there must each be rejected.

Audio chunk:

```
PUT /v1/sessions/meet-20261203T101530-k3x7/streams/s1/chunks/0?t=1796292933100
Authorization: Bearer <token>
Content-Type: audio/webm

<WebM/Opus bytes, 2000 ms>
```

A repeat of the same `seq` answers `200 {"duplicate": true}`.
