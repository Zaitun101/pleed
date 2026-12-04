"use strict";
(() => {
  // src/shared/protocol.ts
  var PROTOCOL_VERSION = 1;
  var DEFAULT_DAEMON_URL = "http://127.0.0.1:47811";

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

  // src/background/settings.ts
  var chromeLocalStore = () => chrome.storage.local;
  var TOKEN = "token";
  var BASE_URL = "baseUrl";
  async function loadAuth(store) {
    const stored = await store.get([TOKEN, BASE_URL]);
    return {
      baseUrl: typeof stored[BASE_URL] === "string" ? stored[BASE_URL] : DEFAULT_DAEMON_URL,
      token: typeof stored[TOKEN] === "string" && stored[TOKEN] !== "" ? stored[TOKEN] : null
    };
  }
  var saveToken = (store, token) => store.set({ [TOKEN]: token });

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

  // src/ui/env.ts
  function chromeEnv() {
    return {
      lang: uiLang(),
      extensionVersion: chrome.runtime.getManifest().version,
      store: chromeLocalStore(),
      fetch: (input, init) => fetch(input, init),
      send: (message) => chrome.runtime.sendMessage(message),
      async activeTabId() {
        const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
        return tab?.id;
      },
      async activeTabUrl() {
        const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
        return tab?.url;
      },
      requestPermissions: (origins) => chrome.permissions.request({ origins }),
      async sendToTab(tabId, message) {
        try {
          return await chrome.tabs.sendMessage(tabId, message);
        } catch {
          return void 0;
        }
      },
      openTab: (url) => void chrome.tabs.create({ url }),
      extensionUrl: (path) => chrome.runtime.getURL(path),
      platformInfo: () => chrome.runtime.getPlatformInfo(),
      copy: (text) => navigator.clipboard.writeText(text),
      closeWindow: () => window.close()
    };
  }
  async function daemonClient(env2) {
    const auth = await loadAuth(env2.store);
    return { api: new DaemonClient(auth.baseUrl, auth.token, env2.fetch), paired: auth.token !== null };
  }

  // src/onboarding/i18n.ts
  var en2 = {
    page_title: "Welcome to pleed",
    title: "Welcome to pleed",
    lede: "Every participant of a call recorded separately, transcribed on this computer, each line signed with who said it. Three steps and you are set.",
    privacy: "Nothing leaves this computer unless you set up a cloud engine or a webhook.",
    step: "Step {n}",
    daemon_title: "Install and start pleed",
    daemon_desc: "pleed runs in the background on this computer: it keeps the recordings and writes the transcripts.",
    os_label: "Your system",
    os_mac: "macOS",
    os_win: "Windows",
    daemon_install: "Install pleed",
    daemon_uv: "needs uv",
    daemon_setup: "Set it up: it picks a speech engine, downloads the model and starts pleed at login",
    daemon_note_unsupported: "pleed runs on macOS and Windows; this system is not supported.",
    check_checking: "Checking\u2026",
    check_daemon_fail: "Not running yet",
    check_daemon_ok: "pleed {version} is running",
    pair_title: "Pair this browser",
    pair_desc: "Setup ends with a 6-digit code. Type or paste it here: the boxes fill themselves.",
    pair_other: "No code, or it expired? Run this and use the new one:",
    check_pair_wait: "Waiting for the code",
    check_pair_ok: "Paired",
    check_locked: "After step {n}",
    test_title: "Try a call",
    test_desc: "Open a test call, join it and press \xABRecord\xBB on the pleed banner. The pleed icon in the toolbar turns red while it records.",
    test_open: "Open meet.new",
    test_any: "Any call in Google Meet, Telemost, Discord or Zoom works too.",
    check_test_wait: "Waiting for a recording",
    check_test_ok: "Recording works",
    done_title: "You are all set",
    done_desc: "Transcripts appear a few minutes after a call ends. You find them, and every setting, on the settings page.",
    done_settings: "Open settings",
    settings_open_failed: "Could not open the settings: {reason}",
    error_generic: "Something went wrong: {reason}"
  };
  var ru2 = {
    page_title: "\u0414\u043E\u0431\u0440\u043E \u043F\u043E\u0436\u0430\u043B\u043E\u0432\u0430\u0442\u044C \u0432 pleed",
    title: "\u0414\u043E\u0431\u0440\u043E \u043F\u043E\u0436\u0430\u043B\u043E\u0432\u0430\u0442\u044C \u0432 pleed",
    lede: "\u041A\u0430\u0436\u0434\u044B\u0439 \u0443\u0447\u0430\u0441\u0442\u043D\u0438\u043A \u0441\u043E\u0437\u0432\u043E\u043D\u0430 \u0437\u0430\u043F\u0438\u0441\u044B\u0432\u0430\u0435\u0442\u0441\u044F \u043E\u0442\u0434\u0435\u043B\u044C\u043D\u043E, \u0440\u0430\u0441\u0448\u0438\u0444\u0440\u043E\u0432\u043A\u0430 \u0434\u0435\u043B\u0430\u0435\u0442\u0441\u044F \u043D\u0430 \u044D\u0442\u043E\u043C \u043A\u043E\u043C\u043F\u044C\u044E\u0442\u0435\u0440\u0435, \u0443 \u043A\u0430\u0436\u0434\u043E\u0439 \u0440\u0435\u043F\u043B\u0438\u043A\u0438 \u043F\u043E\u0434\u043F\u0438\u0441\u0430\u043D\u043E, \u043A\u0442\u043E \u0435\u0451 \u0441\u043A\u0430\u0437\u0430\u043B. \u0422\u0440\u0438 \u0448\u0430\u0433\u0430, \u0438 \u0432\u0441\u0451 \u0433\u043E\u0442\u043E\u0432\u043E.",
    privacy: "\u041D\u0438\u0447\u0435\u0433\u043E \u043D\u0435 \u043F\u043E\u043A\u0438\u0434\u0430\u0435\u0442 \u044D\u0442\u043E\u0442 \u043A\u043E\u043C\u043F\u044C\u044E\u0442\u0435\u0440, \u043F\u043E\u043A\u0430 \u0432\u044B \u0441\u0430\u043C\u0438 \u043D\u0435 \u043F\u043E\u0434\u043A\u043B\u044E\u0447\u0438\u0442\u0435 \u043E\u0431\u043B\u0430\u0447\u043D\u044B\u0439 \u0434\u0432\u0438\u0436\u043E\u043A \u0438\u043B\u0438 \u0432\u0435\u0431\u0445\u0443\u043A.",
    step: "\u0428\u0430\u0433 {n}",
    daemon_title: "\u0423\u0441\u0442\u0430\u043D\u043E\u0432\u0438\u0442\u0435 \u0438 \u0437\u0430\u043F\u0443\u0441\u0442\u0438\u0442\u0435 pleed",
    daemon_desc: "\u0424\u043E\u043D\u043E\u0432\u0430\u044F \u043F\u0440\u043E\u0433\u0440\u0430\u043C\u043C\u0430 pleed \u0440\u0430\u0431\u043E\u0442\u0430\u0435\u0442 \u043D\u0430 \u044D\u0442\u043E\u043C \u043A\u043E\u043C\u043F\u044C\u044E\u0442\u0435\u0440\u0435: \u0445\u0440\u0430\u043D\u0438\u0442 \u0437\u0430\u043F\u0438\u0441\u0438 \u0438 \u043F\u0438\u0448\u0435\u0442 \u0440\u0430\u0441\u0448\u0438\u0444\u0440\u043E\u0432\u043A\u0438.",
    os_label: "\u0412\u0430\u0448\u0430 \u0441\u0438\u0441\u0442\u0435\u043C\u0430",
    os_mac: "macOS",
    os_win: "Windows",
    daemon_install: "\u0423\u0441\u0442\u0430\u043D\u043E\u0432\u0438\u0442\u0435 pleed",
    daemon_uv: "\u043D\u0443\u0436\u0435\u043D uv",
    daemon_setup: "\u041D\u0430\u0441\u0442\u0440\u043E\u0439\u0442\u0435: \u043A\u043E\u043C\u0430\u043D\u0434\u0430 \u0432\u044B\u0431\u0435\u0440\u0435\u0442 \u0434\u0432\u0438\u0436\u043E\u043A \u0440\u0430\u0441\u043F\u043E\u0437\u043D\u0430\u0432\u0430\u043D\u0438\u044F, \u0441\u043A\u0430\u0447\u0430\u0435\u0442 \u043C\u043E\u0434\u0435\u043B\u044C \u0438 \u0432\u043A\u043B\u044E\u0447\u0438\u0442 \u0437\u0430\u043F\u0443\u0441\u043A pleed \u043F\u0440\u0438 \u0432\u0445\u043E\u0434\u0435 \u0432 \u0441\u0438\u0441\u0442\u0435\u043C\u0443",
    daemon_note_unsupported: "pleed \u0440\u0430\u0431\u043E\u0442\u0430\u0435\u0442 \u043D\u0430 macOS \u0438 Windows; \u044D\u0442\u0430 \u0441\u0438\u0441\u0442\u0435\u043C\u0430 \u043D\u0435 \u043F\u043E\u0434\u0434\u0435\u0440\u0436\u0438\u0432\u0430\u0435\u0442\u0441\u044F.",
    check_checking: "\u041F\u0440\u043E\u0432\u0435\u0440\u044F\u044E\u2026",
    check_daemon_fail: "\u041F\u043E\u043A\u0430 \u043D\u0435 \u0437\u0430\u043F\u0443\u0449\u0435\u043D\u0430",
    check_daemon_ok: "pleed {version} \u0440\u0430\u0431\u043E\u0442\u0430\u0435\u0442",
    pair_title: "\u041F\u043E\u0434\u043A\u043B\u044E\u0447\u0438\u0442\u0435 \u0431\u0440\u0430\u0443\u0437\u0435\u0440 \u043A pleed",
    pair_desc: "\u0412 \u043A\u043E\u043D\u0446\u0435 \u043D\u0430\u0441\u0442\u0440\u043E\u0439\u043A\u0438 \u043F\u043E\u044F\u0432\u0438\u0442\u0441\u044F 6-\u0437\u043D\u0430\u0447\u043D\u044B\u0439 \u043A\u043E\u0434. \u0412\u0432\u0435\u0434\u0438\u0442\u0435 \u0438\u043B\u0438 \u0432\u0441\u0442\u0430\u0432\u044C\u0442\u0435 \u0435\u0433\u043E \u0441\u044E\u0434\u0430, \u043A\u043B\u0435\u0442\u043A\u0438 \u0437\u0430\u043F\u043E\u043B\u043D\u044F\u0442\u0441\u044F \u0441\u0430\u043C\u0438.",
    pair_other: "\u041A\u043E\u0434\u0430 \u043D\u0435\u0442 \u0438\u043B\u0438 \u043E\u043D \u0438\u0441\u0442\u0451\u043A? \u0412\u044B\u043F\u043E\u043B\u043D\u0438\u0442\u0435 \u044D\u0442\u0443 \u043A\u043E\u043C\u0430\u043D\u0434\u0443 \u0438 \u0432\u0432\u0435\u0434\u0438\u0442\u0435 \u043D\u043E\u0432\u044B\u0439:",
    check_pair_wait: "\u0416\u0434\u0443 \u043A\u043E\u0434",
    check_pair_ok: "\u041F\u043E\u0434\u043A\u043B\u044E\u0447\u0451\u043D",
    check_locked: "\u041F\u043E\u0441\u043B\u0435 \u0448\u0430\u0433\u0430 {n}",
    test_title: "\u041F\u043E\u043F\u0440\u043E\u0431\u0443\u0439\u0442\u0435 \u0441\u043E\u0437\u0432\u043E\u043D",
    test_desc: "\u041E\u0442\u043A\u0440\u043E\u0439\u0442\u0435 \u0442\u0435\u0441\u0442\u043E\u0432\u044B\u0439 \u0441\u043E\u0437\u0432\u043E\u043D, \u0437\u0430\u0439\u0434\u0438\u0442\u0435 \u0432 \u043D\u0435\u0433\u043E \u0438 \u043D\u0430\u0436\u043C\u0438\u0442\u0435 \xAB\u0417\u0430\u043F\u0438\u0441\u0430\u0442\u044C\xBB \u043D\u0430 \u043F\u043B\u0430\u0448\u043A\u0435 pleed. \u041F\u043E\u043A\u0430 \u0438\u0434\u0451\u0442 \u0437\u0430\u043F\u0438\u0441\u044C, \u0437\u043D\u0430\u0447\u043E\u043A pleed \u043D\u0430 \u043F\u0430\u043D\u0435\u043B\u0438 \u0431\u0440\u0430\u0443\u0437\u0435\u0440\u0430 \u043A\u0440\u0430\u0441\u043D\u044B\u0439.",
    test_open: "\u041E\u0442\u043A\u0440\u044B\u0442\u044C meet.new",
    test_any: "\u041F\u043E\u0434\u043E\u0439\u0434\u0451\u0442 \u0438 \u043B\u044E\u0431\u043E\u0439 \u0437\u0432\u043E\u043D\u043E\u043A \u0432 Google Meet, \u0422\u0435\u043B\u0435\u043C\u043E\u0441\u0442\u0435, Discord \u0438\u043B\u0438 Zoom.",
    check_test_wait: "\u0416\u0434\u0443 \u0437\u0430\u043F\u0438\u0441\u044C",
    check_test_ok: "\u0417\u0430\u043F\u0438\u0441\u044C \u0440\u0430\u0431\u043E\u0442\u0430\u0435\u0442",
    done_title: "\u0412\u0441\u0451 \u0433\u043E\u0442\u043E\u0432\u043E",
    done_desc: "\u0420\u0430\u0441\u0448\u0438\u0444\u0440\u043E\u0432\u043A\u0438 \u043F\u043E\u044F\u0432\u043B\u044F\u044E\u0442\u0441\u044F \u0447\u0435\u0440\u0435\u0437 \u043D\u0435\u0441\u043A\u043E\u043B\u044C\u043A\u043E \u043C\u0438\u043D\u0443\u0442 \u043F\u043E\u0441\u043B\u0435 \u043A\u043E\u043D\u0446\u0430 \u0441\u043E\u0437\u0432\u043E\u043D\u0430. \u0418\u0445 \u0438 \u0432\u0441\u0435 \u043D\u0430\u0441\u0442\u0440\u043E\u0439\u043A\u0438 \u0432\u044B \u043D\u0430\u0439\u0434\u0451\u0442\u0435 \u043D\u0430 \u0441\u0442\u0440\u0430\u043D\u0438\u0446\u0435 \u043D\u0430\u0441\u0442\u0440\u043E\u0435\u043A.",
    done_settings: "\u041E\u0442\u043A\u0440\u044B\u0442\u044C \u043D\u0430\u0441\u0442\u0440\u043E\u0439\u043A\u0438",
    settings_open_failed: "\u041D\u0435 \u0443\u0434\u0430\u043B\u043E\u0441\u044C \u043E\u0442\u043A\u0440\u044B\u0442\u044C \u043D\u0430\u0441\u0442\u0440\u043E\u0439\u043A\u0438: {reason}",
    error_generic: "\u0427\u0442\u043E-\u0442\u043E \u043F\u043E\u0448\u043B\u043E \u043D\u0435 \u0442\u0430\u043A: {reason}"
  };
  var strings2 = { en: en2, ru: ru2 };
  function ot(lang, key, params = {}) {
    return fill(strings2[lang][key], params);
  }

  // src/shared/install.ts
  var INSTALL_SOURCE = "git+https://github.com/Zaitun101/pleed#subdirectory=daemon";
  var SETUP_COMMAND = "pleed setup";
  var PAIR_COMMAND = "pleed pair";
  var UV_URL = "https://docs.astral.sh/uv/";
  var INSTALL_OSES = ["mac", "win"];
  function installOs(os) {
    return os === "win" || os === "mac" ? os : null;
  }
  function installCommand(os, arch) {
    const local = os === "mac" && arch.startsWith("arm") ? "mlx" : "faster";
    const python = os === "win" ? "--python 3.12 " : "";
    return `uv tool install ${python}"pleed[${local},openai] @ ${INSTALL_SOURCE}"`;
  }

  // src/ui/dom.ts
  function h(tag, props = {}, ...children) {
    const element = document.createElement(tag);
    const { class: className, attrs, ...rest } = props;
    if (className) element.className = className;
    Object.assign(element, rest);
    for (const [name, value] of Object.entries(attrs ?? {})) element.setAttribute(name, value);
    for (const child of children) if (child) element.append(child);
    return element;
  }

  // ../daemon/src/pleed/web/icons.js
  var SVG = "http://www.w3.org/2000/svg";
  var ICONS = {
    logo: [
      ["rect", { x: 2.5, y: 2.5, width: 19, height: 19, rx: 5.5 }],
      ["line", { x1: 7.5, y1: 10, x2: 7.5, y2: 14 }],
      ["line", { x1: 10.5, y1: 7.5, x2: 10.5, y2: 16.5 }],
      ["line", { x1: 13.5, y1: 9, x2: 13.5, y2: 15 }],
      ["line", { x1: 16.5, y1: 11, x2: 16.5, y2: 13 }]
    ],
    recording: [
      ["circle", { cx: 12, cy: 12, r: 9 }],
      ["circle", { cx: 12, cy: 12, r: 3.5, fill: "currentColor" }]
    ],
    transcription: [
      ["path", { d: "M4 6h10" }],
      ["path", { d: "M4 10h16" }],
      ["path", { d: "M4 14h7" }],
      ["path", { d: "M15 14v6" }],
      ["path", { d: "M18 12v10" }],
      ["path", { d: "M21 15v4" }]
    ],
    outputs: [
      ["path", { d: "M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z" }],
      ["path", { d: "M14 3v5h5" }],
      ["path", { d: "M9 13h6" }],
      ["path", { d: "M9 17h4" }]
    ],
    calendar: [
      ["rect", { x: 3.5, y: 5, width: 17, height: 15.5, rx: 2.5 }],
      ["path", { d: "M3.5 10h17" }],
      ["path", { d: "M8 3v4" }],
      ["path", { d: "M16 3v4" }]
    ],
    names: [
      ["circle", { cx: 9, cy: 8, r: 3.5 }],
      ["path", { d: "M2.5 20c.8-3.5 3.4-5.5 6.5-5.5s5.7 2 6.5 5.5" }],
      ["path", { d: "M16 4.8a3.5 3.5 0 0 1 0 6.4" }],
      ["path", { d: "M18.5 14.8c1.5.8 2.6 2.6 3 5.2" }]
    ],
    hooks: [
      ["path", { d: "M10 14a4 4 0 0 0 5.66 0l3-3a4 4 0 0 0-5.66-5.66l-1 1" }],
      ["path", { d: "M14 10a4 4 0 0 0-5.66 0l-3 3a4 4 0 0 0 5.66 5.66l1-1" }]
    ],
    sessions: [
      ["rect", { x: 3.5, y: 4, width: 17, height: 16, rx: 2.5 }],
      ["path", { d: "M7.5 9h9" }],
      ["path", { d: "M7.5 12.5h9" }],
      ["path", { d: "M7.5 16h5" }]
    ],
    about: [
      ["circle", { cx: 12, cy: 12, r: 9 }],
      ["path", { d: "M12 11v5.5" }],
      ["circle", { cx: 12, cy: 7.8, r: 0.6, fill: "currentColor" }]
    ],
    sun: [
      ["circle", { cx: 12, cy: 12, r: 4 }],
      ["path", { d: "M12 2.5v2M12 19.5v2M2.5 12h2M19.5 12h2M5.3 5.3l1.4 1.4M17.3 17.3l1.4 1.4M5.3 18.7l1.4-1.4M17.3 6.7l1.4-1.4" }]
    ],
    moon: [["path", { d: "M20 14.5A8 8 0 1 1 9.5 4a6.5 6.5 0 0 0 10.5 10.5z" }]],
    system: [
      ["rect", { x: 3, y: 4.5, width: 18, height: 12, rx: 2 }],
      ["path", { d: "M8.5 20h7" }],
      ["path", { d: "M12 16.5V20" }]
    ],
    check: [["path", { d: "M5 12.5l4.5 4.5L19 7.5" }]],
    x: [["path", { d: "M6 6l12 12M18 6L6 18" }]],
    alert: [
      ["path", { d: "M10.3 4.3L2.6 18a2 2 0 0 0 1.7 3h15.4a2 2 0 0 0 1.7-3L13.7 4.3a2 2 0 0 0-3.4 0z" }],
      ["path", { d: "M12 9.5v4" }],
      ["circle", { cx: 12, cy: 17, r: 0.6, fill: "currentColor" }]
    ],
    refresh: [
      ["path", { d: "M20 11a8 8 0 0 0-14.3-4.9L4 8" }],
      ["path", { d: "M4 3.5V8h4.5" }],
      ["path", { d: "M4 13a8 8 0 0 0 14.3 4.9L20 16" }],
      ["path", { d: "M20 20.5V16h-4.5" }]
    ],
    play: [["path", { d: "M7 4.5v15l12.5-7.5z" }]],
    folder: [["path", { d: "M3 7a2 2 0 0 1 2-2h4l2 2.5h8a2 2 0 0 1 2 2V17a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" }]],
    copy: [
      ["rect", { x: 8.5, y: 8.5, width: 12, height: 12, rx: 2 }],
      ["path", { d: "M15.5 8.5V5.5a2 2 0 0 0-2-2h-8a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h3" }]
    ],
    grip: [
      ["circle", { cx: 9, cy: 6, r: 1.2, fill: "currentColor", stroke: "none" }],
      ["circle", { cx: 15, cy: 6, r: 1.2, fill: "currentColor", stroke: "none" }],
      ["circle", { cx: 9, cy: 12, r: 1.2, fill: "currentColor", stroke: "none" }],
      ["circle", { cx: 15, cy: 12, r: 1.2, fill: "currentColor", stroke: "none" }],
      ["circle", { cx: 9, cy: 18, r: 1.2, fill: "currentColor", stroke: "none" }],
      ["circle", { cx: 15, cy: 18, r: 1.2, fill: "currentColor", stroke: "none" }]
    ],
    up: [["path", { d: "M6 14.5l6-6 6 6" }]],
    down: [["path", { d: "M6 9.5l6 6 6-6" }]],
    trash: [
      ["path", { d: "M4 7h16" }],
      ["path", { d: "M9.5 7V4.5h5V7" }],
      ["path", { d: "M6.5 7l1 13h9l1-13" }]
    ],
    plus: [["path", { d: "M12 5v14M5 12h14" }]],
    external: [
      ["path", { d: "M14 4h6v6" }],
      ["path", { d: "M20 4l-9 9" }],
      ["path", { d: "M18 14v4a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4" }]
    ],
    cloud: [["path", { d: "M7 18.5a4.5 4.5 0 0 1-.6-9 6 6 0 0 1 11.5 1.5A3.75 3.75 0 0 1 17.5 18.5z" }]],
    chip: [
      ["rect", { x: 6, y: 6, width: 12, height: 12, rx: 2 }],
      ["path", { d: "M9.5 2.5v3.5M14.5 2.5v3.5M9.5 18v3.5M14.5 18v3.5M2.5 9.5H6M2.5 14.5H6M18 9.5h3.5M18 14.5h3.5" }]
    ],
    key: [
      ["circle", { cx: 8, cy: 15, r: 4 }],
      ["path", { d: "M11 12l8.5-8.5" }],
      ["path", { d: "M16.5 6.5l2.5 2.5" }]
    ],
    video: [
      ["rect", { x: 2.5, y: 6, width: 13, height: 12, rx: 2 }],
      ["path", { d: "M15.5 10.5l6-3.5v10l-6-3.5" }]
    ],
    terminal: [
      ["rect", { x: 3, y: 4.5, width: 18, height: 15, rx: 2 }],
      ["path", { d: "M7 9.5l3 2.5-3 2.5" }],
      ["path", { d: "M12.5 15h4.5" }]
    ],
    link: [
      ["path", { d: "M10 14a4 4 0 0 0 5.66 0l3-3a4 4 0 0 0-5.66-5.66l-1 1" }],
      ["path", { d: "M14 10a4 4 0 0 0-5.66 0l-3 3a4 4 0 0 0 5.66 5.66l1-1" }]
    ],
    lock: [
      ["rect", { x: 5, y: 10.5, width: 14, height: 10, rx: 2 }],
      ["path", { d: "M8 10.5V7.5a4 4 0 0 1 8 0v3" }]
    ],
    spinner: [["path", { d: "M12 3a9 9 0 1 0 9 9" }]],
    dot: [["circle", { cx: 12, cy: 12, r: 4, fill: "currentColor", stroke: "none" }]]
  };
  function icon(name, extraClass = "") {
    const svg = document.createElementNS(SVG, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.8");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("focusable", "false");
    svg.setAttribute("class", `icon ${extraClass}`.trim());
    for (const [tag, attrs] of ICONS[name] || []) {
      const el = document.createElementNS(SVG, tag);
      for (const [key, value] of Object.entries(attrs)) el.setAttribute(key, String(value));
      svg.append(el);
    }
    return svg;
  }
  var ICON_NAMES = Object.keys(ICONS);

  // src/ui/icons.ts
  function icon2(name, extraClass = "") {
    return icon(name, extraClass);
  }

  // src/ui/command.ts
  var COPIED_MS = 1500;
  function commandLine(env2, command) {
    const label = t(env2.lang, "copy");
    const button = h("button", { type: "button", class: "btn btn-ghost btn-icon", title: label, attrs: { "aria-label": label } }, icon2("copy"));
    button.addEventListener("click", () => {
      void env2.copy(command).then(() => {
        const done = t(env2.lang, "copied");
        button.replaceChildren(icon2("check"));
        button.classList.add("copied");
        button.setAttribute("aria-label", done);
        button.title = done;
        setTimeout(() => {
          button.replaceChildren(icon2("copy"));
          button.classList.remove("copied");
          button.setAttribute("aria-label", label);
          button.title = label;
        }, COPIED_MS);
      }, () => void 0);
    });
    return h("div", { class: "cmd" }, h("span", { class: "cmd-prompt", attrs: { "aria-hidden": "true" } }, "$"), h("code", {}, command), button);
  }

  // src/ui/code-field.ts
  var CODE_LENGTH = 6;
  function codeFromPaste(text) {
    const digits = text.replace(/\D/g, "");
    if (digits.length === CODE_LENGTH) return digits;
    if (digits.length < CODE_LENGTH) return null;
    const groups = [...text.matchAll(/(?<!\d)(\d{3})[\s-]?(\d{3})(?!\d)/g)];
    return groups.length === 1 ? groups[0][1] + groups[0][2] : null;
  }
  function codeField(options) {
    const digitLabel = options.digitLabel ?? ((n) => `${options.label}, digit ${n} of ${CODE_LENGTH}`);
    const inputs = Array.from(
      { length: CODE_LENGTH },
      (_, i) => h("input", {
        type: "text",
        inputMode: "numeric",
        maxLength: CODE_LENGTH,
        // an autofill or a fast typist may put several digits into one box
        autocomplete: i === 0 ? "one-time-code" : "off",
        spellcheck: false,
        attrs: { "aria-label": digitLabel(i + 1), pattern: "[0-9]*" }
      })
    );
    const root = h("div", { class: "code-field", attrs: { role: "group", "aria-label": options.label } }, ...inputs.slice(0, 3), h("span", { class: "code-sep", attrs: { "aria-hidden": "true" } }), ...inputs.slice(3));
    const value = () => inputs.map((input) => input.value).join("");
    const focusAt = (i) => {
      const input = inputs[Math.max(0, Math.min(CODE_LENGTH - 1, i))];
      input.focus();
      input.select();
    };
    const submitIfFull = () => {
      const code = value();
      if (/^\d{6}$/.test(code)) options.onComplete(code);
    };
    const spread = (digits, from) => {
      let at = from;
      for (const digit of digits) {
        if (at >= CODE_LENGTH) break;
        inputs[at].value = digit;
        at++;
      }
      return at;
    };
    inputs.forEach((input, i) => {
      input.addEventListener("input", () => {
        const digits = input.value.replace(/\D/g, "");
        input.value = "";
        if (!digits) return;
        const next = spread(digits, i);
        if (next < CODE_LENGTH) focusAt(next);
        else inputs[CODE_LENGTH - 1].focus();
        submitIfFull();
      });
      input.addEventListener("keydown", (event) => {
        if (event.key === "Backspace" && input.value === "" && i > 0) {
          event.preventDefault();
          inputs[i - 1].value = "";
          focusAt(i - 1);
        } else if (event.key === "ArrowLeft" && i > 0) {
          event.preventDefault();
          focusAt(i - 1);
        } else if (event.key === "ArrowRight" && i < CODE_LENGTH - 1) {
          event.preventDefault();
          focusAt(i + 1);
        } else if (event.key === "Enter") {
          submitIfFull();
        }
      });
      input.addEventListener("focus", () => input.select());
    });
    root.addEventListener("paste", (event) => {
      const data = event.clipboardData?.getData("text") ?? "";
      const code = codeFromPaste(data);
      const all = data.replace(/\D/g, "");
      const digits = code ?? (all.length < CODE_LENGTH ? all : "");
      if (!all) return;
      event.preventDefault();
      for (const input of inputs) input.value = "";
      const next = spread(digits, 0);
      focusAt(Math.min(next, CODE_LENGTH - 1));
      if (code !== null) submitIfFull();
    });
    return {
      root,
      value,
      clear() {
        for (const input of inputs) input.value = "";
      },
      setDisabled(disabled) {
        for (const input of inputs) input.disabled = disabled;
      },
      focus: () => focusAt(Math.min(value().length, CODE_LENGTH - 1))
    };
  }

  // src/ui/pairing.ts
  async function redeemCode(env2, code) {
    try {
      const { baseUrl } = await loadAuth(env2.store);
      const token = await new DaemonClient(baseUrl, null, env2.fetch).pair(code);
      await saveToken(env2.store, token);
    } catch (error) {
      const kind = error instanceof DaemonError ? error.kind : "unreachable";
      if (kind === "locked") return t(env2.lang, "pair_locked");
      if (kind === "rejected") return t(env2.lang, "pair_invalid");
      if (kind === "unreachable") return t(env2.lang, "pair_offline");
      return t(env2.lang, "pair_failed", { reason: error instanceof Error ? error.message : String(error) });
    }
    await env2.send({ kind: "auth_changed" }).catch(() => void 0);
    return null;
  }
  function pairingForm(env2, onPaired) {
    const status = h("div", { class: "code-status", attrs: { role: "status", "aria-live": "polite" } });
    const show = (kind, text = "") => {
      status.className = kind === "error" ? "code-status code-error" : "code-status";
      status.replaceChildren(...kind === "busy" ? [icon2("spinner", "spin"), text] : kind === "error" ? [icon2("alert"), text] : []);
    };
    const field = codeField({
      label: t(env2.lang, "pair_label"),
      digitLabel: (n) => t(env2.lang, "pair_digit", { label: t(env2.lang, "pair_label"), n }),
      onComplete: (code) => {
        void (async () => {
          field.setDisabled(true);
          show("busy", t(env2.lang, "pair_checking"));
          const error = await redeemCode(env2, code);
          field.setDisabled(false);
          if (error === null) {
            show(null);
            onPaired();
            return;
          }
          field.clear();
          show("error", error);
          field.focus();
        })();
      }
    });
    return h("div", { class: "pairing" }, field.root, status);
  }

  // src/onboarding/onboarding.ts
  var POLL_MS = 2e3;
  var TEST_CALL_URL = "https://meet.new";
  function mountOnboarding(root, env2) {
    const { lang } = env2;
    const tr = (key, params) => ot(lang, key, params);
    let daemon = null;
    let paired = false;
    let testSeen = false;
    let os = "mac";
    let arch = "arm";
    let unsupported = false;
    let inFlight = null;
    function step(id, n, title, desc, content) {
      const num = h("span", { class: "step-num", attrs: { "aria-hidden": "true" } });
      const status = h("span", { class: "step-status", attrs: { role: "status", "aria-live": "polite" } });
      const body = h(
        "div",
        { class: "step-body" },
        h("div", { class: "step-head" }, h("div", {}, h("div", { class: "step-kicker" }, tr("step", { n })), h("h2", {}, title)), status),
        h("p", { class: "step-desc" }, desc),
        content
      );
      const element = h("li", { class: "step", attrs: { "data-step": id, id } }, h("div", { class: "step-rail" }, num), body);
      return { root: element, num, status, content };
    }
    const installBox = h("div", { class: "install" });
    const osPicker = h("div", { class: "segmented", attrs: { role: "radiogroup", "aria-label": tr("os_label") } });
    for (const value of INSTALL_OSES) {
      const input = h("input", { type: "radio", name: "os", value });
      input.addEventListener("change", () => {
        if (!input.checked) return;
        os = value;
        renderInstall();
      });
      osPicker.append(h("label", {}, input, h("span", {}, tr(`os_${value}`))));
    }
    function renderInstall() {
      for (const input of osPicker.querySelectorAll("input")) input.checked = input.value === os;
      const parts = [];
      if (unsupported) parts.push(h("div", { class: "note warn" }, icon2("alert"), h("div", {}, tr("daemon_note_unsupported"))));
      parts.push(
        h("div", { class: "sub-step" }, h("div", { class: "sub-label" }, h("span", { class: "sub-num" }, "1"), h("span", { class: "sub-text" }, tr("daemon_install"), h("a", { href: UV_URL, target: "_blank", rel: "noopener noreferrer", class: "link" }, tr("daemon_uv"), icon2("external")))), commandLine(env2, installCommand(os, arch))),
        h("div", { class: "sub-step" }, h("div", { class: "sub-label" }, h("span", { class: "sub-num" }, "2"), h("span", { class: "sub-text" }, tr("daemon_setup"))), commandLine(env2, SETUP_COMMAND))
      );
      installBox.replaceChildren(...parts.filter((p) => Boolean(p)));
    }
    const daemonStep = step("daemon", 1, tr("daemon_title"), tr("daemon_desc"), h("div", { class: "step-content" }, h("div", { class: "os-row" }, h("span", { class: "os-label" }, tr("os_label")), osPicker), installBox));
    const pairStep = step(
      "pair",
      2,
      tr("pair_title"),
      tr("pair_desc"),
      h("div", { class: "step-content" }, pairingForm(env2, () => void check()), h("div", { class: "sub-label muted" }, tr("pair_other")), commandLine(env2, PAIR_COMMAND))
    );
    const openCall = h("button", { type: "button", class: "btn btn-primary btn-lg" }, icon2("video"), tr("test_open"));
    openCall.addEventListener("click", () => env2.openTab(TEST_CALL_URL));
    const testStep = step("test", 3, tr("test_title"), tr("test_desc"), h("div", { class: "step-content row-gap" }, openCall, h("span", { class: "muted small" }, tr("test_any"))));
    const reasonOf = (error) => error instanceof Error ? error.message : String(error);
    const settingsError = h("p", { class: "field-error", hidden: true, attrs: { role: "alert" } });
    const done = h(
      "section",
      { class: "done", attrs: { role: "status" } },
      h("span", { class: "done-mark" }, icon2("check")),
      h("div", { class: "done-text" }, h("h2", {}, tr("done_title")), h("p", {}, tr("done_desc")), settingsError),
      h("button", { type: "button", class: "btn btn-primary", onclick: () => void openSettings() }, icon2("external"), tr("done_settings"))
    );
    async function openSettings() {
      settingsError.hidden = true;
      try {
        const { api } = await daemonClient(env2);
        env2.openTab(await api.settingsPageUrl());
      } catch (error) {
        settingsError.textContent = tr("settings_open_failed", { reason: reasonOf(error) });
        settingsError.hidden = false;
      }
    }
    const failure = h("div", { class: "note bad ob-error", hidden: true, attrs: { role: "alert" } });
    const main = h(
      "main",
      { class: "ob" },
      h("header", { class: "ob-hero" }, h("span", { class: "ob-mark" }, icon2("logo")), h("h1", {}, tr("title")), h("p", { class: "lede" }, tr("lede"))),
      failure,
      h("ol", { class: "steps" }, daemonStep.root, pairStep.root, testStep.root),
      h("p", { class: "privacy" }, icon2("lock"), tr("privacy"))
    );
    root.replaceChildren(h("div", { class: "ob-top" }, h("span", { class: "brand" }, h("span", { class: "brand-mark" }, icon2("logo")), "pleed")), main);
    renderInstall();
    function setStep(s, n, state, statusText) {
      s.root.dataset.state = state;
      s.num.replaceChildren(state === "ok" ? icon2("check") : state === "fail" ? icon2("x") : String(n));
      const statusIcon = state === "ok" ? icon2("check") : state === "fail" ? icon2("x") : state === "locked" ? icon2("lock") : icon2("spinner", "spin");
      s.status.className = `step-status chip ${state === "ok" ? "good" : state === "fail" ? "bad" : state === "locked" ? "outline" : "accent"}`;
      s.status.replaceChildren(statusIcon, statusText);
      s.content.hidden = state === "ok" || state === "locked";
      if (state === "ok" || state === "locked") s.root.removeAttribute("aria-current");
      else s.root.setAttribute("aria-current", "step");
    }
    function update() {
      const daemonOk = daemon?.kind === "ok";
      if (daemon === null) setStep(daemonStep, 1, "checking", tr("check_checking"));
      else if (daemon.kind === "ok") setStep(daemonStep, 1, "ok", tr("check_daemon_ok", { version: daemon.version ?? "" }));
      else setStep(daemonStep, 1, "fail", daemon.kind === "unreachable" ? tr("check_daemon_fail") : stateText(daemon, lang));
      if (!daemonOk) setStep(pairStep, 2, "locked", tr("check_locked", { n: 1 }));
      else if (paired) setStep(pairStep, 2, "ok", tr("check_pair_ok"));
      else setStep(pairStep, 2, "current", tr("check_pair_wait"));
      const pairOk = daemonOk && paired;
      if (!pairOk) setStep(testStep, 3, "locked", tr("check_locked", { n: 2 }));
      else if (testSeen) setStep(testStep, 3, "ok", tr("check_test_ok"));
      else setStep(testStep, 3, "current", tr("check_test_wait"));
      const allDone = pairOk && testSeen;
      if (allDone && !done.isConnected) main.insertBefore(done, main.querySelector(".privacy"));
      else if (!allDone && done.isConnected) done.remove();
    }
    async function probe() {
      const client = await daemonClient(env2);
      let state;
      let tokenOk = false;
      try {
        state = stateFromHealth(await client.api.health());
        if (state.kind === "ok" && client.paired) {
          try {
            await client.api.extensionConfig();
            tokenOk = true;
          } catch (error) {
            const refused = stateFromError(error);
            if (refused.kind !== "unpaired") state = refused;
          }
        }
      } catch (error) {
        state = stateFromError(error);
      }
      daemon = state;
      paired = tokenOk;
      if (paired) {
        const status = await env2.send({ kind: "get_status" }).catch(() => null);
        if (status?.recording) testSeen = true;
      }
      update();
    }
    function check() {
      inFlight ??= probe().then(
        () => {
          failure.hidden = true;
        },
        (error) => {
          failure.replaceChildren(icon2("alert"), h("div", {}, tr("error_generic", { reason: reasonOf(error) })));
          failure.hidden = false;
        }
      ).finally(() => {
        inFlight = null;
      });
      return inFlight;
    }
    let timer = null;
    const stop = () => {
      if (timer !== null) clearInterval(timer);
      timer = null;
    };
    const start = () => {
      stop();
      timer = setInterval(() => void check(), POLL_MS);
    };
    const onVisibility = () => {
      if (document.visibilityState === "visible") {
        void check();
        start();
      } else {
        stop();
      }
    };
    document.addEventListener("visibilitychange", onVisibility);
    update();
    void env2.platformInfo().then(
      (info) => {
        const system = installOs(info.os);
        unsupported = system === null;
        os = system ?? "mac";
        arch = info.arch;
        renderInstall();
      },
      () => void 0
    );
    if (document.visibilityState === "visible") {
      void check();
      start();
    }
    return {
      check,
      destroy() {
        stop();
        document.removeEventListener("visibilitychange", onVisibility);
      }
    };
  }

  // src/onboarding/main.ts
  var env = chromeEnv();
  document.documentElement.lang = env.lang;
  document.title = ot(env.lang, "page_title");
  mountOnboarding(document.getElementById("app"), env);
})();
