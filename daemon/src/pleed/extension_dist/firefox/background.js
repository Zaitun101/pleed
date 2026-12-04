"use strict";
(() => {
  // src/shared/protocol.ts
  var PROTOCOL_VERSION = 1;
  var DEFAULT_DAEMON_URL = "http://127.0.0.1:47811";
  function platformOfHost(hostname) {
    const host = hostname.toLowerCase();
    if (host === "meet.google.com") return "meet";
    if (host === "telemost.yandex.ru" || host === "telemost.360.yandex.ru") return "telemost";
    if (host === "discord.com" || host === "ptb.discord.com" || host === "canary.discord.com") return "discord";
    if (host === "zoom.us" || host.endsWith(".zoom.us")) return "zoom";
    return null;
  }
  var SESSION_ID_RE = /^[a-z][a-z0-9]*-[0-9]{8}T[0-9]{6}-[a-z2-7]{4}$/;
  var STREAM_RE = /^[a-z][a-z0-9_]{0,31}$/;
  var isObj = (v) => typeof v === "object" && v !== null && !Array.isArray(v);
  var isStr = (v) => typeof v === "string";
  var isMillis = (v) => typeof v === "number" && Number.isFinite(v) && v >= 0;
  var isStream = (v) => isStr(v) && STREAM_RE.test(v);
  var optional = (v, check) => v === void 0 || v === null || check(v);
  var isLag = (v) => typeof v === "number" && Number.isFinite(v) && v >= 0 && v <= 1e4;
  var isMixedSpec = (v) => isObj(v) && (v.signal === "multi" || v.signal === "single") && isLag(v.on_lag_ms) && isLag(v.off_lag_ms);
  var isStrList = (v) => Array.isArray(v) && v.every(isStr);
  var RULES = {
    session_start: (e) => {
      if (typeof e.protocol !== "number" || !Number.isInteger(e.protocol)) return "protocol must be an integer";
      if (e.protocol !== PROTOCOL_VERSION) return `protocol ${e.protocol} is not ${PROTOCOL_VERSION}`;
      if (!isStr(e.session) || !SESSION_ID_RE.test(e.session)) return "bad session id";
      for (const key of ["platform", "meeting_code", "title", "url", "ext_version", "browser"]) {
        if (!isStr(e[key])) return `${key} must be a string`;
      }
      if (e.recording_role != null || e.recording_attempt != null) {
        if (e.recording_role !== "personal" && e.recording_role !== "guest") return "bad recording role";
        if (!isStr(e.recording_attempt) || !/^[a-f0-9]{32}$/.test(e.recording_attempt)) return "bad recording attempt";
      }
      return isMillis(e.started_at) ? null : "started_at must be epoch ms";
    },
    stream_added: (e) => {
      if (!isMillis(e.t)) return "t must be epoch ms";
      if (!isStream(e.stream)) return "bad stream name";
      if (e.kind !== "lane" && e.kind !== "participant" && e.kind !== "mic") return "kind must be lane, participant or mic";
      if (!optional(e.participant, isStr)) return "participant must be a string";
      if (!optional(e.mixed, isMixedSpec)) return "mixed needs signal multi|single and on_lag_ms, off_lag_ms within 0..10000";
      if (e.mixed != null && e.kind !== "lane") return "mixed is only for lanes";
      return isMillis(e.recorder_start) ? null : "recorder_start must be epoch ms";
    },
    stream_removed: (e) => !isMillis(e.t) ? "t must be epoch ms" : isStream(e.stream) ? null : "bad stream name",
    activity: (e) => {
      if (!isMillis(e.t)) return "t must be epoch ms";
      const ok = Array.isArray(e.changes) && e.changes.every((c) => isObj(c) && isStream(c.stream) && isStrList(c.sources));
      return ok ? null : "bad changes";
    },
    directory: (e) => {
      if (!isMillis(e.t)) return "t must be epoch ms";
      const ok = Array.isArray(e.entries) && e.entries.every(
        (x) => isObj(x) && isStr(x.participant) && optional(x.name, isStr) && optional(x.is_self, (v) => typeof v === "boolean") && optional(x.sources, isStrList)
      );
      return ok ? null : "bad entries";
    },
    title: (e) => {
      if (!isMillis(e.t)) return "t must be epoch ms";
      if (!isStr(e.title)) return "title must be a string";
      return optional(e.meeting_code, isStr) ? null : "meeting_code must be a string";
    },
    raw: (e) => !isMillis(e.t) ? "t must be epoch ms" : isStr(e.kind) && "data" in e ? null : "raw needs kind and data",
    consent: (e) => {
      if (!isMillis(e.t)) return "t must be epoch ms";
      if (!isStr(e.mode)) return "mode must be a string";
      if (e.decision !== "yes" && e.decision !== "no" && e.decision !== "timeout") return "bad decision";
      return isMillis(e.buffered_from) ? null : "buffered_from must be epoch ms";
    },
    session_end: (e) => {
      if (!isMillis(e.t)) return "t must be epoch ms";
      const reasons = ["left", "page_closed", "no_media", "user_stop"];
      return isStr(e.reason) && reasons.includes(e.reason) ? null : "bad reason";
    }
  };
  function validateEvent(event) {
    if (!isObj(event)) return "event must be an object";
    if (!isStr(event.type)) return "event needs a type";
    const rule = Object.hasOwn(RULES, event.type) ? RULES[event.type] : void 0;
    return rule ? rule(event) : null;
  }

  // src/shared/build.ts
  var DEV_BUILD = "dev";
  var BUILD_ID = true ? "firefox-0944e75de43b" : DEV_BUILD;

  // src/shared/browser.ts
  function browserOf(userAgent) {
    for (const [pattern, name] of [[/Firefox\/(\d+)/, "firefox"], [/Edg\/(\d+)/, "edge"], [/Chrome\/(\d+)/, "chrome"]]) {
      const match = pattern.exec(userAgent);
      if (match) return `${name}/${match[1]}`;
    }
    return "unknown";
  }

  // src/background/api.ts
  function ownIdentity() {
    if (BUILD_ID === DEV_BUILD) return null;
    const agent = globalThis.navigator?.userAgent;
    return { build: BUILD_ID, browser: browserOf(typeof agent === "string" ? agent : "") };
  }
  var DaemonError = class extends Error {
    kind;
    status;
    update;
    daemonProtocol;
    constructor(kind, message, status, extra = {}) {
      super(message);
      this.name = "DaemonError";
      this.kind = kind;
      this.status = status;
      this.update = extra.update;
      this.daemonProtocol = extra.daemonProtocol;
    }
  };
  function stateFromError(error) {
    if (!(error instanceof DaemonError)) return { kind: "unreachable" };
    switch (error.kind) {
      case "unauthorized":
        return { kind: "unpaired" };
      case "protocol":
        return { kind: "protocol", update: error.update ?? "extension", daemon: error.daemonProtocol };
      case "forbidden":
        return { kind: "forbidden" };
      case "server":
      case "locked":
      case "rejected":
        return { kind: "error", status: error.status ?? 0 };
      case "unreachable":
        return { kind: "unreachable" };
    }
  }
  function stateFromHealth(health, ours = PROTOCOL_VERSION) {
    if (health.protocol === ours) return { kind: "ok", version: health.version };
    return { kind: "protocol", update: health.protocol > ours ? "extension" : "daemon", daemon: health.protocol };
  }
  var REQUEST_TIMEOUT_MS = 3e4;
  var DaemonClient = class {
    constructor(baseUrl, token, fetchImpl = (input, init) => fetch(input, init), identity = ownIdentity()) {
      this.token = token;
      this.fetchImpl = fetchImpl;
      this.identity = identity;
      this.base = baseUrl.replace(/\/+$/, "");
    }
    token;
    fetchImpl;
    identity;
    base;
    health() {
      return this.json("GET", "/v1/health", { auth: false });
    }
    /** The settings page's URL with a short-lived (1 h) page token minted for it: the extension's own
     *  token must never end up in a URL (browser history, sync). `section` opens that section. */
    async settingsPageUrl(section) {
      const { token } = await this.json("POST", "/v1/ui-token");
      const at = section ? `&section=${encodeURIComponent(section)}` : "";
      return `${this.base}/ui/#token=${encodeURIComponent(token)}${at}`;
    }
    async pair(code) {
      const body = await this.json("POST", "/v1/pair", { auth: false, body: { code } });
      return body.token;
    }
    /** The query naming this build and browser is additive: a daemon that predates it ignores it. */
    extensionConfig() {
      const id = this.identity;
      const query = id ? `?build=${encodeURIComponent(id.build)}&browser=${encodeURIComponent(id.browser)}&recording_chooser=1` : "?recording_chooser=1";
      return this.json("GET", `/v1/extension-config${query}`);
    }
    guestStatus(url) {
      return this.json("GET", `/v1/recorder?url=${encodeURIComponent(url)}`);
    }
    guestCommand(url, start) {
      return this.json(start ? "POST" : "DELETE", "/v1/recorder", { body: { url, role: "guest" } });
    }
    personalStart(url, session, title) {
      return this.json("POST", "/v1/recorder", { body: { url, session, title, role: "personal" } });
    }
    /** `batchId` makes a retry after a lost answer a no-op on the daemon. */
    async postEvents(sid, events, batchId) {
      const query = batchId ? `?batch=${encodeURIComponent(batchId)}` : "";
      const { status } = await this.send("POST", `/v1/sessions/${encodeURIComponent(sid)}/events${query}`, {
        body: events,
        acceptConflict: true
      });
      return status === 409 ? "unknown_session" : "stored";
    }
    async putChunk(sid, stream, seq, t2, bytes) {
      const path = `/v1/sessions/${encodeURIComponent(sid)}/streams/${encodeURIComponent(stream)}/chunks/${seq}?t=${Math.round(t2)}`;
      const { status, response } = await this.send("PUT", path, {
        rawBody: bytes,
        contentType: "audio/webm",
        acceptConflict: true
      });
      if (status === 409) return "unknown_session";
      const body = await response.json().catch(() => ({}));
      return body.duplicate === true ? "duplicate" : "stored";
    }
    settings() {
      return this.json("GET", "/v1/settings");
    }
    /** `settings` is the plain settings object, without the read-only keys. */
    putSettings(settings) {
      return this.json("PUT", "/v1/settings", { body: settings });
    }
    sessions(limit = 5) {
      return this.json("GET", `/v1/sessions?limit=${limit}`);
    }
    // ---- plumbing ------------------------------------------------------------------------
    async json(method, path, opts = {}) {
      const { response } = await this.send(method, path, opts);
      try {
        return await response.json();
      } catch {
        throw new DaemonError("server", "daemon answered with something that is not JSON", response.status);
      }
    }
    async send(method, path, opts) {
      const headers = {};
      if (opts.auth !== false) {
        if (!this.token) throw new DaemonError("unauthorized", "not paired", 401);
        headers.Authorization = `Bearer ${this.token}`;
      }
      let body = opts.rawBody;
      if (opts.body !== void 0) {
        body = JSON.stringify(opts.body);
        headers["Content-Type"] = "application/json";
      }
      if (opts.contentType) headers["Content-Type"] = opts.contentType;
      let response;
      try {
        response = await this.fetchImpl(`${this.base}${path}`, {
          method,
          headers,
          body,
          signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS)
        });
      } catch (error) {
        throw new DaemonError("unreachable", error instanceof Error ? error.message : "network error");
      }
      if (response.ok) return { status: response.status, response };
      if (response.status === 409 && opts.acceptConflict) return { status: 409, response };
      throw await errorFrom(response);
    }
  };
  async function errorFrom(response) {
    const { status } = response;
    const body = await response.json().catch(() => ({}));
    const text = typeof body.error === "string" ? body.error : `HTTP ${status}`;
    if (status === 401) return new DaemonError("unauthorized", text, status);
    if (status === 403) return new DaemonError("forbidden", text, status);
    if (status === 426) {
      return new DaemonError("protocol", text, status, {
        update: body.update === "daemon" ? "daemon" : "extension",
        daemonProtocol: typeof body.daemon === "number" ? body.daemon : void 0
      });
    }
    if (status === 429) return new DaemonError("locked", text, status);
    if (status >= 500) return new DaemonError("server", text, status);
    return new DaemonError("rejected", text, status);
  }

  // src/shared/lang.ts
  function pickLang(tag) {
    return tag?.toLowerCase().startsWith("ru") ? "ru" : "en";
  }

  // src/popup/i18n.ts
  var en = {
    recorder_choice: "Choose how to record",
    recorder_guest: "Invite a visible recorder",
    recorder_personal: "Record from my tab",
    recorder_notice: "Tell everyone in the call that pleed will record audio for a transcript. Then confirm to start.",
    recorder_invite: "Invite recorder",
    recorder_confirm: "I\u2019ve told the participants. Start recording",
    recorder_joining: "Opening the recorder",
    recorder_waiting: "Waiting for admission",
    recorder_recording: "Recorder is recording",
    recorder_saving: "Saving the recording",
    recorder_stopped: "Recorder stopped",
    recorder_failed: "Recorder stopped with an error",
    recorder_error_busy: "This room already has a recording, or the recorder is in another room.",
    recorder_error_unavailable: "The recording mode is unavailable. Join the call or check the recording settings.",
    recorder_error_chrome_unavailable: "Could not start the bundled recorder in Google Chrome on Windows.",
    recorder_error_device_restriction: "Could not verify that all recording participant devices were off.",
    recorder_error_identity_unverified: "Could not verify the guest form, room or recorder\u2019s display name.",
    recorder_error_admission_denied: "The recorder was denied admission.",
    recorder_error_admission_timeout: "The recorder was not admitted in time.",
    recorder_error_room_unavailable: "The recorder could not reach the Telemost guest call.",
    recorder_error_left_room: "The recorder lost its connection to the room.",
    recorder_error_interrupted: "The daemon restarted. Review any saved portion in recent calls.",
    recorder_error_incomplete: "Some of the recording could not be saved. Check recent calls.",
    recorder_error_excluded: "This meeting is on your exclude list.",
    recorder_error_invalid_room: "Open a supported Telemost room link.",
    state_ok: "Daemon connected (v{version})",
    state_unpaired: "Not paired: enter the code from \xABpleed pair\xBB",
    state_unreachable: "Daemon not reachable: is it running? Recording is kept in the extension until it is back",
    state_forbidden: "The daemon refused this extension (wrong origin)",
    state_error: "The daemon answered with an error (HTTP {status})",
    protocol_extension: "The daemon speaks protocol {daemon}, this extension {extension}: update the extension.",
    protocol_daemon: "The daemon speaks protocol {daemon}, this extension {extension}: update the daemon.",
    badge_recording: "pleed: recording this call",
    badge_consent: "pleed: waiting for your consent to record",
    badge_disabled: "pleed: switched off for all platforms",
    badge_idle: "pleed: ready",
    badge_permissions: "pleed: not allowed on some call sites: open the popup and press Allow",
    badge_lost_audio: "pleed: audio was lost: the extension's buffer is full (is the daemon running?) or the daemon refused a recording",
    hero_recording: "Recording",
    hero_consent: "Waiting for consent",
    hero_ready: "Ready",
    hero_offline: "Daemon offline",
    hero_pair: "Pair this browser",
    hero_attention: "Needs attention",
    sub_untitled: "Untitled call",
    sub_consent: "Answer on the call page, or start recording from here.",
    sub_buffering: "Getting ready: nothing is saved yet.",
    sub_idle: "This call is not being recorded.",
    sub_no_call: "Open a call in Google Meet, Telemost, Discord or Zoom to record it.",
    sub_disabled: "Recording is switched off for {platform}.",
    sub_excluded: "This meeting is on your exclude list.",
    sub_offline: "pleed is not running on this computer. Calls you record meanwhile are kept in the browser until it is back.",
    fix_start: "Start it in a terminal",
    fix_setup: "Not set up yet",
    fix_guide: "Setup guide",
    notice_zoom_blocked: "This Zoom meeting blocks recording tools in the browser, so pleed cannot record it.",
    notice_discord_dropped: "Discord disconnected this tab from the call (code {code}). If this account is also in a call in the Discord app or another tab, Discord moves the call there: leave it there to record here.",
    sub_pair: "Enter the 6-digit code that pleed shows.",
    sub_pair_again: "pleed no longer accepts this browser. The recording goes on in the browser: pair again with a new code from \xABpleed pair\xBB.",
    versions_line: "Daemon {daemon} \xB7 extension {extension}",
    version_title: "Extension version",
    error_generic: "Something went wrong: {reason}",
    settings_open_failed: "Could not open the settings: {reason}",
    note_lost_audio: "Some audio was lost: the browser's buffer filled up while pleed was away.",
    note_daemon_older: "This extension ({extension}) is newer than the pleed program ({daemon}): the browser updated it from its store. Update the program with uv tool upgrade pleed, then run pleed setup.",
    note_build_stale: "This browser runs a different pleed extension build than the one installed, so calls may not be recorded. Reload the extension (the browser's Extensions page \u2192 pleed \u2192 Reload), then reload the call tab.",
    perms_title: "Allow pleed on call sites",
    perms_body: "The browser has not given pleed access to: {list}. Until it does, calls there cannot be recorded.",
    perms_daemon: "the pleed app on this computer",
    perms_allow: "Allow",
    perms_reload: "Reload open call tabs to start recording",
    perms_dismiss: "Dismiss",
    perms_failed: "Could not ask the browser: {reason}",
    sub_no_access: "pleed is not allowed on {platform} yet: press Allow above.",
    sub_no_access_unknown: "If this tab is a call, pleed may not be allowed on its site yet: press Allow above.",
    pair_label: "Pairing code",
    pair_digit: "{label}, digit {n} of 6",
    pair_help: "How do I get a code?",
    pair_checking: "Checking the code\u2026",
    pair_invalid: "That code is wrong or expired.",
    pair_locked: "Too many wrong codes. Wait a few minutes and try again.",
    pair_offline: "pleed is not answering. Is it running?",
    pair_failed: "Pairing failed: {reason}",
    unpair_button: "Unpair",
    record_button: "Record this call",
    stop_button: "Stop recording",
    platforms_title: "Record on",
    platform_meet: "Google Meet",
    platform_telemost: "Yandex Telemost",
    platform_discord: "Discord",
    platform_zoom: "Zoom",
    settings_failed: "Could not change the setting: {reason}",
    sessions_title: "Recent calls",
    sessions_none: "No calls yet. Join a call in Google Meet, Telemost, Discord or Zoom and it shows up here.",
    sessions_failed: "Could not load the recent calls.",
    session_untitled: "Untitled call",
    session_minutes: "{n} min",
    session_state_recording: "recording",
    session_state_ended: "ended",
    session_state_queued: "waiting for transcription",
    session_state_processing: "transcribing",
    session_state_done: "done",
    session_state_failed: "failed",
    session_flag_lost_audio: "audio lost",
    session_flag_incomplete: "incomplete",
    session_flag_excluded: "excluded",
    settings_button: "Settings",
    help_button: "Help",
    copy: "Copy",
    copied: "Copied"
  };
  var ru = {
    recorder_choice: "\u0412\u044B\u0431\u0435\u0440\u0438\u0442\u0435 \u0441\u043F\u043E\u0441\u043E\u0431 \u0437\u0430\u043F\u0438\u0441\u0438",
    recorder_guest: "\u041F\u0440\u0438\u0433\u043B\u0430\u0441\u0438\u0442\u044C \u0432\u0438\u0434\u0438\u043C\u043E\u0433\u043E \u043F\u0440\u043E\u0442\u043E\u043A\u043E\u043B\u0438\u0441\u0442\u0430",
    recorder_personal: "\u0417\u0430\u043F\u0438\u0441\u0430\u0442\u044C \u0438\u0437 \u043C\u043E\u0435\u0439 \u0432\u043A\u043B\u0430\u0434\u043A\u0438",
    recorder_notice: "\u041F\u0440\u0435\u0434\u0443\u043F\u0440\u0435\u0434\u0438\u0442\u0435 \u0443\u0447\u0430\u0441\u0442\u043D\u0438\u043A\u043E\u0432, \u0447\u0442\u043E pleed \u0437\u0430\u043F\u0438\u0448\u0435\u0442 \u0437\u0432\u0443\u043A \u0434\u043B\u044F \u0441\u0442\u0435\u043D\u043E\u0433\u0440\u0430\u043C\u043C\u044B. \u0417\u0430\u0442\u0435\u043C \u043F\u043E\u0434\u0442\u0432\u0435\u0440\u0434\u0438\u0442\u0435 \u043D\u0430\u0447\u0430\u043B\u043E \u0437\u0430\u043F\u0438\u0441\u0438.",
    recorder_invite: "\u041F\u0440\u0438\u0433\u043B\u0430\u0441\u0438\u0442\u044C \u043F\u0440\u043E\u0442\u043E\u043A\u043E\u043B\u0438\u0441\u0442\u0430",
    recorder_confirm: "\u0423\u0447\u0430\u0441\u0442\u043D\u0438\u043A\u0438 \u043F\u0440\u0435\u0434\u0443\u043F\u0440\u0435\u0436\u0434\u0435\u043D\u044B. \u041D\u0430\u0447\u0430\u0442\u044C \u0437\u0430\u043F\u0438\u0441\u044C",
    recorder_joining: "\u0417\u0430\u043F\u0443\u0441\u043A\u0430\u0435\u0442\u0441\u044F \u043F\u0440\u043E\u0442\u043E\u043A\u043E\u043B\u0438\u0441\u0442",
    recorder_waiting: "\u041E\u0436\u0438\u0434\u0430\u0435\u0442 \u0434\u043E\u043F\u0443\u0441\u043A\u0430",
    recorder_recording: "\u041F\u0440\u043E\u0442\u043E\u043A\u043E\u043B\u0438\u0441\u0442 \u0437\u0430\u043F\u0438\u0441\u044B\u0432\u0430\u0435\u0442",
    recorder_saving: "\u0417\u0430\u043F\u0438\u0441\u044C \u0441\u043E\u0445\u0440\u0430\u043D\u044F\u0435\u0442\u0441\u044F",
    recorder_stopped: "\u041F\u0440\u043E\u0442\u043E\u043A\u043E\u043B\u0438\u0441\u0442 \u043E\u0441\u0442\u0430\u043D\u043E\u0432\u043B\u0435\u043D",
    recorder_failed: "\u041F\u0440\u043E\u0442\u043E\u043A\u043E\u043B\u0438\u0441\u0442 \u043E\u0441\u0442\u0430\u043D\u043E\u0432\u043B\u0435\u043D \u0438\u0437-\u0437\u0430 \u043E\u0448\u0438\u0431\u043A\u0438",
    recorder_error_busy: "\u0412 \u044D\u0442\u043E\u0439 \u043A\u043E\u043C\u043D\u0430\u0442\u0435 \u0443\u0436\u0435 \u0438\u0434\u0451\u0442 \u0437\u0430\u043F\u0438\u0441\u044C \u0438\u043B\u0438 \u043F\u0440\u043E\u0442\u043E\u043A\u043E\u043B\u0438\u0441\u0442 \u0437\u0430\u043D\u044F\u0442 \u0432 \u0434\u0440\u0443\u0433\u043E\u0439 \u043A\u043E\u043C\u043D\u0430\u0442\u0435.",
    recorder_error_unavailable: "\u0420\u0435\u0436\u0438\u043C \u0437\u0430\u043F\u0438\u0441\u0438 \u043D\u0435\u0434\u043E\u0441\u0442\u0443\u043F\u0435\u043D. \u0412\u043E\u0439\u0434\u0438\u0442\u0435 \u0432\u043E \u0432\u0441\u0442\u0440\u0435\u0447\u0443 \u0438\u043B\u0438 \u043F\u0440\u043E\u0432\u0435\u0440\u044C\u0442\u0435 \u043D\u0430\u0441\u0442\u0440\u043E\u0439\u043A\u0438 \u0437\u0430\u043F\u0438\u0441\u0438.",
    recorder_error_chrome_unavailable: "\u041D\u0435 \u0443\u0434\u0430\u043B\u043E\u0441\u044C \u0437\u0430\u043F\u0443\u0441\u0442\u0438\u0442\u044C \u0432\u0441\u0442\u0440\u043E\u0435\u043D\u043D\u043E\u0433\u043E \u043F\u0440\u043E\u0442\u043E\u043A\u043E\u043B\u0438\u0441\u0442\u0430 \u0432 Google Chrome \u043D\u0430 Windows.",
    recorder_error_device_restriction: "\u041D\u0435 \u0443\u0434\u0430\u043B\u043E\u0441\u044C \u043F\u043E\u0434\u0442\u0432\u0435\u0440\u0434\u0438\u0442\u044C, \u0447\u0442\u043E \u043C\u0438\u043A\u0440\u043E\u0444\u043E\u043D, \u043A\u0430\u043C\u0435\u0440\u0430 \u0438 \u0432\u044B\u0432\u043E\u0434 \u0437\u0432\u0443\u043A\u0430 \u043F\u0440\u043E\u0442\u043E\u043A\u043E\u043B\u0438\u0441\u0442\u0430 \u043E\u0442\u043A\u043B\u044E\u0447\u0435\u043D\u044B.",
    recorder_error_identity_unverified: "\u041D\u0435 \u0443\u0434\u0430\u043B\u043E\u0441\u044C \u043F\u0440\u043E\u0432\u0435\u0440\u0438\u0442\u044C \u0433\u043E\u0441\u0442\u0435\u0432\u0443\u044E \u0444\u043E\u0440\u043C\u0443, \u043A\u043E\u043C\u043D\u0430\u0442\u0443 \u0438\u043B\u0438 \u0438\u043C\u044F \u043F\u0440\u043E\u0442\u043E\u043A\u043E\u043B\u0438\u0441\u0442\u0430.",
    recorder_error_admission_denied: "\u041F\u0440\u043E\u0442\u043E\u043A\u043E\u043B\u0438\u0441\u0442\u0430 \u043D\u0435 \u0434\u043E\u043F\u0443\u0441\u0442\u0438\u043B\u0438 \u0432\u043E \u0432\u0441\u0442\u0440\u0435\u0447\u0443.",
    recorder_error_admission_timeout: "\u0412\u0440\u0435\u043C\u044F \u043E\u0436\u0438\u0434\u0430\u043D\u0438\u044F \u0434\u043E\u043F\u0443\u0441\u043A\u0430 \u0438\u0441\u0442\u0435\u043A\u043B\u043E.",
    recorder_error_room_unavailable: "\u041F\u0440\u043E\u0442\u043E\u043A\u043E\u043B\u0438\u0441\u0442 \u043D\u0435 \u0441\u043C\u043E\u0433 \u043F\u043E\u0434\u043A\u043B\u044E\u0447\u0438\u0442\u044C\u0441\u044F \u043A \u0433\u043E\u0441\u0442\u0435\u0432\u043E\u0439 \u0432\u0441\u0442\u0440\u0435\u0447\u0435 \u0422\u0435\u043B\u0435\u043C\u043E\u0441\u0442\u0430.",
    recorder_error_left_room: "\u041F\u0440\u043E\u0442\u043E\u043A\u043E\u043B\u0438\u0441\u0442 \u043F\u043E\u0442\u0435\u0440\u044F\u043B \u043F\u043E\u0434\u043A\u043B\u044E\u0447\u0435\u043D\u0438\u0435 \u043A \u043A\u043E\u043C\u043D\u0430\u0442\u0435.",
    recorder_error_interrupted: "\u0424\u043E\u043D\u043E\u0432\u0430\u044F \u043F\u0440\u043E\u0433\u0440\u0430\u043C\u043C\u0430 \u043F\u0435\u0440\u0435\u0437\u0430\u043F\u0443\u0441\u0442\u0438\u043B\u0430\u0441\u044C. \u0421\u043E\u0445\u0440\u0430\u043D\u0451\u043D\u043D\u0430\u044F \u0447\u0430\u0441\u0442\u044C \u0437\u0430\u043F\u0438\u0441\u0438 \u0434\u043E\u0441\u0442\u0443\u043F\u043D\u0430 \u0432 \u043D\u0435\u0434\u0430\u0432\u043D\u0438\u0445 \u0432\u0441\u0442\u0440\u0435\u0447\u0430\u0445.",
    recorder_error_incomplete: "\u0427\u0430\u0441\u0442\u044C \u0437\u0430\u043F\u0438\u0441\u0438 \u043C\u043E\u0433\u043B\u0430 \u043D\u0435 \u0441\u043E\u0445\u0440\u0430\u043D\u0438\u0442\u044C\u0441\u044F. \u041F\u0440\u043E\u0432\u0435\u0440\u044C\u0442\u0435 \u043D\u0435\u0434\u0430\u0432\u043D\u0438\u0435 \u0432\u0441\u0442\u0440\u0435\u0447\u0438.",
    recorder_error_excluded: "\u042D\u0442\u0430 \u0432\u0441\u0442\u0440\u0435\u0447\u0430 \u0432 \u0441\u043F\u0438\u0441\u043A\u0435 \u0438\u0441\u043A\u043B\u044E\u0447\u0435\u043D\u0438\u0439.",
    recorder_error_invalid_room: "\u041E\u0442\u043A\u0440\u043E\u0439\u0442\u0435 \u0441\u0441\u044B\u043B\u043A\u0443 \u043D\u0430 \u043F\u043E\u0434\u0434\u0435\u0440\u0436\u0438\u0432\u0430\u0435\u043C\u0443\u044E \u043A\u043E\u043C\u043D\u0430\u0442\u0443 \u0422\u0435\u043B\u0435\u043C\u043E\u0441\u0442\u0430.",
    state_ok: "\u0424\u043E\u043D\u043E\u0432\u0430\u044F \u043F\u0440\u043E\u0433\u0440\u0430\u043C\u043C\u0430 pleed \u043F\u043E\u0434\u043A\u043B\u044E\u0447\u0435\u043D\u0430 (v{version})",
    state_unpaired: "\u0411\u0440\u0430\u0443\u0437\u0435\u0440 \u043D\u0435 \u043F\u043E\u0434\u043A\u043B\u044E\u0447\u0451\u043D: \u0432\u0432\u0435\u0434\u0438\u0442\u0435 \u043A\u043E\u0434 \u043F\u043E\u0434\u043A\u043B\u044E\u0447\u0435\u043D\u0438\u044F \u0438\u0437 \xABpleed pair\xBB",
    state_unreachable: "\u0424\u043E\u043D\u043E\u0432\u0430\u044F \u043F\u0440\u043E\u0433\u0440\u0430\u043C\u043C\u0430 pleed \u043D\u0435 \u043E\u0442\u0432\u0435\u0447\u0430\u0435\u0442: \u043E\u043D\u0430 \u0437\u0430\u043F\u0443\u0449\u0435\u043D\u0430? \u0417\u0430\u043F\u0438\u0441\u044C \u0445\u0440\u0430\u043D\u0438\u0442\u0441\u044F \u0432 \u0440\u0430\u0441\u0448\u0438\u0440\u0435\u043D\u0438\u0438, \u043F\u043E\u043A\u0430 \u043F\u0440\u043E\u0433\u0440\u0430\u043C\u043C\u0430 \u043D\u0435 \u0432\u0435\u0440\u043D\u0451\u0442\u0441\u044F",
    state_forbidden: "\u0424\u043E\u043D\u043E\u0432\u0430\u044F \u043F\u0440\u043E\u0433\u0440\u0430\u043C\u043C\u0430 pleed \u043E\u0442\u043A\u043B\u043E\u043D\u0438\u043B\u0430 \u044D\u0442\u043E \u0440\u0430\u0441\u0448\u0438\u0440\u0435\u043D\u0438\u0435 (\u043D\u0435\u0432\u0435\u0440\u043D\u044B\u0439 \u0438\u0441\u0442\u043E\u0447\u043D\u0438\u043A \u0437\u0430\u043F\u0440\u043E\u0441\u0430)",
    state_error: "\u0424\u043E\u043D\u043E\u0432\u0430\u044F \u043F\u0440\u043E\u0433\u0440\u0430\u043C\u043C\u0430 pleed \u043E\u0442\u0432\u0435\u0442\u0438\u043B\u0430 \u043E\u0448\u0438\u0431\u043A\u043E\u0439 (HTTP {status})",
    protocol_extension: "\u0424\u043E\u043D\u043E\u0432\u0430\u044F \u043F\u0440\u043E\u0433\u0440\u0430\u043C\u043C\u0430 pleed \u0433\u043E\u0432\u043E\u0440\u0438\u0442 \u043D\u0430 \u043F\u0440\u043E\u0442\u043E\u043A\u043E\u043B\u0435 {daemon}, \u0440\u0430\u0441\u0448\u0438\u0440\u0435\u043D\u0438\u0435 \u043D\u0430 {extension}: \u043E\u0431\u043D\u043E\u0432\u0438\u0442\u0435 \u0440\u0430\u0441\u0448\u0438\u0440\u0435\u043D\u0438\u0435.",
    protocol_daemon: "\u0424\u043E\u043D\u043E\u0432\u0430\u044F \u043F\u0440\u043E\u0433\u0440\u0430\u043C\u043C\u0430 pleed \u0433\u043E\u0432\u043E\u0440\u0438\u0442 \u043D\u0430 \u043F\u0440\u043E\u0442\u043E\u043A\u043E\u043B\u0435 {daemon}, \u0440\u0430\u0441\u0448\u0438\u0440\u0435\u043D\u0438\u0435 \u043D\u0430 {extension}: \u043E\u0431\u043D\u043E\u0432\u0438\u0442\u0435 \u0444\u043E\u043D\u043E\u0432\u0443\u044E \u043F\u0440\u043E\u0433\u0440\u0430\u043C\u043C\u0443 pleed.",
    badge_recording: "pleed: \u0438\u0434\u0451\u0442 \u0437\u0430\u043F\u0438\u0441\u044C \u044D\u0442\u043E\u0433\u043E \u0441\u043E\u0437\u0432\u043E\u043D\u0430",
    badge_consent: "pleed: \u0436\u0434\u0451\u0442 \u0432\u0430\u0448\u0435\u0433\u043E \u0441\u043E\u0433\u043B\u0430\u0441\u0438\u044F \u043D\u0430 \u0437\u0430\u043F\u0438\u0441\u044C",
    badge_disabled: "pleed: \u0432\u044B\u043A\u043B\u044E\u0447\u0435\u043D\u043E \u0434\u043B\u044F \u0432\u0441\u0435\u0445 \u043F\u043B\u0430\u0442\u0444\u043E\u0440\u043C",
    badge_idle: "pleed: \u0433\u043E\u0442\u043E\u0432\u043E",
    badge_permissions: "pleed: \u043D\u0435\u0442 \u0434\u043E\u0441\u0442\u0443\u043F\u0430 \u043A \u043D\u0435\u043A\u043E\u0442\u043E\u0440\u044B\u043C \u0441\u0430\u0439\u0442\u0430\u043C \u0437\u0432\u043E\u043D\u043A\u043E\u0432: \u043E\u0442\u043A\u0440\u043E\u0439\u0442\u0435 \u043E\u043A\u043D\u043E \u0440\u0430\u0441\u0448\u0438\u0440\u0435\u043D\u0438\u044F \u0438 \u043D\u0430\u0436\u043C\u0438\u0442\u0435 \xAB\u0420\u0430\u0437\u0440\u0435\u0448\u0438\u0442\u044C\xBB",
    badge_lost_audio: "pleed: \u0437\u0432\u0443\u043A \u043F\u043E\u0442\u0435\u0440\u044F\u043D: \u0431\u0443\u0444\u0435\u0440 \u0440\u0430\u0441\u0448\u0438\u0440\u0435\u043D\u0438\u044F \u0437\u0430\u043F\u043E\u043B\u043D\u0435\u043D (\u0444\u043E\u043D\u043E\u0432\u0430\u044F \u043F\u0440\u043E\u0433\u0440\u0430\u043C\u043C\u0430 pleed \u0437\u0430\u043F\u0443\u0449\u0435\u043D\u0430?) \u0438\u043B\u0438 \u043F\u0440\u043E\u0433\u0440\u0430\u043C\u043C\u0430 \u043E\u0442\u043A\u0430\u0437\u0430\u043B\u0430\u0441\u044C \u043F\u0440\u0438\u043D\u044F\u0442\u044C \u0437\u0430\u043F\u0438\u0441\u044C",
    hero_recording: "\u0418\u0434\u0451\u0442 \u0437\u0430\u043F\u0438\u0441\u044C",
    hero_consent: "\u0416\u0434\u0451\u0442 \u0441\u043E\u0433\u043B\u0430\u0441\u0438\u044F",
    hero_ready: "\u0413\u043E\u0442\u043E\u0432\u043E \u043A \u0437\u0430\u043F\u0438\u0441\u0438",
    hero_offline: "\u0424\u043E\u043D\u043E\u0432\u0430\u044F \u043F\u0440\u043E\u0433\u0440\u0430\u043C\u043C\u0430 pleed \u043D\u0435 \u0437\u0430\u043F\u0443\u0449\u0435\u043D\u0430",
    hero_pair: "\u041F\u043E\u0434\u043A\u043B\u044E\u0447\u0438\u0442\u0435 \u0431\u0440\u0430\u0443\u0437\u0435\u0440 \u043A pleed",
    hero_attention: "\u041D\u0443\u0436\u043D\u043E \u0432\u0430\u0448\u0435 \u0432\u043D\u0438\u043C\u0430\u043D\u0438\u0435",
    sub_untitled: "\u0421\u043E\u0437\u0432\u043E\u043D \u0431\u0435\u0437 \u043D\u0430\u0437\u0432\u0430\u043D\u0438\u044F",
    sub_consent: "\u041E\u0442\u0432\u0435\u0442\u044C\u0442\u0435 \u043D\u0430 \u0441\u0442\u0440\u0430\u043D\u0438\u0446\u0435 \u0441\u043E\u0437\u0432\u043E\u043D\u0430 \u0438\u043B\u0438 \u043D\u0430\u0447\u043D\u0438\u0442\u0435 \u0437\u0430\u043F\u0438\u0441\u044C \u043E\u0442\u0441\u044E\u0434\u0430.",
    sub_buffering: "\u0413\u043E\u0442\u043E\u0432\u0438\u0442\u0441\u044F: \u043F\u043E\u043A\u0430 \u043D\u0438\u0447\u0435\u0433\u043E \u043D\u0435 \u0441\u043E\u0445\u0440\u0430\u043D\u044F\u0435\u0442\u0441\u044F.",
    sub_idle: "\u042D\u0442\u043E\u0442 \u0441\u043E\u0437\u0432\u043E\u043D \u043D\u0435 \u0437\u0430\u043F\u0438\u0441\u044B\u0432\u0430\u0435\u0442\u0441\u044F.",
    sub_no_call: "\u041E\u0442\u043A\u0440\u043E\u0439\u0442\u0435 \u0437\u0432\u043E\u043D\u043E\u043A \u0432 Google Meet, \u0422\u0435\u043B\u0435\u043C\u043E\u0441\u0442\u0435, Discord \u0438\u043B\u0438 Zoom, \u0447\u0442\u043E\u0431\u044B \u0437\u0430\u043F\u0438\u0441\u0430\u0442\u044C \u0435\u0433\u043E.",
    sub_disabled: "\u0417\u0430\u043F\u0438\u0441\u044C \u0434\u043B\u044F {platform} \u0432\u044B\u043A\u043B\u044E\u0447\u0435\u043D\u0430.",
    sub_excluded: "\u042D\u0442\u0430 \u0432\u0441\u0442\u0440\u0435\u0447\u0430 \u0432 \u0432\u0430\u0448\u0435\u043C \u0441\u043F\u0438\u0441\u043A\u0435 \u0438\u0441\u043A\u043B\u044E\u0447\u0435\u043D\u0438\u0439.",
    sub_offline: "pleed \u043D\u0435 \u0440\u0430\u0431\u043E\u0442\u0430\u0435\u0442 \u043D\u0430 \u044D\u0442\u043E\u043C \u043A\u043E\u043C\u043F\u044C\u044E\u0442\u0435\u0440\u0435. \u0421\u043E\u0437\u0432\u043E\u043D\u044B, \u0437\u0430\u043F\u0438\u0441\u0430\u043D\u043D\u044B\u0435 \u0437\u0430 \u044D\u0442\u043E \u0432\u0440\u0435\u043C\u044F, \u0445\u0440\u0430\u043D\u044F\u0442\u0441\u044F \u0432 \u0431\u0440\u0430\u0443\u0437\u0435\u0440\u0435, \u043F\u043E\u043A\u0430 \u043F\u0440\u043E\u0433\u0440\u0430\u043C\u043C\u0430 \u043D\u0435 \u0432\u0435\u0440\u043D\u0451\u0442\u0441\u044F.",
    fix_start: "\u0417\u0430\u043F\u0443\u0441\u0442\u0438\u0442\u0435 \u0435\u0451 \u0432 \u0442\u0435\u0440\u043C\u0438\u043D\u0430\u043B\u0435",
    fix_setup: "\u0415\u0449\u0451 \u043D\u0435 \u0443\u0441\u0442\u0430\u043D\u043E\u0432\u043B\u0435\u043D\u0430",
    fix_guide: "\u0418\u043D\u0441\u0442\u0440\u0443\u043A\u0446\u0438\u044F \u043F\u043E \u0443\u0441\u0442\u0430\u043D\u043E\u0432\u043A\u0435",
    notice_zoom_blocked: "\u042D\u0442\u0430 \u0432\u0441\u0442\u0440\u0435\u0447\u0430 Zoom \u0437\u0430\u043F\u0440\u0435\u0449\u0430\u0435\u0442 \u0438\u043D\u0441\u0442\u0440\u0443\u043C\u0435\u043D\u0442\u044B \u0437\u0430\u043F\u0438\u0441\u0438 \u0432 \u0431\u0440\u0430\u0443\u0437\u0435\u0440\u0435, pleed \u043D\u0435 \u043C\u043E\u0436\u0435\u0442 \u0435\u0451 \u0437\u0430\u043F\u0438\u0441\u0430\u0442\u044C.",
    notice_discord_dropped: "Discord \u043E\u0442\u043A\u043B\u044E\u0447\u0438\u043B \u044D\u0442\u0443 \u0432\u043A\u043B\u0430\u0434\u043A\u0443 \u043E\u0442 \u0437\u0432\u043E\u043D\u043A\u0430 (\u043A\u043E\u0434 {code}). \u0415\u0441\u043B\u0438 \u044D\u0442\u043E\u0442 \u0430\u043A\u043A\u0430\u0443\u043D\u0442 \u0435\u0449\u0451 \u0432 \u0437\u0432\u043E\u043D\u043A\u0435 \u0432 \u043F\u0440\u0438\u043B\u043E\u0436\u0435\u043D\u0438\u0438 Discord \u0438\u043B\u0438 \u0434\u0440\u0443\u0433\u043E\u0439 \u0432\u043A\u043B\u0430\u0434\u043A\u0435, Discord \u043F\u0435\u0440\u0435\u043D\u043E\u0441\u0438\u0442 \u0437\u0432\u043E\u043D\u043E\u043A \u0442\u0443\u0434\u0430: \u0432\u044B\u0439\u0434\u0438\u0442\u0435 \u0442\u0430\u043C, \u0447\u0442\u043E\u0431\u044B \u0437\u0430\u043F\u0438\u0441\u044B\u0432\u0430\u0442\u044C \u0437\u0434\u0435\u0441\u044C.",
    sub_pair: "\u0412\u0432\u0435\u0434\u0438\u0442\u0435 6-\u0437\u043D\u0430\u0447\u043D\u044B\u0439 \u043A\u043E\u0434, \u043A\u043E\u0442\u043E\u0440\u044B\u0439 \u043F\u043E\u043A\u0430\u0437\u044B\u0432\u0430\u0435\u0442 pleed.",
    sub_pair_again: "pleed \u0431\u043E\u043B\u044C\u0448\u0435 \u043D\u0435 \u043F\u0440\u0438\u043D\u0438\u043C\u0430\u0435\u0442 \u044D\u0442\u043E\u0442 \u0431\u0440\u0430\u0443\u0437\u0435\u0440. \u0417\u0430\u043F\u0438\u0441\u044C \u043F\u0440\u043E\u0434\u043E\u043B\u0436\u0430\u0435\u0442\u0441\u044F \u0432 \u0431\u0440\u0430\u0443\u0437\u0435\u0440\u0435: \u043F\u043E\u0434\u043A\u043B\u044E\u0447\u0438\u0442\u0435 \u0435\u0433\u043E \u0437\u0430\u043D\u043E\u0432\u043E \u043D\u043E\u0432\u044B\u043C \u043A\u043E\u0434\u043E\u043C \u043F\u043E\u0434\u043A\u043B\u044E\u0447\u0435\u043D\u0438\u044F \u0438\u0437 \xABpleed pair\xBB.",
    versions_line: "\u0424\u043E\u043D\u043E\u0432\u0430\u044F \u043F\u0440\u043E\u0433\u0440\u0430\u043C\u043C\u0430 {daemon} \xB7 \u0440\u0430\u0441\u0448\u0438\u0440\u0435\u043D\u0438\u0435 {extension}",
    version_title: "\u0412\u0435\u0440\u0441\u0438\u044F \u0440\u0430\u0441\u0448\u0438\u0440\u0435\u043D\u0438\u044F",
    error_generic: "\u0427\u0442\u043E-\u0442\u043E \u043F\u043E\u0448\u043B\u043E \u043D\u0435 \u0442\u0430\u043A: {reason}",
    settings_open_failed: "\u041D\u0435 \u0443\u0434\u0430\u043B\u043E\u0441\u044C \u043E\u0442\u043A\u0440\u044B\u0442\u044C \u043D\u0430\u0441\u0442\u0440\u043E\u0439\u043A\u0438: {reason}",
    note_lost_audio: "\u0427\u0430\u0441\u0442\u044C \u0437\u0432\u0443\u043A\u0430 \u043F\u043E\u0442\u0435\u0440\u044F\u043D\u0430: \u0431\u0443\u0444\u0435\u0440 \u0431\u0440\u0430\u0443\u0437\u0435\u0440\u0430 \u0437\u0430\u043F\u043E\u043B\u043D\u0438\u043B\u0441\u044F, \u043F\u043E\u043A\u0430 pleed \u043D\u0435 \u043E\u0442\u0432\u0435\u0447\u0430\u043B.",
    note_daemon_older: "\u042D\u0442\u043E \u0440\u0430\u0441\u0448\u0438\u0440\u0435\u043D\u0438\u0435 ({extension}) \u043D\u043E\u0432\u0435\u0435 \u043F\u0440\u043E\u0433\u0440\u0430\u043C\u043C\u044B pleed ({daemon}): \u0431\u0440\u0430\u0443\u0437\u0435\u0440 \u043E\u0431\u043D\u043E\u0432\u0438\u043B \u0435\u0433\u043E \u0438\u0437 \u043A\u0430\u0442\u0430\u043B\u043E\u0433\u0430. \u041E\u0431\u043D\u043E\u0432\u0438\u0442\u0435 \u043F\u0440\u043E\u0433\u0440\u0430\u043C\u043C\u0443 \u043A\u043E\u043C\u0430\u043D\u0434\u043E\u0439 uv tool upgrade pleed, \u0437\u0430\u0442\u0435\u043C \u0432\u044B\u043F\u043E\u043B\u043D\u0438\u0442\u0435 pleed setup.",
    note_build_stale: "\u0412 \u044D\u0442\u043E\u043C \u0431\u0440\u0430\u0443\u0437\u0435\u0440\u0435 \u0440\u0430\u0431\u043E\u0442\u0430\u0435\u0442 \u043D\u0435 \u0442\u0430 \u0441\u0431\u043E\u0440\u043A\u0430 \u0440\u0430\u0441\u0448\u0438\u0440\u0435\u043D\u0438\u044F pleed, \u0447\u0442\u043E \u0443\u0441\u0442\u0430\u043D\u043E\u0432\u043B\u0435\u043D\u0430, \u0438 \u0441\u043E\u0437\u0432\u043E\u043D\u044B \u043C\u043E\u0433\u0443\u0442 \u043D\u0435 \u0437\u0430\u043F\u0438\u0441\u044B\u0432\u0430\u0442\u044C\u0441\u044F. \u041F\u0435\u0440\u0435\u0437\u0430\u0433\u0440\u0443\u0437\u0438\u0442\u0435 \u0440\u0430\u0441\u0448\u0438\u0440\u0435\u043D\u0438\u0435 (\u0441\u0442\u0440\u0430\u043D\u0438\u0446\u0430 \u0440\u0430\u0441\u0448\u0438\u0440\u0435\u043D\u0438\u0439 \u0431\u0440\u0430\u0443\u0437\u0435\u0440\u0430 \u2192 pleed \u2192 \xAB\u041E\u0431\u043D\u043E\u0432\u0438\u0442\u044C\xBB), \u0437\u0430\u0442\u0435\u043C \u043F\u0435\u0440\u0435\u0437\u0430\u0433\u0440\u0443\u0437\u0438\u0442\u0435 \u0432\u043A\u043B\u0430\u0434\u043A\u0443 \u0441\u043E\u0437\u0432\u043E\u043D\u0430.",
    perms_title: "\u0420\u0430\u0437\u0440\u0435\u0448\u0438\u0442\u0435 pleed \u0440\u0430\u0431\u043E\u0442\u0430\u0442\u044C \u043D\u0430 \u0441\u0430\u0439\u0442\u0430\u0445 \u0437\u0432\u043E\u043D\u043A\u043E\u0432",
    perms_body: "\u0411\u0440\u0430\u0443\u0437\u0435\u0440 \u043D\u0435 \u0434\u0430\u043B pleed \u0434\u043E\u0441\u0442\u0443\u043F \u043A: {list}. \u041F\u043E\u043A\u0430 \u0434\u043E\u0441\u0442\u0443\u043F\u0430 \u043D\u0435\u0442, \u0437\u0432\u043E\u043D\u043A\u0438 \u0442\u0430\u043C \u0437\u0430\u043F\u0438\u0441\u0430\u0442\u044C \u043D\u0435\u043B\u044C\u0437\u044F.",
    perms_daemon: "\u043F\u0440\u0438\u043B\u043E\u0436\u0435\u043D\u0438\u0435 pleed \u043D\u0430 \u044D\u0442\u043E\u043C \u043A\u043E\u043C\u043F\u044C\u044E\u0442\u0435\u0440\u0435",
    perms_allow: "\u0420\u0430\u0437\u0440\u0435\u0448\u0438\u0442\u044C",
    perms_reload: "\u041F\u0435\u0440\u0435\u0437\u0430\u0433\u0440\u0443\u0437\u0438\u0442\u0435 \u043E\u0442\u043A\u0440\u044B\u0442\u044B\u0435 \u0432\u043A\u043B\u0430\u0434\u043A\u0438 \u0437\u0432\u043E\u043D\u043A\u043E\u0432, \u0447\u0442\u043E\u0431\u044B \u0437\u0430\u043F\u0438\u0441\u044C \u0437\u0430\u0440\u0430\u0431\u043E\u0442\u0430\u043B\u0430",
    perms_dismiss: "\u0421\u043A\u0440\u044B\u0442\u044C",
    perms_failed: "\u041D\u0435 \u0443\u0434\u0430\u043B\u043E\u0441\u044C \u0441\u043F\u0440\u043E\u0441\u0438\u0442\u044C \u0431\u0440\u0430\u0443\u0437\u0435\u0440: {reason}",
    sub_no_access: "pleed \u043F\u043E\u043A\u0430 \u043D\u0435 \u0440\u0430\u0437\u0440\u0435\u0448\u0451\u043D \u043D\u0430 {platform}: \u043D\u0430\u0436\u043C\u0438\u0442\u0435 \xAB\u0420\u0430\u0437\u0440\u0435\u0448\u0438\u0442\u044C\xBB \u0432\u044B\u0448\u0435.",
    sub_no_access_unknown: "\u0415\u0441\u043B\u0438 \u044D\u0442\u0430 \u0432\u043A\u043B\u0430\u0434\u043A\u0430 \u2014 \u0437\u0432\u043E\u043D\u043E\u043A, pleed, \u0432\u043E\u0437\u043C\u043E\u0436\u043D\u043E, \u0435\u0449\u0451 \u043D\u0435 \u0440\u0430\u0437\u0440\u0435\u0448\u0451\u043D \u043D\u0430 \u0435\u0451 \u0441\u0430\u0439\u0442\u0435: \u043D\u0430\u0436\u043C\u0438\u0442\u0435 \xAB\u0420\u0430\u0437\u0440\u0435\u0448\u0438\u0442\u044C\xBB \u0432\u044B\u0448\u0435.",
    pair_label: "\u041A\u043E\u0434 \u043F\u043E\u0434\u043A\u043B\u044E\u0447\u0435\u043D\u0438\u044F",
    pair_digit: "{label}, \u0446\u0438\u0444\u0440\u0430 {n} \u0438\u0437 6",
    pair_help: "\u0413\u0434\u0435 \u0432\u0437\u044F\u0442\u044C \u043A\u043E\u0434?",
    pair_checking: "\u041F\u0440\u043E\u0432\u0435\u0440\u044F\u044E \u043A\u043E\u0434\u2026",
    pair_invalid: "\u041A\u043E\u0434 \u043D\u0435\u0432\u0435\u0440\u043D\u044B\u0439 \u0438\u043B\u0438 \u043F\u0440\u043E\u0441\u0440\u043E\u0447\u0435\u043D.",
    pair_locked: "\u0421\u043B\u0438\u0448\u043A\u043E\u043C \u043C\u043D\u043E\u0433\u043E \u043D\u0435\u0432\u0435\u0440\u043D\u044B\u0445 \u043A\u043E\u0434\u043E\u0432. \u041F\u043E\u0434\u043E\u0436\u0434\u0438\u0442\u0435 \u043D\u0435\u0441\u043A\u043E\u043B\u044C\u043A\u043E \u043C\u0438\u043D\u0443\u0442.",
    pair_offline: "pleed \u043D\u0435 \u043E\u0442\u0432\u0435\u0447\u0430\u0435\u0442. \u0424\u043E\u043D\u043E\u0432\u0430\u044F \u043F\u0440\u043E\u0433\u0440\u0430\u043C\u043C\u0430 \u0437\u0430\u043F\u0443\u0449\u0435\u043D\u0430?",
    pair_failed: "\u041D\u0435 \u0443\u0434\u0430\u043B\u043E\u0441\u044C \u043F\u043E\u0434\u043A\u043B\u044E\u0447\u0438\u0442\u044C \u0431\u0440\u0430\u0443\u0437\u0435\u0440: {reason}",
    unpair_button: "\u041E\u0442\u043A\u043B\u044E\u0447\u0438\u0442\u044C",
    record_button: "\u0417\u0430\u043F\u0438\u0441\u0430\u0442\u044C \u044D\u0442\u043E\u0442 \u0441\u043E\u0437\u0432\u043E\u043D",
    stop_button: "\u041E\u0441\u0442\u0430\u043D\u043E\u0432\u0438\u0442\u044C \u0437\u0430\u043F\u0438\u0441\u044C",
    platforms_title: "\u0417\u0430\u043F\u0438\u0441\u044B\u0432\u0430\u0442\u044C \u0432",
    platform_meet: "Google Meet",
    platform_telemost: "\u042F\u043D\u0434\u0435\u043A\u0441 \u0422\u0435\u043B\u0435\u043C\u043E\u0441\u0442",
    platform_discord: "Discord",
    platform_zoom: "Zoom",
    settings_failed: "\u041D\u0435 \u0443\u0434\u0430\u043B\u043E\u0441\u044C \u0438\u0437\u043C\u0435\u043D\u0438\u0442\u044C \u043D\u0430\u0441\u0442\u0440\u043E\u0439\u043A\u0443: {reason}",
    sessions_title: "\u041F\u043E\u0441\u043B\u0435\u0434\u043D\u0438\u0435 \u0441\u043E\u0437\u0432\u043E\u043D\u044B",
    sessions_none: "\u0417\u0432\u043E\u043D\u043A\u043E\u0432 \u043F\u043E\u043A\u0430 \u043D\u0435\u0442. \u0417\u0430\u0439\u0434\u0438\u0442\u0435 \u0432 \u0437\u0432\u043E\u043D\u043E\u043A \u0432 Google Meet, \u0422\u0435\u043B\u0435\u043C\u043E\u0441\u0442\u0435, Discord \u0438\u043B\u0438 Zoom, \u0438 \u043E\u043D \u043F\u043E\u044F\u0432\u0438\u0442\u0441\u044F \u0437\u0434\u0435\u0441\u044C.",
    sessions_failed: "\u041D\u0435 \u0443\u0434\u0430\u043B\u043E\u0441\u044C \u0437\u0430\u0433\u0440\u0443\u0437\u0438\u0442\u044C \u043F\u043E\u0441\u043B\u0435\u0434\u043D\u0438\u0435 \u0441\u043E\u0437\u0432\u043E\u043D\u044B.",
    session_untitled: "\u0421\u043E\u0437\u0432\u043E\u043D \u0431\u0435\u0437 \u043D\u0430\u0437\u0432\u0430\u043D\u0438\u044F",
    session_minutes: "{n} \u043C\u0438\u043D",
    session_state_recording: "\u0438\u0434\u0451\u0442 \u0437\u0430\u043F\u0438\u0441\u044C",
    session_state_ended: "\u0437\u0430\u0432\u0435\u0440\u0448\u0451\u043D",
    session_state_queued: "\u0436\u0434\u0451\u0442 \u0440\u0430\u0441\u0448\u0438\u0444\u0440\u043E\u0432\u043A\u0438",
    session_state_processing: "\u0440\u0430\u0441\u0448\u0438\u0444\u0440\u043E\u0432\u044B\u0432\u0430\u0435\u0442\u0441\u044F",
    session_state_done: "\u0433\u043E\u0442\u043E\u0432\u043E",
    session_state_failed: "\u043E\u0448\u0438\u0431\u043A\u0430",
    session_flag_lost_audio: "\u0437\u0432\u0443\u043A \u043F\u043E\u0442\u0435\u0440\u044F\u043D",
    session_flag_incomplete: "\u043D\u0435\u043F\u043E\u043B\u043D\u044B\u0439",
    session_flag_excluded: "\u0438\u0441\u043A\u043B\u044E\u0447\u0451\u043D",
    settings_button: "\u041D\u0430\u0441\u0442\u0440\u043E\u0439\u043A\u0438",
    help_button: "\u0421\u043F\u0440\u0430\u0432\u043A\u0430",
    copy: "\u0421\u043A\u043E\u043F\u0438\u0440\u043E\u0432\u0430\u0442\u044C",
    copied: "\u0421\u043A\u043E\u043F\u0438\u0440\u043E\u0432\u0430\u043D\u043E"
  };
  var strings = { en, ru };
  function uiLang() {
    return pickLang(typeof chrome !== "undefined" ? chrome.i18n?.getUILanguage?.() : void 0);
  }
  function fill(template, params = {}) {
    return template.replace(/\{(\w+)\}/g, (whole, name) => name in params ? String(params[name]) : whole);
  }
  function t(lang, key, params = {}) {
    return fill(strings[lang][key], params);
  }
  function stateText(state, lang) {
    switch (state.kind) {
      case "ok":
        return t(lang, "state_ok", { version: state.version ?? "?" });
      case "unpaired":
        return t(lang, "state_unpaired");
      case "unreachable":
        return t(lang, "state_unreachable");
      case "forbidden":
        return t(lang, "state_forbidden");
      case "error":
        return t(lang, "state_error", { status: state.status });
      case "protocol":
        return t(lang, state.update === "extension" ? "protocol_extension" : "protocol_daemon", {
          daemon: state.daemon ?? "?",
          extension: PROTOCOL_VERSION
        });
    }
  }

  // src/background/badge.ts
  var RED = "#d93025";
  var AMBER = "#f9ab00";
  var BLUE = "#1a73e8";
  var GREY = "#9aa0a6";
  function badgeFor(input, lang) {
    if (input.daemon.kind !== "ok") {
      return { text: "!", color: AMBER, title: `pleed: ${stateText(input.daemon, lang)}` };
    }
    if (input.lostAudio) return { text: "!", color: AMBER, title: t(lang, "badge_lost_audio") };
    if (input.recording) return { text: "REC", color: RED, title: t(lang, "badge_recording") };
    if (input.waitingConsent) return { text: "?", color: BLUE, title: t(lang, "badge_consent") };
    if (input.permissionsMissing) return { text: "!", color: AMBER, title: t(lang, "badge_permissions") };
    if (input.allDisabled) return { text: "\u2014", color: GREY, title: t(lang, "badge_disabled") };
    return { text: "", color: GREY, title: t(lang, "badge_idle") };
  }
  async function applyBadge(badge) {
    await Promise.all([
      chrome.action.setBadgeText({ text: badge.text }),
      chrome.action.setBadgeBackgroundColor({ color: badge.color }),
      chrome.action.setTitle({ title: badge.title })
    ]);
  }

  // src/background/settings.ts
  var chromeLocalStore = () => chrome.storage.local;
  var chromeSessionStore = () => chrome.storage.session;
  var TOKEN = "token";
  var BASE_URL = "baseUrl";
  var CONFIG = "extensionConfig";
  async function loadAuth(store) {
    const stored = await store.get([TOKEN, BASE_URL]);
    return {
      baseUrl: typeof stored[BASE_URL] === "string" ? stored[BASE_URL] : DEFAULT_DAEMON_URL,
      token: typeof stored[TOKEN] === "string" && stored[TOKEN] !== "" ? stored[TOKEN] : null
    };
  }
  var DEFAULT_CONFIG = {
    protocol: PROTOCOL_VERSION,
    platforms: {
      meet: { enabled: true, start: "ask" },
      telemost: { enabled: true, start: "ask" },
      discord: { enabled: true, start: "ask" },
      zoom: { enabled: true, start: "ask" }
    },
    exclude: []
  };
  function isConfig(value) {
    if (typeof value !== "object" || value === null) return false;
    const { protocol, platforms, exclude } = value;
    if (typeof protocol !== "number") return false;
    if (typeof platforms !== "object" || platforms === null) return false;
    const platformsOk = Object.values(platforms).every(
      (p) => typeof p === "object" && p !== null && typeof p.enabled === "boolean" && typeof p.start === "string"
    );
    return platformsOk && Array.isArray(exclude) && exclude.every((x) => typeof x === "string");
  }
  async function loadConfig(store) {
    const stored = (await store.get([CONFIG]))[CONFIG];
    return isConfig(stored) ? stored : DEFAULT_CONFIG;
  }
  async function refreshConfig(api, store) {
    const config = await api.extensionConfig();
    if (!isConfig(config)) throw new DaemonError("server", "malformed extension config");
    await store.set({ [CONFIG]: config });
    return config;
  }
  function enabledPlatforms(config) {
    return Object.entries(config.platforms).filter(([, p]) => p.enabled).map(([name]) => name);
  }
  function withPlatformStart(reply, platform, start) {
    return withPlatformField(reply, platform, { start });
  }
  function withPlatformField(reply, platform, change) {
    const platforms = reply.settings.platforms;
    const current = platforms?.[platform];
    if (!platforms || !current) return null;
    const body = {
      ...reply.settings,
      platforms: { ...platforms, [platform]: { ...current, ...change } }
    };
    for (const key of reply.readonly) delete body[key];
    return body;
  }

  // src/shared/messages.ts
  function isPageSessionReply(value) {
    if (typeof value !== "object" || value === null) return false;
    const reply = value;
    const session = reply.session;
    const state = reply.tabState;
    return (session === null || typeof session === "string") && (state === null || state === "recording" || state === "consent");
  }
  var FROM_CONTENT_SCRIPTS = /* @__PURE__ */ new Set([
    "events",
    "chunk",
    "tab_state",
    "get_config",
    "set_platform_start",
    "personal_start"
  ]);
  var FROM_EXTENSION_PAGES = /* @__PURE__ */ new Set(["auth_changed", "get_status", "dismiss_reload"]);
  function isExtensionPage(sender, runtimeId, origin) {
    if (sender.id !== runtimeId) return false;
    if (typeof sender.url === "string") return sender.url.startsWith(origin);
    return sender.tab === void 0;
  }
  function isAllowedSender(message, sender, runtimeId, origin) {
    if (sender.id !== runtimeId) return false;
    return (isExtensionPage(sender, runtimeId, origin) ? FROM_EXTENSION_PAGES : FROM_CONTENT_SCRIPTS).has(message.kind);
  }
  function isToBackground(message) {
    if (typeof message !== "object" || message === null) return false;
    const kind = message.kind;
    return kind === "events" || kind === "chunk" || kind === "tab_state" || kind === "get_config" || kind === "get_status" || kind === "auth_changed" || kind === "dismiss_reload" || kind === "personal_start" || kind === "set_platform_start";
  }
  function base64ToBytes(text) {
    const binary = atob(text);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
    return bytes;
  }

  // src/shared/permissions.ts
  var DAEMON_KIND = "daemon";
  var LOOPBACK = /* @__PURE__ */ new Set(["127.0.0.1", "localhost", "[::1]"]);
  function originKind(pattern) {
    const match = /^[a-z*]+:\/\/([^/]*)/i.exec(pattern);
    if (!match) return null;
    const host = (match[1] ?? "").replace(/:\d+$/, "").toLowerCase();
    if (LOOPBACK.has(host)) return DAEMON_KIND;
    return platformOfHost(host.startsWith("*.") ? `www.${host.slice(2)}` : host);
  }
  function platformOfUrl(url) {
    try {
      return url ? platformOfHost(new URL(url).hostname) : null;
    } catch {
      return null;
    }
  }
  var hasPort = (pattern) => /^[a-z*]+:\/\/[^/]*:\d+(\/|$)/i.test(pattern);
  async function missingOrigins(permissions, manifest, options = {}) {
    const wanted = [...new Set(manifest.host_permissions ?? [])].filter((origin) => !(options.ignorePorts && hasPort(origin)));
    const checks = await Promise.all(
      wanted.map(
        (origin) => permissions.contains({ origins: [origin] }).then(
          (granted) => granted,
          (error) => {
            console.warn(`pleed: cannot tell whether ${origin} is granted:`, error);
            return true;
          }
        )
      )
    );
    return wanted.filter((_, i) => !checks[i]);
  }
  function watchPermissions(events, onChange) {
    events?.onAdded?.addListener(onChange);
    events?.onRemoved?.addListener(onChange);
  }

  // src/shared/recording-choice.ts
  function telemostRoomUrl(url) {
    if (!url) return null;
    const [clean] = url.split(/[?#]/, 1);
    return clean && /^https:\/\/telemost(?:\.360)?\.yandex\.ru\/(?:j|private-join)\/[0-9]{1,32}\/?$/.test(clean) ? clean : null;
  }

  // src/background/controller.ts
  var TAB_SETTLE_MS = 2e3;
  var KINDS = ["ok", "unpaired", "unreachable", "protocol", "forbidden", "error"];
  var isDaemonState = (value) => typeof value === "object" && value !== null && KINDS.includes(value.kind);
  var isStartMode = (value) => value === "always" || value === "ask" || value === "manual";
  var TAB_STATES = "tabStates";
  var DAEMON_STATE = "daemonState";
  var OPEN_SESSIONS = "openSessions";
  var ENDED_SESSIONS = "endedSessions";
  var ENDED_SESSIONS_MAX = 50;
  var SESSION_FRAMES = "sessionFrames";
  var MISSING_ORIGINS = "missingOrigins";
  var RELOAD_ORIGINS = "reloadOrigins";
  var Controller = class _Controller {
    constructor(deps, auth, config, tabs, daemon, openSessions, endedSessions, sessionFrames, missing, reload) {
      this.deps = deps;
      this.missing = missing;
      this.reload = reload;
      this.auth = auth;
      this.sessionFrames = sessionFrames;
      this.openSessions = openSessions;
      this.endedSessions = endedSessions;
      this.daemon = auth.token ? daemon : { kind: "unpaired" };
      this.api = deps.makeClient(auth);
      this.config = config;
      this.tabs = tabs;
      this.now = deps.now ?? Date.now;
      this.schedule = deps.schedule ?? ((callback, ms) => setTimeout(callback, ms));
    }
    deps;
    daemon;
    auth;
    api;
    config;
    tabs;
    openSessions;
    endedSessions;
    sessionFrames;
    missing;
    reload;
    permSeq = 0;
    notBefore = 0;
    // no upload attempt before this time (backoff)
    retryScheduled = false;
    /** Tab id -> the latest pending check after a `loading` (a newer `loading` makes older timers moot). */
    tabChecks = /* @__PURE__ */ new Map();
    tabCheckCounter = 0;
    now;
    schedule;
    static async create(deps) {
      const [auth, config, stored] = await Promise.all([
        loadAuth(deps.local),
        loadConfig(deps.local),
        deps.session.get([TAB_STATES, DAEMON_STATE, OPEN_SESSIONS, ENDED_SESSIONS, SESSION_FRAMES, MISSING_ORIGINS, RELOAD_ORIGINS])
      ]);
      const tabs = stored[TAB_STATES] ?? {};
      const open = stored[OPEN_SESSIONS] ?? {};
      const ended = Array.isArray(stored[ENDED_SESSIONS]) ? stored[ENDED_SESSIONS] : [];
      const daemon = isDaemonState(stored[DAEMON_STATE]) ? stored[DAEMON_STATE] : { kind: "ok" };
      const frames = stored[SESSION_FRAMES] ?? {};
      const strings2 = (value) => Array.isArray(value) ? value.filter((x) => typeof x === "string") : [];
      const controller = new _Controller(deps, auth, config, tabs, daemon, open, ended, frames, strings2(stored[MISSING_ORIGINS]), strings2(stored[RELOAD_ORIGINS]));
      await controller.refreshPermissions(false);
      await controller.render();
      return controller;
    }
    // ---- messages --------------------------------------------------------------------------
    async handle(message, tabId, frameId, senderUrl) {
      switch (message.kind) {
        case "events": {
          await this.pageReportedIn(senderUrl);
          await this.deps.outbox.enqueueEvents(message.session, message.events);
          if (tabId !== void 0) await this.trackSession(tabId, message.session, message.events.some((e) => e.type === "session_end"), frameId);
          void this.kick();
          return { ok: true };
        }
        case "chunk": {
          const stored = await this.deps.outbox.enqueueChunk(
            message.session,
            message.stream,
            message.seq,
            message.t,
            base64ToBytes(message.data)
          );
          if (!stored) await this.render();
          void this.kick();
          return { ok: stored, refused: !stored };
        }
        case "tab_state": {
          await this.pageReportedIn(senderUrl);
          if (tabId !== void 0) await this.setTabState(tabId, message.state);
          return { ok: true };
        }
        case "get_config": {
          await this.pageReportedIn(senderUrl);
          if (this.auth.token) await this.refreshConfig().catch(() => void 0);
          return {
            paired: this.auth.token !== null,
            platforms: this.config.platforms,
            exclude: this.config.exclude,
            ...this.config.recorder ? { recorder: this.config.recorder } : {}
          };
        }
        case "personal_start": {
          const url = telemostRoomUrl(senderUrl);
          if (!url || typeof message.title !== "string" || typeof message.session !== "string") return { error: "invalid_room" };
          try {
            return await this.api.personalStart(url, message.session, message.title);
          } catch (error) {
            return { error: error instanceof DaemonError ? error.message : "unavailable" };
          }
        }
        case "set_platform_start":
          return { ok: await this.setPlatformStart(message.platform, message.start, senderUrl) };
        case "dismiss_reload":
          await this.setReload([]);
          return { ok: true };
        case "get_status":
          await this.refreshPermissions();
          return this.status();
        case "auth_changed": {
          this.auth = await loadAuth(this.deps.local);
          this.api = this.deps.makeClient(this.auth);
          this.notBefore = 0;
          await this.checkDaemon();
          void this.kick();
          return { ok: true };
        }
      }
    }
    /**
     * «Always record <platform>» from the consent banner: the same edit as the popup's platform
     * switch (fresh settings from the daemon, one field changed, PUT, refresh the cached config).
     * Never throws: a daemon that is down, a missing pairing or a rejected PUT only costs the
     * preference (the next call asks again), never the recording that was just allowed.
     */
    async setPlatformStart(platform, start, senderUrl) {
      if (typeof platform !== "string" || !isStartMode(start)) return false;
      if (platformOfUrl(senderUrl) !== platform) {
        console.warn(`pleed: ignored set_platform_start for ${platform} from ${senderUrl ?? "an unknown page"}`);
        return false;
      }
      try {
        if (!this.auth.token) throw new Error("not paired");
        const body = withPlatformStart(await this.api.settings(), platform, start);
        if (!body) throw new Error(`unknown platform ${platform}`);
        await this.api.putSettings(body);
        await this.refreshConfig().catch(() => void 0);
        return true;
      } catch (error) {
        console.warn(`pleed: could not switch ${platform} to start=${start}:`, error);
        return false;
      }
    }
    status() {
      return {
        daemon: this.daemon,
        paired: this.auth.token !== null,
        lostAudio: this.deps.outbox.lostAudioSessions().length > 0,
        recording: Object.values(this.tabs).includes("recording"),
        pendingBytes: this.deps.outbox.bytes(),
        pendingItems: this.deps.outbox.pendingCount(),
        droppedItems: this.deps.outbox.droppedCount(),
        unknownSessionItems: this.deps.outbox.unknownSessionCount(),
        missingOrigins: this.missing,
        reloadOrigins: this.reload
      };
    }
    /** Recomputes the missing host permissions (startup, `permissions.onAdded/onRemoved`, the popup's
     *  ask) and redraws the badge when they changed. An origin that stopped being missing is remembered
     *  as granted-but-not-reloaded (`reloadOrigins`) until the user dismisses it or a page of that site
     *  reports in; an origin that is missing again is forgotten there. Never throws. */
    async refreshPermissions(render = true) {
      const seq = ++this.permSeq;
      let next;
      try {
        next = await this.deps.missingOrigins?.() ?? [];
      } catch (error) {
        console.warn("pleed: could not read the granted permissions:", error);
        return;
      }
      if (seq !== this.permSeq) return;
      if (JSON.stringify(next) === JSON.stringify(this.missing)) return;
      const granted = this.missing.filter((origin) => !next.includes(origin));
      this.missing = next;
      const reload = [.../* @__PURE__ */ new Set([...this.reload, ...granted])].filter((origin) => !next.includes(origin) && originKind(origin) !== DAEMON_KIND);
      await this.deps.session.set({ [MISSING_ORIGINS]: next });
      await this.setReload(reload);
      if (render) await this.render();
    }
    async setReload(origins) {
      if (JSON.stringify(origins) === JSON.stringify(this.reload)) return;
      this.reload = origins;
      await this.deps.session.set({ [RELOAD_ORIGINS]: origins });
    }
    /** A page of a call site reports in, so its content script runs: that site no longer needs a reload. */
    async pageReportedIn(senderUrl) {
      if (this.reload.length === 0) return;
      const platform = platformOfUrl(senderUrl);
      if (platform === null) return;
      await this.setReload(this.reload.filter((origin) => originKind(origin) !== platform));
    }
    // ---- connection ------------------------------------------------------------------------
    /** Asks the daemon who it is and whether our token works; refreshes the cached config. */
    async checkDaemon() {
      if (!this.auth.token) return this.setDaemon({ kind: "unpaired" });
      try {
        const state = stateFromHealth(await this.api.health());
        if (state.kind !== "ok") return await this.setDaemon(state);
        await this.refreshConfig();
        await this.setDaemon(state);
      } catch (error) {
        await this.setDaemon(stateFromError(error));
      }
    }
    /** Uploads what is queued, unless a backoff is running. */
    async kick() {
      const { outbox } = this.deps;
      if (outbox.pendingCount() === 0 || this.now() < this.notBefore) return;
      if (!this.auth.token) return this.setDaemon({ kind: "unpaired" });
      try {
        await outbox.drain(this.api);
        this.notBefore = 0;
        if (this.daemon.kind !== "ok") await this.checkDaemon();
        else await this.render();
      } catch (error) {
        const state = stateFromError(error);
        await this.setDaemon(state);
        const delay = outbox.retryDelayMs();
        this.notBefore = this.now() + delay;
        if (state.kind === "unreachable" || state.kind === "error") this.scheduleRetry(delay);
      }
    }
    /** Every minute (alarm): a service worker may have been asleep through the backoff timer. */
    async tick() {
      if (this.daemon.kind !== "ok" || this.deps.outbox.pendingCount() > 0) {
        this.notBefore = 0;
        await this.checkDaemon();
        await this.kick();
      }
    }
    scheduleRetry(delay) {
      if (this.retryScheduled) return;
      this.retryScheduled = true;
      this.schedule(() => {
        this.retryScheduled = false;
        void this.kick();
      }, delay);
    }
    async refreshConfig() {
      this.config = await refreshConfig(this.api, this.deps.local);
      await this.render();
    }
    // ---- badge -----------------------------------------------------------------------------
    async setTabState(tabId, state) {
      if (state === null) delete this.tabs[String(tabId)];
      else this.tabs[String(tabId)] = state;
      await this.deps.session.set({ [TAB_STATES]: this.tabs });
      await this.render();
    }
    /** The tab was closed: its state goes, and a session it never ended gets `session_end page_closed`
     *  from here (the page's own `pagehide` message can be lost). */
    async forgetTab(tabId) {
      this.tabChecks.delete(tabId);
      if (String(tabId) in this.tabs) await this.setTabState(tabId, null);
      await this.endOpenSessions(tabId);
    }
    /** The frame that owns a session; a session whose frame is unknown is taken to be the top frame. */
    frameOf(sid) {
      return this.sessionFrames[sid] ?? 0;
    }
    /**
     * `tabs.onUpdated` said `status: "loading"`. That is not proof the document was replaced: Chrome
     * raises it for same-document navigations too (Meet rewrites its URL mid-call) and while frames
     * load. So nothing ends here; once the tab settles (`complete`, or `TAB_SETTLE_MS`) its relay is
     * asked which session it owns, and only what it no longer owns is ended (`checkTab`).
     */
    tabLoading(tabId) {
      const key = String(tabId);
      if (!(key in this.tabs) && !this.openSessions[key]) return;
      const check = ++this.tabCheckCounter;
      this.tabChecks.set(tabId, check);
      this.schedule(() => {
        if (this.tabChecks.get(tabId) === check) void this.checkTab(tabId);
      }, TAB_SETTLE_MS);
    }
    /** `tabs.onUpdated` said `status: "complete"`: a pending check runs now. */
    async tabComplete(tabId) {
      if (!this.tabChecks.has(tabId)) return;
      this.tabChecks.delete(tabId);
      await this.checkTab(tabId);
    }
    /** Asks the relay of every frame that owns an open session of the tab what it owns (the top frame
     *  when the tab has none). A frame with no relay (the tab left the call page, or the extension was
     *  reloaded under it), or one that does not answer sensibly, loses its sessions; when no frame
     *  answers, the tab's badge state goes too. A relay that answers keeps its own session; the badge
     *  takes the state the answering frames report. */
    async checkTab(tabId) {
      const open = this.openSessions[String(tabId)] ?? [];
      const frames = [...new Set(open.map((sid) => this.frameOf(sid)))];
      if (frames.length === 0) frames.push(0);
      const replies = await Promise.all(
        frames.map(async (frame) => {
          try {
            return { frame, reply: this.deps.askTab ? await this.deps.askTab(tabId, frame) : null };
          } catch {
            return { frame, reply: null };
          }
        })
      );
      const answers = replies.flatMap(({ frame, reply }) => isPageSessionReply(reply) ? [{ frame, reply }] : []);
      if (answers.length === 0) return this.forgetTab(tabId);
      const states = answers.map(({ reply }) => reply.tabState);
      const state = states.includes("recording") ? "recording" : states.includes("consent") ? "consent" : null;
      if ((this.tabs[String(tabId)] ?? null) !== state) await this.setTabState(tabId, state);
      const kept = new Set(answers.flatMap(({ reply }) => reply.session === null ? [] : [reply.session]));
      const answered = new Set(answers.map(({ frame }) => frame));
      await this.endSessions(
        tabId,
        open.filter((sid) => !(answered.has(this.frameOf(sid)) && kept.has(sid)))
      );
    }
    /** Ends every open session of the tab with `session_end page_closed`. */
    async endOpenSessions(tabId) {
      await this.endSessions(tabId, this.openSessions[String(tabId)] ?? []);
    }
    /** Ends these open sessions of the tab with `session_end page_closed`. */
    async endSessions(tabId, sessions) {
      const key = String(tabId);
      const open = this.openSessions[key];
      if (!open) return;
      const ending = open.filter((sid) => sessions.includes(sid));
      if (ending.length === 0) return;
      const rest = open.filter((sid) => !ending.includes(sid));
      if (rest.length > 0) this.openSessions[key] = rest;
      else delete this.openSessions[key];
      for (const sid of ending) delete this.sessionFrames[sid];
      this.endedSessions = [...this.endedSessions, ...ending.filter((sid) => !this.endedSessions.includes(sid))].slice(
        -ENDED_SESSIONS_MAX
      );
      await this.deps.session.set({
        [OPEN_SESSIONS]: this.openSessions,
        [ENDED_SESSIONS]: this.endedSessions,
        [SESSION_FRAMES]: this.sessionFrames
      });
      for (const sid of ending) {
        await this.deps.outbox.enqueueEvents(sid, [{ type: "session_end", t: this.now(), reason: "page_closed" }]);
      }
      void this.kick();
    }
    /** Which sessions a tab has open and in which frame (persisted: the service worker may restart
     *  mid-call). A session that ended is remembered and never tracked again. A frame's page owns one
     *  session at a time, so a new session ends the older ones of the same frame (the new document's
     *  relay never ends them); a session in another frame of the tab is left alone. The frame is set
     *  once, when the session opens, and never changes. */
    async trackSession(tabId, sid, ended, frameId) {
      const key = String(tabId);
      if (ended && !this.endedSessions.includes(sid)) {
        this.endedSessions = [...this.endedSessions, sid].slice(-ENDED_SESSIONS_MAX);
        await this.deps.session.set({ [ENDED_SESSIONS]: this.endedSessions });
      }
      if (!ended && this.endedSessions.includes(sid)) return;
      if (!ended && !(this.openSessions[key] ?? []).includes(sid)) {
        const frame = frameId ?? 0;
        await this.endSessions(tabId, (this.openSessions[key] ?? []).filter((other) => this.frameOf(other) === frame));
      }
      const open = this.openSessions[key] ?? [];
      const has = open.includes(sid);
      if (!ended && has && frameId !== void 0 && !(sid in this.sessionFrames)) {
        this.sessionFrames[sid] = frameId;
        await this.deps.session.set({ [SESSION_FRAMES]: this.sessionFrames });
      }
      if (ended === !has) return;
      const next = ended ? open.filter((s) => s !== sid) : [...open, sid];
      if (next.length > 0) this.openSessions[key] = next;
      else delete this.openSessions[key];
      if (ended) delete this.sessionFrames[sid];
      else if (frameId !== void 0) this.sessionFrames[sid] = frameId;
      await this.deps.session.set({ [OPEN_SESSIONS]: this.openSessions, [SESSION_FRAMES]: this.sessionFrames });
    }
    async setDaemon(state) {
      this.daemon = state;
      await this.deps.session.set({ [DAEMON_STATE]: state });
      await this.render();
    }
    async render() {
      const states = Object.values(this.tabs);
      await this.deps.render(
        badgeFor(
          {
            daemon: this.daemon,
            lostAudio: this.deps.outbox.lostAudioSessions().length > 0,
            recording: states.includes("recording"),
            waitingConsent: states.includes("consent"),
            permissionsMissing: this.missing.length > 0,
            allDisabled: enabledPlatforms(this.config).length === 0
          },
          this.deps.lang
        )
      );
    }
  };

  // src/shared/batches.ts
  var jsonBytes = (value) => new TextEncoder().encode(JSON.stringify(value)).length;
  function splitBySize(events, maxBytes) {
    const groups = [];
    let current = [];
    let bytes = 2;
    for (const event of events) {
      const size = jsonBytes(event) + 1;
      if (current.length > 0 && bytes + size > maxBytes) {
        groups.push(current);
        current = [];
        bytes = 2;
      }
      current.push(event);
      bytes += size;
    }
    if (current.length > 0) groups.push(current);
    return groups;
  }

  // src/background/outbox.ts
  var DB_NAME = "pleed";
  var CAP_BYTES = 500 * 1024 * 1024;
  var BACKOFF_START_MS = 1e3;
  var BACKOFF_MAX_MS = 3e4;
  var GIVE_UP_AFTER_MS = 10 * 60 * 1e3;
  var KEEP_ALIVE_EVERY = 5;
  var LOST_FLAG_TTL_MS = 24 * 3600 * 1e3;
  var EVENTS_RECORD_MAX_BYTES = 1024 * 1024;
  var request = (r) => new Promise((resolve, reject) => {
    r.onsuccess = () => resolve(r.result);
    r.onerror = () => reject(r.error ?? new Error("IndexedDB request failed"));
  });
  var transactionDone = (tx) => new Promise((resolve, reject) => {
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error ?? new Error("IndexedDB transaction failed"));
    tx.onabort = () => reject(tx.error ?? new Error("IndexedDB transaction aborted"));
  });
  var DB_VERSION = 3;
  var HEADERS = "headers";
  var headerKey = (store, id) => `${store}:${id}`;
  function headerOf(store, id, record) {
    const chunk = store === "chunks" ? record : null;
    return {
      key: headerKey(store, id),
      store,
      id,
      sid: record.sid,
      t: record.t,
      size: record.size,
      start: store === "events" && record.start === true,
      ...chunk ? { stream: chunk.stream, seq: chunk.seq } : {}
    };
  }
  function openDatabase(name) {
    return new Promise((resolve, reject) => {
      const opening = indexedDB.open(name, DB_VERSION);
      opening.onupgradeneeded = (event) => {
        const db = opening.result;
        for (const store of ["events", "chunks"]) {
          if (!db.objectStoreNames.contains(store)) db.createObjectStore(store, { keyPath: "id", autoIncrement: true });
        }
        if (!db.objectStoreNames.contains("lost")) db.createObjectStore("lost", { keyPath: "sid" });
        if (!db.objectStoreNames.contains(HEADERS)) {
          const headers = db.createObjectStore(HEADERS, { keyPath: "key" });
          if (event.oldVersion > 0) {
            const tx = opening.transaction;
            for (const store of ["events", "chunks"]) {
              const cursorRequest = tx.objectStore(store).openCursor();
              cursorRequest.onsuccess = () => {
                const cursor = cursorRequest.result;
                if (!cursor) return;
                headers.put(headerOf(store, cursor.primaryKey, cursor.value));
                cursor.continue();
              };
            }
          }
        }
      };
      opening.onsuccess = () => {
        const db = opening.result;
        db.onversionchange = () => db.close();
        resolve(db);
      };
      opening.onerror = () => reject(opening.error ?? new Error("cannot open IndexedDB"));
    });
  }
  var eventsSize = (events) => new TextEncoder().encode(JSON.stringify(events)).length;
  var Outbox = class _Outbox {
    constructor(db, capBytes, now, keepAlive) {
      this.db = db;
      this.capBytes = capBytes;
      this.now = now;
      this.keepAlive = keepAlive;
    }
    db;
    capBytes;
    now;
    keepAlive;
    headers = /* @__PURE__ */ new Map();
    pending = /* @__PURE__ */ new Map();
    // queued items per session
    lost = /* @__PURE__ */ new Map();
    /** Items in a failure streak, per session (cleared by any success of the session). */
    failing = /* @__PURE__ */ new Map();
    total = 0;
    failures = 0;
    dropped = 0;
    unknownSession = 0;
    uploaded = 0;
    inflight = null;
    /** Opens the database and learns what an earlier run left in it. */
    static async open(options = {}) {
      const db = await openDatabase(options.name ?? DB_NAME);
      const outbox = new _Outbox(db, options.capBytes ?? CAP_BYTES, options.now ?? Date.now, options.keepAlive);
      await outbox.scan();
      return outbox;
    }
    /** Bytes waiting to be uploaded (audio and events). */
    bytes() {
      return this.total;
    }
    pendingCount() {
      return this.headers.size;
    }
    /** Items given up on (the daemon refused them for good, or they failed with 5xx too often),
     *  plus events the page sent that the daemon would refuse. */
    droppedCount() {
      return this.dropped;
    }
    /** Uploads the daemon answered with `unknown_session` (it never saw that session's start). */
    unknownSessionCount() {
      return this.unknownSession;
    }
    /** Sessions that lost audio at the cap and are not completely delivered yet, and sessions whose
     *  start the daemon refused (for a day). */
    lostAudioSessions() {
      const now = this.now();
      return [...this.lost.values()].filter((info) => !info.startRejected || now - info.since <= LOST_FLAG_TTL_MS).map((info) => info.sid);
    }
    /** How long to wait before the next `drain` after failures: 0, 1 s, 2 s, 4 s ... 30 s. */
    retryDelayMs() {
      if (this.failures === 0) return 0;
      return Math.min(BACKOFF_MAX_MS, BACKOFF_START_MS * 2 ** (this.failures - 1));
    }
    /** Events the daemon would refuse (see `validateEvent`) are dropped here, not queued. */
    async enqueueEvents(sid, events) {
      const good = events.filter((event) => {
        const problem = validateEvent(event);
        if (problem) {
          this.dropped++;
          console.warn(`pleed: dropped an invalid ${String(event?.type)} event: ${problem}`);
        }
        return problem === null;
      });
      if (good.length === 0) return;
      await this.putEvents(sid, good);
    }
    /** `false`: not stored (the cap is reached, now or earlier for this stream); the session is flagged. */
    async enqueueChunk(sid, stream, seq, t2, bytes) {
      if (this.lost.get(sid)?.streams.includes(stream)) return false;
      const size = bytes.byteLength;
      if (this.total + size > this.capBytes) {
        await this.refuse(sid, stream, seq);
        return false;
      }
      this.total += size;
      try {
        const record = { sid, stream, seq, t: t2, size, bytes };
        const id = await this.add("chunks", record);
        this.track({ store: "chunks", id, sid, t: t2, size, start: false, stream, seq });
      } catch (error) {
        this.total -= size;
        throw error;
      }
      return true;
    }
    /**
     * Uploads everything, oldest first. Resolves when the outbox is empty; rejects with the
     * error that stopped it (the data stays) and counts a failure for the backoff. Calls made
     * while a drain runs share it.
     */
    drain(api) {
      this.inflight ??= this.run(api).catch((error) => {
        this.failures++;
        throw error;
      }).finally(() => {
        this.inflight = null;
      });
      return this.inflight;
    }
    // ---- internals -----------------------------------------------------------------------
    async run(api) {
      const blocked = /* @__PURE__ */ new Set();
      const failed = [];
      let progress = false;
      for (; ; ) {
        const queues = this.snapshot().filter((queue) => !blocked.has(queue[0].sid));
        if (queues.length === 0) break;
        for (const queue of queues) {
          for (const header of queue) {
            try {
              await this.upload(api, header);
              progress = true;
            } catch (error) {
              if (!(error instanceof DaemonError && error.kind === "server")) throw error;
              blocked.add(header.sid);
              failed.push({ header, error });
              break;
            }
            if (++this.uploaded % KEEP_ALIVE_EVERY === 0) await this.ping();
          }
        }
      }
      if (failed.length === 0) return;
      if (progress) for (const { header } of failed) await this.strike(header);
      throw failed[0].error;
    }
    async ping() {
      try {
        await this.keepAlive?.();
      } catch {
      }
    }
    /** Per-session queues, the session with the oldest head first. */
    snapshot() {
      const bySession = /* @__PURE__ */ new Map();
      for (const header of this.headers.values()) {
        const list = bySession.get(header.sid);
        if (list) list.push(header);
        else bySession.set(header.sid, [header]);
      }
      const rank = (h) => h.store === "events" ? 0 : 1;
      const order = (a, b) => Number(b.start) - Number(a.start) || a.t - b.t || rank(a) - rank(b) || a.id - b.id;
      const queues = [...bySession.values()];
      for (const queue of queues) queue.sort(order);
      return queues.sort((a, b) => a[0].t - b[0].t || a[0].id - b[0].id);
    }
    async upload(api, header) {
      const record = await request(this.db.transaction(header.store).objectStore(header.store).get(header.id));
      if (!record) {
        this.forget(header);
        return;
      }
      let sessionEnded = false;
      try {
        let outcome;
        if (header.store === "events") {
          const { events, batch } = record;
          outcome = await api.postEvents(header.sid, events, batch);
          sessionEnded = events.some((e) => e.type === "session_end");
        } else {
          const chunk = record;
          const bytes = chunk.bytes instanceof Uint8Array ? chunk.bytes : new Uint8Array(chunk.bytes);
          outcome = await api.putChunk(chunk.sid, chunk.stream, chunk.seq, chunk.t, bytes);
        }
        if (outcome === "unknown_session") {
          this.unknownSession++;
          console.warn(`pleed: the daemon does not know session ${header.sid}; ${header.store} item discarded`);
        }
      } catch (error) {
        if (!(error instanceof DaemonError)) throw new DaemonError("unreachable", String(error));
        if (error.kind !== "rejected") throw error;
        this.dropped++;
        console.warn(`pleed: dropped ${header.store} item for ${header.sid}: ${error.message}`);
        if (header.start) await this.flagStartRejected(header.sid);
      }
      await this.remove(header);
      this.failures = 0;
      await this.clearFailing(header.sid);
      await this.settleLost(header.sid, sessionEnded);
    }
    /** A success of the session: its items' failure streaks start again. */
    async clearFailing(sid) {
      const streak = this.failing.get(sid);
      if (!streak) return;
      this.failing.delete(sid);
      for (const other of streak) {
        other.failingSince = void 0;
        if (this.headers.has(`${other.store}:${other.id}`)) await this.persistFailing(other);
      }
    }
    /** Only the small header record changes: the item (audio, events) is never rewritten. */
    async persistFailing(header) {
      const tx = this.db.transaction(HEADERS, "readwrite");
      const store = tx.objectStore(HEADERS);
      const record = await request(store.get(headerKey(header.store, header.id)));
      if (record) store.put({ ...record, failingSince: header.failingSince });
      await transactionDone(tx);
    }
    /** A session that lost audio is done with when its end went out and nothing of it is queued. */
    async settleLost(sid, sessionEnded) {
      const info = this.lost.get(sid);
      if (!info) return;
      if (sessionEnded && !info.ended) {
        info.ended = true;
        await this.saveLost(info);
      }
      if (info.ended && !info.startRejected && (this.pending.get(sid) ?? 0) === 0) {
        this.lost.delete(sid);
        const tx = this.db.transaction("lost", "readwrite");
        tx.objectStore("lost").delete(sid);
        await transactionDone(tx);
      }
    }
    /** One more 5xx for an item while others got through: give up once it has failed long enough. */
    async strike(header) {
      const now = this.now();
      header.failingSince ??= now;
      this.markFailing(header);
      if (now - header.failingSince < GIVE_UP_AFTER_MS) return this.persistFailing(header);
      this.dropped++;
      console.warn(`pleed: gave up on ${header.store} item for ${header.sid} after ${Math.round((now - header.failingSince) / 1e3)} s of server errors`);
      await this.remove(header);
      if (header.start) await this.flagStartRejected(header.sid);
      if (header.store === "chunks" && header.stream !== void 0) await this.giveUpStream(header.sid, header.stream, header.seq ?? 0);
      await this.settleLost(header.sid, false);
    }
    /** A chunk of the stream was given up on: the daemon cannot use anything after the gap, so the
     *  stream ends here like one refused at the cap (sticky, marker), and its queued chunks go. */
    async giveUpStream(sid, stream, seq) {
      await this.refuse(sid, stream, seq, "upload_failed");
      for (const other of [...this.headers.values()]) {
        if (other.sid === sid && other.store === "chunks" && other.stream === stream) await this.remove(other);
      }
    }
    async remove(header) {
      const tx = this.db.transaction([header.store, HEADERS], "readwrite");
      tx.objectStore(header.store).delete(header.id);
      tx.objectStore(HEADERS).delete(headerKey(header.store, header.id));
      await transactionDone(tx);
      this.forget(header);
    }
    markFailing(header) {
      const streak = this.failing.get(header.sid) ?? /* @__PURE__ */ new Set();
      this.failing.set(header.sid, streak);
      streak.add(header);
    }
    track(header) {
      this.headers.set(`${header.store}:${header.id}`, header);
      if (header.failingSince !== void 0) this.markFailing(header);
      this.pending.set(header.sid, (this.pending.get(header.sid) ?? 0) + 1);
    }
    forget(header) {
      if (!this.headers.delete(`${header.store}:${header.id}`)) return;
      const streak = this.failing.get(header.sid);
      if (streak?.delete(header) && streak.size === 0) this.failing.delete(header.sid);
      this.total -= header.size;
      const left = (this.pending.get(header.sid) ?? 1) - 1;
      if (left > 0) this.pending.set(header.sid, left);
      else this.pending.delete(header.sid);
    }
    /** The stream is refused from now on; the first refusal of a session queues the daemon-side marker. */
    async refuse(sid, stream, seq, reason = "outbox_full") {
      let info = this.lost.get(sid);
      if (!info) {
        info = { sid, streams: [], since: this.now(), ended: false };
        this.lost.set(sid, info);
      }
      if (info.streams.includes(stream)) return;
      info.streams.push(stream);
      await this.saveLost(info);
      const marker = {
        type: "raw",
        t: this.now(),
        kind: "lost_audio",
        data: { reason, stream, first_seq: seq }
      };
      await this.putEvents(sid, [marker]);
    }
    async flagStartRejected(sid) {
      const info = this.lost.get(sid) ?? { sid, streams: [], since: this.now(), ended: false };
      info.startRejected = true;
      info.since = this.now();
      this.lost.set(sid, info);
      await this.saveLost(info);
    }
    async saveLost(info) {
      const tx = this.db.transaction("lost", "readwrite");
      tx.objectStore("lost").put({ ...info, streams: [...info.streams] });
      await transactionDone(tx);
    }
    /** Stores events in order: a `session_start` in a record of its own (it must get through before
     *  anything else of the session), the rest in records of at most `EVENTS_RECORD_MAX_BYTES`. */
    async putEvents(sid, events) {
      const starts = events.filter((e) => e.type === "session_start");
      const rest = events.filter((e) => e.type !== "session_start");
      let floor = -Infinity;
      for (const group of [...starts.map((e) => [e]), ...splitBySize(rest, EVENTS_RECORD_MAX_BYTES)]) {
        floor = Math.max(floor, Math.min(...group.map((e) => this.timeOf(e))));
        await this.putRecord(sid, group, floor);
      }
    }
    timeOf(event) {
      const time = event[event.type === "session_start" ? "started_at" : "t"];
      return typeof time === "number" ? time : this.now();
    }
    async putRecord(sid, events, t2) {
      const start = events.some((e) => e.type === "session_start");
      const record = { sid, t: t2, size: eventsSize(events), batch: crypto.randomUUID(), events, start };
      this.total += record.size;
      try {
        const id = await this.add("events", record);
        this.track({ store: "events", id, sid, t: record.t, size: record.size, start });
      } catch (error) {
        this.total -= record.size;
        throw error;
      }
    }
    /** Stores an item and its header in one transaction; returns the item's id. */
    async add(store, record) {
      const tx = this.db.transaction([store, HEADERS], "readwrite");
      const adding = tx.objectStore(store).add(record);
      adding.onsuccess = () => tx.objectStore(HEADERS).put(headerOf(store, adding.result, record));
      await transactionDone(tx);
      return adding.result;
    }
    /** Rebuilds the in-memory view from the item headers: a few dozen bytes per item, so a cold start
     *  with hundreds of megabytes queued answers quickly (the items themselves are not read). */
    async scan() {
      await new Promise((resolve, reject) => {
        const cursorRequest = this.db.transaction(HEADERS).objectStore(HEADERS).openCursor();
        cursorRequest.onerror = () => reject(cursorRequest.error);
        cursorRequest.onsuccess = () => {
          const cursor = cursorRequest.result;
          if (!cursor) return resolve();
          const h = cursor.value;
          this.track({ store: h.store, id: h.id, sid: h.sid, t: h.t, size: h.size, start: h.start, stream: h.stream, seq: h.seq, failingSince: h.failingSince });
          this.total += h.size;
          cursor.continue();
        };
      });
      const infos = await request(this.db.transaction("lost").objectStore("lost").getAll());
      for (const info of infos) {
        const expired = this.now() - info.since > LOST_FLAG_TTL_MS;
        const stale = expired && (info.startRejected === true || !this.pending.has(info.sid));
        if (stale) {
          const tx = this.db.transaction("lost", "readwrite");
          tx.objectStore("lost").delete(info.sid);
          await transactionDone(tx);
        } else {
          this.lost.set(info.sid, info);
        }
      }
    }
  };

  // src/background/welcome.ts
  var ONBOARDING_PAGE = "onboarding.html";
  function openOnboardingOnInstall(details, open) {
    if (details.reason === "install") open(ONBOARDING_PAGE);
  }

  // src/background/index.ts
  var ALARM = "pleed-tick";
  var ready = (async () => {
    const controller = await Controller.create({
      local: chromeLocalStore(),
      session: chromeSessionStore(),
      // Any extension API call counts as activity: it keeps the worker alive through a long drain.
      outbox: await Outbox.open({ keepAlive: () => chrome.runtime.getPlatformInfo().then(() => void 0) }),
      makeClient: ({ baseUrl, token }) => new DaemonClient(baseUrl, token),
      render: applyBadge,
      missingOrigins: () => missingOrigins(chrome.permissions, chrome.runtime.getManifest(), { ignorePorts: chrome.runtime.getURL("").startsWith("moz-extension:") }),
      lang: uiLang(),
      // The relay of the frame that owns the session answers (the top frame for Meet, an iframe for
      // Telemost and Zoom); it takes commands from the extension itself only.
      askTab: (tabId, frameId) => chrome.tabs.sendMessage(tabId, { kind: "page_session" }, { frameId })
    });
    if (!await chrome.alarms.get(ALARM)) await chrome.alarms.create(ALARM, { periodInMinutes: 1 });
    void controller.checkDaemon().then(() => controller.kick());
    return controller;
  })();
  watchPermissions(chrome.permissions, () => void ready.then((controller) => controller.refreshPermissions()));
  chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
    if (!isToBackground(message) || !isAllowedSender(message, sender, chrome.runtime.id, chrome.runtime.getURL(""))) return false;
    ready.then((controller) => controller.handle(message, sender.tab?.id, sender.frameId, sender.url)).then(sendResponse, (error) => sendResponse({ ok: false, error: String(error) }));
    return true;
  });
  chrome.alarms.onAlarm.addListener((alarm) => {
    if (alarm.name === ALARM) void ready.then((controller) => controller.tick());
  });
  chrome.tabs.onRemoved.addListener((tabId) => {
    void ready.then((controller) => controller.forgetTab(tabId));
  });
  chrome.tabs.onUpdated.addListener((tabId, changeInfo) => {
    if (changeInfo.status === "loading") void ready.then((controller) => controller.tabLoading(tabId));
    else if (changeInfo.status === "complete") void ready.then((controller) => controller.tabComplete(tabId));
  });
  chrome.runtime.onStartup.addListener(() => void ready);
  chrome.runtime.onInstalled.addListener((details) => {
    void ready;
    openOnboardingOnInstall(details, (path) => void chrome.tabs.create({ url: chrome.runtime.getURL(path) }));
  });
})();
