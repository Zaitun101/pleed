"use strict";
(() => {
  // src/shared/protocol.ts
  var PROTOCOL_VERSION = 1;
  var DEFAULT_DAEMON_URL = "http://127.0.0.1:47811";
  var SUPPORTED_PLATFORMS = ["meet", "telemost", "discord", "zoom"];
  function platformOfHost(hostname) {
    const host = hostname.toLowerCase();
    if (host === "meet.google.com") return "meet";
    if (host === "telemost.yandex.ru" || host === "telemost.360.yandex.ru") return "telemost";
    if (host === "discord.com" || host === "ptb.discord.com" || host === "canary.discord.com") return "discord";
    if (host === "zoom.us" || host.endsWith(".zoom.us")) return "zoom";
    return null;
  }

  // src/shared/build.ts
  var DEV_BUILD = "dev";
  var BUILD_ID = true ? "firefox-0944e75de43b" : DEV_BUILD;
  var BUILD_RE = /^(chrome|firefox)-[0-9a-f]{12}$/;
  function buildTarget(build) {
    return BUILD_RE.exec(build)?.[1] ?? null;
  }
  function buildStale(build, bundled) {
    const target = buildTarget(build);
    const theirs = target === null ? void 0 : bundled?.[target];
    return typeof theirs === "string" && buildTarget(theirs) === target && theirs !== build;
  }
  function versionNewer(a, b) {
    const parse = (v) => v && /^\d+(\.\d+)*$/.test(v) ? v.split(".").map(Number) : null;
    const x = parse(a);
    const y = parse(b);
    if (!x || !y) return false;
    for (let i = 0; i < Math.max(x.length, y.length); i++) {
      const d = (x[i] ?? 0) - (y[i] ?? 0);
      if (d !== 0) return d > 0;
    }
    return false;
  }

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
  var clearToken = (store) => store.remove([TOKEN]);
  function withPlatformEnabled(reply, platform, enabled) {
    return withPlatformField(reply, platform, { enabled });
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
  function recorderErrorText(lang, code) {
    const key = `recorder_error_${code}`;
    return t(lang, key in strings[lang] ? key : "recorder_error_unavailable");
  }
  function platformName(platform, lang) {
    const key = `platform_${platform}`;
    return key in strings[lang] ? t(lang, key) : platform;
  }
  function sessionStateText(state, lang) {
    const key = `session_state_${state}`;
    return key in strings[lang] ? t(lang, key) : state;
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

  // src/background/welcome.ts
  var ONBOARDING_PAGE = "onboarding.html";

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
  function kindsOf(origins) {
    const kinds = [];
    for (const origin of origins) {
      const kind = originKind(origin);
      if (kind && !kinds.includes(kind)) kinds.push(kind);
    }
    return kinds;
  }

  // src/shared/install.ts
  var SETUP_COMMAND = "pleed setup";
  var SERVE_COMMAND = "pleed serve";

  // src/shared/recording-choice.ts
  function telemostRoomUrl(url) {
    if (!url) return null;
    const [clean] = url.split(/[?#]/, 1);
    return clean && /^https:\/\/telemost(?:\.360)?\.yandex\.ru\/(?:j|private-join)\/[0-9]{1,32}\/?$/.test(clean) ? clean : null;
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

  // src/popup/popup.ts
  var POLL_MS = 2e3;
  var AFTER_COMMAND_MS = 300;
  function formatElapsed(ms) {
    const total = Math.max(0, Math.floor(ms / 1e3));
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor(total % 3600 / 60);
    const seconds = String(total % 60).padStart(2, "0");
    return hours > 0 ? `${hours}:${String(minutes).padStart(2, "0")}:${seconds}` : `${String(minutes).padStart(2, "0")}:${seconds}`;
  }
  var STATE_KIND = { recording: "accent live", ended: "outline", queued: "outline", processing: "accent", done: "good", failed: "bad" };
  var STATE_ICON = { recording: "dot", processing: "spinner", done: "check", failed: "x", queued: "sessions", ended: "sessions" };
  function chip(label, kind, iconName) {
    return h("span", { class: `chip ${kind}`.trim() }, iconName ? icon2(iconName) : null, label);
  }
  function mountPopup(root, env2) {
    const { lang } = env2;
    const tr = (key, params) => t(lang, key, params);
    let view = null;
    let shownKey = "";
    let inFlight = null;
    let api = null;
    let selected;
    let selectedRoom = null;
    const footerError = h("div", { class: "footer-error", hidden: true, attrs: { role: "alert" } });
    const reasonOf = (error) => error instanceof Error ? error.message : String(error);
    const openSettings = (section) => {
      if (!api) return;
      footerError.hidden = true;
      void api.settingsPageUrl(section).then(
        (url) => {
          env2.openTab(url);
          env2.closeWindow();
        },
        (error) => {
          footerError.textContent = tr("settings_open_failed", { reason: reasonOf(error) });
          footerError.hidden = false;
        }
      );
    };
    const openGuide = (hash = "") => {
      env2.openTab(env2.extensionUrl(`${ONBOARDING_PAGE}${hash}`));
      env2.closeWindow();
    };
    async function pageStatus() {
      const tabId = await env2.activeTabId();
      if (tabId === void 0) return null;
      return await env2.sendToTab(tabId, { kind: "page_status" }) ?? null;
    }
    async function command(message) {
      const tabId = await env2.activeTabId();
      if (tabId !== void 0) await env2.sendToTab(tabId, message);
      setTimeout(() => void refresh(), AFTER_COMMAND_MS);
    }
    async function load() {
      const client = await daemonClient(env2);
      api = client.api;
      let daemon;
      let daemonVersion = null;
      let config = null;
      try {
        const health = await client.api.health();
        daemonVersion = health.version;
        daemon = stateFromHealth(health);
        if (daemon.kind === "ok") {
          if (!client.paired) daemon = { kind: "unpaired" };
          else config = await client.api.extensionConfig();
        }
      } catch (error) {
        daemon = stateFromError(error);
      }
      const ready = daemon.kind === "ok" && config !== null;
      const [page, background, sessions, tabUrl] = await Promise.all([
        // The page records whatever the daemon's state: with a token, a running call is shown (and can be
        // stopped) even offline or when the daemon has just refused the token.
        client.paired ? pageStatus() : null,
        env2.send({ kind: "get_status" }).catch(() => null),
        ready ? client.api.sessions(5).catch(() => null) : null,
        env2.activeTabUrl().catch(() => void 0)
      ]);
      const missing = background?.missingOrigins ?? [];
      const reload = background?.reloadOrigins ?? [];
      const stale = buildStale(env2.buildId ?? BUILD_ID, config?.bundled_builds);
      const room = telemostRoomUrl(tabUrl);
      const guest = ready && room ? await client.api.guestStatus(room).catch(() => null) : null;
      return { daemon, daemonVersion, paired: client.paired, page, lostAudio: background?.lostAudio === true, buildStale: stale, daemonOlder: stale && versionNewer(env2.extensionVersion, daemonVersion), missing, reload, tabPlatform: platformOfUrl(tabUrl), tabUrlHidden: tabUrl === void 0, platforms: config?.platforms ?? null, sessions, room, guest };
    }
    async function refresh() {
      if (inFlight) return inFlight;
      inFlight = (async () => {
        try {
          const next = await load();
          const key = JSON.stringify(next);
          view = next;
          if (key !== shownKey) {
            shownKey = key;
            render(next);
          }
        } catch (error) {
          showFailure(error);
        } finally {
          inFlight = null;
        }
      })();
      return inFlight;
    }
    function topBar() {
      const version = h("span", { class: "version", title: tr("version_title") }, `v${env2.extensionVersion}`);
      return h("header", { class: "top" }, h("span", { class: "brand" }, h("span", { class: "brand-mark" }, icon2("logo")), "pleed"), version);
    }
    function versionsLine(v) {
      return h("div", { class: "versions" }, tr("versions_line", { daemon: v.daemonVersion ?? "?", extension: env2.extensionVersion }));
    }
    function showFailure(error) {
      root.querySelector(".popup-failure")?.remove();
      const note = h("div", { class: "note bad popup-failure", attrs: { role: "alert" } }, icon2("alert"), h("div", {}, tr("error_generic", { reason: reasonOf(error) })));
      const top = root.querySelector(".top");
      if (top) top.after(note);
      else root.replaceChildren(topBar(), note);
      root.removeAttribute("aria-busy");
      shownKey = "";
    }
    function heroShell(tone, mark, label, sub, ...rest) {
      return h(
        "section",
        { class: `hero tone-${tone}`, attrs: { "aria-live": "polite" } },
        h("div", { class: "hero-head" }, h("span", { class: "hero-mark" }, mark), h("div", { class: "hero-text" }, h("div", { class: "hero-label" }, ...label), sub ? h("div", { class: "hero-sub" }, sub) : null)),
        ...rest
      );
    }
    function bigButton(kind, disabled) {
      const label = kind === "record" ? tr("record_button") : tr("stop_button");
      const glyph = kind === "record" ? h("span", { class: "rec-glyph", attrs: { "aria-hidden": "true" } }) : h("span", { class: "stop-glyph", attrs: { "aria-hidden": "true" } });
      const button = h("button", { type: "button", class: `btn btn-xl ${kind === "record" ? "btn-record" : "btn-stop"}`, disabled }, glyph, label);
      button.addEventListener("click", () => {
        button.disabled = true;
        void command({ kind: kind === "record" ? "record_start" : "record_stop" });
      });
      return button;
    }
    function hero(v) {
      const page = v.page;
      if (page?.state === "recording") {
        const timer = page.startedAt !== void 0 ? h("span", { class: "timer", attrs: { role: "timer" } }, formatElapsed(Date.now() - page.startedAt)) : null;
        const title = page.title?.trim() ? page.title : tr("sub_untitled");
        const parts = [heroShell("rec", h("span", { class: "rec-dot" }), [tr("hero_recording"), timer], title, bigButton("stop", false))];
        if (v.daemon.kind === "unreachable") parts.push(offlineFix());
        else if (v.daemon.kind === "unpaired") parts.push(h("div", { class: "card pair-card" }, h("div", { class: "pair-card-text" }, tr("sub_pair_again")), pairingForm(env2, () => void refresh())));
        else if (v.daemon.kind !== "ok") parts.push(h("div", { class: "note warn" }, icon2("alert"), h("div", {}, stateText(v.daemon, lang))));
        return parts;
      }
      switch (v.daemon.kind) {
        case "unpaired":
          return [
            heroShell(
              "pair",
              icon2("link"),
              [tr("hero_pair")],
              tr("sub_pair"),
              pairingForm(env2, () => void refresh()),
              h("a", { href: "#", class: "link", onclick: (e) => (e.preventDefault(), openGuide("#pair")) }, tr("pair_help"))
            )
          ];
        case "unreachable":
          return [heroShell("off", icon2("alert"), [tr("hero_offline")], tr("sub_offline")), offlineFix()];
        case "ok":
          break;
        default: {
          if (page && (page.state === "consent" || page.state === "idle" || page.state === "buffering")) {
            const warning = h("div", { class: "note warn" }, icon2("alert"), h("div", {}, stateText(v.daemon, lang)));
            return [pageHero(page, v), warning, ...v.daemon.kind === "protocol" ? [versionsLine(v)] : []];
          }
          return [heroShell("warn", icon2("alert"), [tr("hero_attention")], stateText(v.daemon, lang), v.daemon.kind === "protocol" ? versionsLine(v) : null)];
        }
      }
      const guestActive = v.guest && v.guest.state !== "stopped" && v.guest.state !== "failed";
      if (v.room && (guestActive || v.platforms?.telemost?.choose_recorder && v.platforms.telemost.enabled && page?.state !== "disabled" && page?.state !== "excluded")) {
        return [choiceHero(v, v.room)];
      }
      return [pageHero(page, v)];
    }
    function choiceHero(v, room) {
      const entry = v.platforms?.telemost;
      if (selectedRoom !== room) {
        selectedRoom = room;
        selected = void 0;
      }
      const guest = v.guest;
      const active = guest && guest.state !== "stopped" && guest.state !== "failed";
      const error = h("div", { class: "field-error", hidden: true, attrs: { role: "alert" } });
      const selector = h(
        "select",
        { attrs: { "aria-label": tr("recorder_choice") } },
        h("option", { value: "guest", disabled: !entry?.guest_available }, tr("recorder_guest")),
        h("option", { value: "personal" }, tr("recorder_personal"))
      );
      selector.value = selected ?? (entry?.guest_available ? "guest" : "personal");
      const button = h("button", { type: "button", class: `btn btn-xl ${active ? "btn-stop" : "btn-record"}` });
      const hint = h("p", { class: "empty-line" });
      function update() {
        const personal = selector.value === "personal";
        hint.textContent = personal ? tr("recorder_notice") : entry?.guest_name ?? "";
        button.textContent = personal ? tr("recorder_confirm") : tr("recorder_invite");
        button.disabled = personal ? v.page?.state !== "choose" : !entry?.guest_available;
      }
      selector.addEventListener("change", () => {
        selected = selector.value === "guest" ? "guest" : "personal";
        error.hidden = true;
        update();
      });
      update();
      if (active) {
        button.textContent = tr("stop_button");
        button.disabled = guest.state === "saving";
      }
      button.addEventListener("click", () => {
        button.disabled = true;
        error.hidden = true;
        void (async () => {
          if (active || selector.value === "guest") {
            await api?.guestCommand(room, !active);
          } else {
            const tab = await env2.activeTabId();
            const reply = tab === void 0 ? void 0 : await env2.sendToTab(tab, { kind: "record_personal" });
            if (!reply?.ok) throw new Error(reply?.error ?? "unavailable");
          }
          setTimeout(() => void refresh(), AFTER_COMMAND_MS);
        })().catch((failure) => {
          error.textContent = recorderErrorText(lang, reasonOf(failure));
          error.hidden = false;
          if (active) button.disabled = false;
          else update();
        });
      });
      const state = guest ? tr(`recorder_${guest.state}`) : tr("recorder_choice");
      return heroShell(
        "ready",
        icon2("check"),
        [state],
        active ? guest.name : guest?.error ? recorderErrorText(lang, guest.error) : null,
        active ? null : selector,
        active ? null : hint,
        button,
        error
      );
    }
    function pageHero(page, v) {
      const platform = page ? platformName(page.platform, lang) : "";
      switch (page?.state) {
        case "consent":
          return heroShell("consent", icon2("about"), [tr("hero_consent")], tr("sub_consent"), bigButton("record", false));
        case "idle":
        case "buffering":
          return heroShell("ready", icon2("check"), [tr("hero_ready")], tr(page.state === "idle" ? "sub_idle" : "sub_buffering"), bigButton("record", false));
        case "disabled":
          return heroShell("ready", icon2("check"), [tr("hero_ready")], tr("sub_disabled", { platform }), bigButton("record", true));
        case "excluded":
          return heroShell("ready", icon2("lock"), [tr("hero_ready")], tr("sub_excluded"), bigButton("record", true));
        case "choose":
          return heroShell("ready", icon2("check"), [tr("recorder_choice")], tr("recorder_error_unavailable"));
        default:
          return heroShell("ready", icon2("check"), [tr("hero_ready")], noAccessText(v) ?? tr("sub_no_call"), bigButton("record", true));
      }
    }
    function noAccessText(v) {
      if (v.page !== null) return null;
      const kinds = kindsOf(v.missing).filter((kind) => kind !== DAEMON_KIND);
      if (kinds.length === 0) return null;
      if (v.tabPlatform !== null) return kinds.includes(v.tabPlatform) ? tr("sub_no_access", { platform: platformName(v.tabPlatform, lang) }) : null;
      return v.tabUrlHidden ? tr("sub_no_access_unknown") : null;
    }
    function reloadHint() {
      const dismiss = h("button", { type: "button", class: "btn btn-ghost btn-icon perms-dismiss", attrs: { "aria-label": tr("perms_dismiss"), title: tr("perms_dismiss") } }, icon2("x"));
      dismiss.addEventListener("click", () => {
        void env2.send({ kind: "dismiss_reload" }).catch(() => void 0).then(() => refresh());
      });
      return h("div", { class: "note perms-granted", attrs: { role: "status" } }, icon2("check"), h("div", { class: "perms-hint-text" }, tr("perms_reload")), dismiss);
    }
    function permissionsCard(missing) {
      const list = kindsOf(missing).map((kind) => kind === DAEMON_KIND ? tr("perms_daemon") : platformName(kind, lang)).join(", ");
      const error = h("div", { class: "field-error", hidden: true, attrs: { role: "alert" } });
      const button = h("button", { type: "button", class: "btn btn-primary perms-allow" }, tr("perms_allow"));
      button.addEventListener("click", () => {
        button.disabled = true;
        error.hidden = true;
        env2.requestPermissions([...missing]).then(
          async (ok) => {
            button.disabled = false;
            shownKey = "";
            if (inFlight) await inFlight;
            await refresh();
          },
          (e) => {
            button.disabled = false;
            error.textContent = tr("perms_failed", { reason: reasonOf(e) });
            error.hidden = false;
          }
        );
      });
      return h(
        "div",
        { class: "note warn perms-card", attrs: { role: "alert" } },
        icon2("alert"),
        h("div", { class: "perms-text" }, h("div", { class: "perms-title" }, tr("perms_title")), h("div", {}, tr("perms_body", { list })), button, error)
      );
    }
    function noticeLine(notice) {
      if (!notice) return null;
      const text = notice.kind === "discord_dropped" ? tr("notice_discord_dropped", { code: notice.code ?? "?" }) : notice.kind === "zoom_blocked" ? tr("notice_zoom_blocked") : tr("recorder_error_device_restriction");
      return h("div", { class: "note warn page-notice", attrs: { role: "status" } }, icon2("alert"), h("div", {}, text));
    }
    function offlineFix() {
      return h(
        "div",
        { class: "fix" },
        h("div", { class: "fix-label" }, tr("fix_start")),
        commandLine(env2, SERVE_COMMAND),
        h("div", { class: "fix-label" }, tr("fix_setup")),
        commandLine(env2, SETUP_COMMAND),
        h("a", { href: "#", class: "link", onclick: (e) => (e.preventDefault(), openGuide()) }, tr("fix_guide"), icon2("external"))
      );
    }
    function platformsCard(platforms) {
      const error = h("div", { class: "field-error", hidden: true });
      const rows = SUPPORTED_PLATFORMS.map((name) => {
        const known = name in platforms;
        const box = h("input", { type: "checkbox", checked: platforms[name]?.enabled !== false, disabled: !known, attrs: { role: "switch" } });
        box.addEventListener("change", () => {
          void (async () => {
            error.hidden = true;
            try {
              if (!api) return;
              const fresh = await api.settings();
              const body = withPlatformEnabled(fresh, name, box.checked);
              if (body) await api.putSettings(body);
              await refresh();
            } catch (e) {
              box.checked = !box.checked;
              error.textContent = tr("settings_failed", { reason: e instanceof Error ? e.message : String(e) });
              error.hidden = false;
            }
          })();
        });
        return h(
          "label",
          { class: "toggle-row" },
          h("span", { class: "platform-logo", attrs: { "aria-hidden": "true" } }, icon2("video")),
          h("span", { class: "toggle-label" }, platformName(name, lang)),
          h("span", { class: "switch" }, box, h("span", { class: "track" }))
        );
      });
      return h("section", { class: "card platforms" }, h("h2", { class: "section-title" }, tr("platforms_title")), ...rows, error);
    }
    function when(ms) {
      const date = new Date(ms);
      const today = (/* @__PURE__ */ new Date()).toDateString() === date.toDateString();
      return today ? date.toLocaleTimeString(lang, { hour: "numeric", minute: "2-digit" }) : date.toLocaleString(lang, { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
    }
    function sessionRow(s) {
      const ended = typeof s.ended_at === "number" ? s.ended_at : null;
      const minutes = ended !== null ? Math.max(1, Math.round((ended - s.created_at) / 6e4)) : null;
      const meta = [when(s.created_at), minutes !== null ? tr("session_minutes", { n: minutes }) : ""].filter(Boolean).join(" \xB7 ");
      const chips = s.excluded ? [chip(tr("session_flag_excluded"), "outline", "lock")] : [
        chip(sessionStateText(s.state, lang), STATE_KIND[s.state] ?? "", STATE_ICON[s.state]),
        s.lost_audio ? chip(tr("session_flag_lost_audio"), "warn") : null,
        s.incomplete ? chip(tr("session_flag_incomplete"), "warn") : null
      ];
      const button = h(
        "button",
        { type: "button", class: "session" },
        h("span", { class: "session-main" }, h("span", { class: "session-title" }, s.title || s.meeting_code || tr("session_untitled")), h("span", { class: "session-meta" }, meta)),
        h("span", { class: "chips" }, ...chips)
      );
      button.addEventListener("click", () => openSettings("sessions"));
      return h("li", {}, button);
    }
    function sessionsCard(sessions) {
      const body = sessions === null ? h("p", { class: "empty-line" }, tr("sessions_failed")) : sessions.length === 0 ? h("p", { class: "empty-line" }, tr("sessions_none")) : h("ul", {}, ...sessions.slice(0, 5).map(sessionRow));
      return h("section", { class: "card sessions" }, h("h2", { class: "section-title" }, tr("sessions_title")), body);
    }
    function footer(v) {
      const ready = v.daemon.kind === "ok" && v.platforms !== null;
      const settings = ready ? h("button", { type: "button", class: "btn btn-ghost", onclick: () => openSettings() }, icon2("external"), tr("settings_button")) : null;
      const help = h("button", { type: "button", class: "btn btn-ghost", onclick: () => openGuide() }, icon2("about"), tr("help_button"));
      const unpair = v.paired ? h(
        "button",
        {
          type: "button",
          class: "btn btn-ghost btn-quiet",
          onclick: () => {
            void (async () => {
              await clearToken(env2.store);
              await env2.send({ kind: "auth_changed" }).catch(() => void 0);
              await refresh();
            })();
          }
        },
        tr("unpair_button")
      ) : null;
      return h("footer", { class: "footer" }, settings, help, h("span", { class: "spacer" }), unpair);
    }
    const built = /* @__PURE__ */ new Map();
    function sections(v) {
      const ready = v.daemon.kind === "ok" && v.platforms !== null;
      return [
        { id: "top", key: env2.extensionVersion, build: () => [topBar()] },
        { id: "perms", key: v.missing, build: () => [v.missing.length > 0 ? permissionsCard(v.missing) : null] },
        { id: "reload", key: v.reload, build: () => [v.reload.length > 0 ? reloadHint() : null] },
        { id: "hero", key: [v.daemon, v.daemonVersion, v.paired, v.page, v.missing, v.tabPlatform, v.tabUrlHidden, v.room, v.guest, v.platforms?.telemost], build: () => hero(v) },
        { id: "notice", key: v.page?.notice ?? null, build: () => [noticeLine(v.page?.notice)] },
        { id: "build", key: [v.buildStale, v.daemonOlder, v.daemonVersion], build: () => [v.buildStale ? h("div", { class: "note warn build-stale", attrs: { role: "status" } }, icon2("alert"), h("div", {}, v.daemonOlder ? tr("note_daemon_older", { daemon: v.daemonVersion ?? "?", extension: env2.extensionVersion }) : tr("note_build_stale"))) : null] },
        { id: "lost", key: v.lostAudio, build: () => [v.lostAudio ? h("div", { class: "note warn" }, icon2("alert"), h("div", {}, tr("note_lost_audio"))) : null] },
        { id: "platforms", key: ready ? v.platforms : null, build: () => [ready ? platformsCard(v.platforms) : null] },
        { id: "sessions", key: ready ? v.sessions : null, build: () => [ready ? sessionsCard(v.sessions) : null] },
        { id: "footer", key: [ready, v.paired], build: () => [footerError, footer(v)] }
      ];
    }
    function render(v) {
      root.querySelector(".popup-failure")?.remove();
      footerError.hidden = true;
      const wanted = [];
      for (const section of sections(v)) {
        const key = JSON.stringify(section.key);
        let entry = built.get(section.id);
        if (!entry || entry.key !== key) {
          entry = { key, nodes: section.build().filter((n) => n !== null) };
          built.set(section.id, entry);
        }
        wanted.push(...entry.nodes);
      }
      const keep = new Set(wanted);
      for (const child of [...root.children]) if (!keep.has(child)) child.remove();
      wanted.forEach((node, i) => {
        if (root.children[i] !== node) root.insertBefore(node, root.children[i] ?? null);
      });
      root.removeAttribute("aria-busy");
    }
    const poll = setInterval(() => void refresh(), POLL_MS);
    const tick = setInterval(() => {
      const timer = root.querySelector(".timer");
      const startedAt = view?.page?.startedAt;
      if (timer && startedAt !== void 0) timer.textContent = formatElapsed(Date.now() - startedAt);
    }, 1e3);
    void refresh();
    return {
      refresh,
      destroy() {
        clearInterval(poll);
        clearInterval(tick);
      }
    };
  }

  // src/popup/main.ts
  var env = chromeEnv();
  document.documentElement.lang = env.lang;
  mountPopup(document.getElementById("app"), env);
})();
