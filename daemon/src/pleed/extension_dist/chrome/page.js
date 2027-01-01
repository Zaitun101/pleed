"use strict";
(() => {
  // src/page/adapters/meet/protobuf.ts
  var MAX_DEPTH = 12;
  var decoder = new TextDecoder("utf-8", { fatal: true });
  var PRINTABLE = /^(?:[^\p{C}\p{Z}]| )*$/u;
  function varint(buf, start) {
    let value = 0;
    let scale = 1;
    for (let i = start; i < buf.length && i < start + 10; i++) {
      const byte = buf[i];
      value += (byte & 127) * scale;
      scale *= 128;
      if (!(byte & 128)) return [value, i + 1];
    }
    return null;
  }
  function parseMessage(buf) {
    const out = /* @__PURE__ */ new Map();
    let i = 0;
    while (i < buf.length) {
      const key = varint(buf, i);
      if (!key) return null;
      i = key[1];
      const field = Math.floor(key[0] / 8);
      const wire = key[0] % 8;
      if (field === 0) return null;
      let value;
      if (wire === 0) {
        const v = varint(buf, i);
        if (!v) return null;
        value = { wire, num: v[0] };
        i = v[1];
      } else if (wire === 2) {
        const len = varint(buf, i);
        if (!len || len[1] + len[0] > buf.length) return null;
        value = { wire, bytes: buf.subarray(len[1], len[1] + len[0]) };
        i = len[1] + len[0];
      } else if (wire === 1 || wire === 5) {
        const size = wire === 1 ? 8 : 4;
        if (i + size > buf.length) return null;
        value = { wire, bytes: buf.subarray(i, i + size) };
        i += size;
      } else {
        return null;
      }
      const values = out.get(field);
      if (values) values.push(value);
      else out.set(field, [value]);
    }
    return out;
  }
  function asString(bytes) {
    let text;
    try {
      text = decoder.decode(bytes);
    } catch {
      return null;
    }
    return PRINTABLE.test(text) ? text : null;
  }
  function strings(message, field) {
    const out = [];
    for (const value of message.get(field) ?? []) {
      if (value.wire !== 2) continue;
      const text = asString(value.bytes);
      if (text) out.push(text);
    }
    return out;
  }
  function* walk(buf, depth = 0) {
    if (depth > MAX_DEPTH) return;
    const message = parseMessage(buf);
    if (!message || message.size === 0) return;
    yield message;
    for (const values of message.values()) {
      for (const value of values) {
        if (value.wire === 2 && value.bytes.length > 1 && asString(value.bytes) === null) {
          yield* walk(value.bytes, depth + 1);
        }
      }
    }
  }

  // src/page/adapters/meet/collections.ts
  var DEVICE_RE = /^spaces\/[^/]+\/devices\/[^/]+$/;
  var CSRC_RE = /^[0-9]+$/;
  var MAX_NAME = 80;
  var AUDIO = 1;
  var plausibleName = (name) => !DEVICE_RE.test(name) && !name.startsWith("http") && name.length <= MAX_NAME;
  function extractFacts(bytes) {
    const facts = { sources: [], users: [] };
    for (const message of walk(bytes)) {
      const device = strings(message, 6)[0];
      const source = strings(message, 4)[0];
      if (device && DEVICE_RE.test(device) && source && CSRC_RE.test(source)) {
        const type = message.get(2)?.[0];
        if (!type || type.wire !== 0 || type.num === AUDIO) facts.sources.push({ source, device });
      }
      const user = strings(message, 1)[0];
      if (user && DEVICE_RE.test(user)) {
        const name = strings(message, 2)[0] ?? strings(message, 29)[0];
        const self = strings(message, 7).length > 0;
        facts.users.push({ device: user, ...name && plausibleName(name) ? { name } : {}, self });
      }
    }
    return facts;
  }
  async function toBytes(data) {
    if (data instanceof ArrayBuffer) return new Uint8Array(data);
    if (ArrayBuffer.isView(data)) return new Uint8Array(data.buffer, data.byteOffset, data.byteLength);
    if (typeof Blob !== "undefined" && data instanceof Blob) return new Uint8Array(await data.arrayBuffer());
    return null;
  }
  function b64encode(bytes) {
    let binary = "";
    for (let i = 0; i < bytes.length; i += 32768) binary += String.fromCharCode(...bytes.subarray(i, i + 32768));
    return btoa(binary);
  }
  function compressionOf(bytes) {
    if (bytes[0] === 31 && bytes[1] === 139) return "gzip";
    if (bytes.length >= 2 && bytes[0] === 120 && (bytes[0] << 8 | bytes[1]) % 31 === 0) return "deflate";
    return null;
  }
  async function inflate(bytes) {
    const format = compressionOf(bytes);
    if (!format || typeof DecompressionStream === "undefined") return { bytes, inflated: false };
    try {
      const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream(format));
      return { bytes: new Uint8Array(await new Response(stream).arrayBuffer()), inflated: true };
    } catch {
      return { bytes, inflated: false };
    }
  }
  var MeetDirectory = class {
    devices = /* @__PURE__ */ new Map();
    owner = /* @__PURE__ */ new Map();
    // CSRC → device
    dirty = /* @__PURE__ */ new Set();
    absorb(facts) {
      for (const { source, device } of facts.sources) {
        const previous = this.owner.get(source);
        if (previous === device) continue;
        if (previous) this.device(previous).sources.delete(source);
        this.owner.set(source, device);
        this.device(device).sources.add(source);
        this.dirty.add(device);
      }
      for (const user of facts.users) {
        const entry = this.device(user.device);
        if (user.name && entry.nameFrom !== "meet") this.setName(user.device, entry, user.name, "meet");
        if (user.self) this.markSelf(user.device, entry);
      }
    }
    /** Forget everything (another meeting). */
    clear() {
      this.devices.clear();
      this.owner.clear();
      this.dirty.clear();
    }
    absorbDom(tiles) {
      for (const tile of tiles) {
        const entry = this.device(tile.device);
        if (tile.name && entry.nameFrom !== "meet") this.setName(tile.device, entry, tile.name, "dom");
        if (tile.self) this.markSelf(tile.device, entry);
      }
    }
    /** Entries changed since the last call. */
    takeChanges() {
      const out = [...this.dirty].flatMap((id) => this.entry(id) ?? []);
      this.dirty.clear();
      return out;
    }
    /** Everything known (for a session that starts after the facts came). */
    snapshot() {
      return [...this.devices.keys()].flatMap((id) => this.entry(id) ?? []);
    }
    device(id) {
      let entry = this.devices.get(id);
      if (!entry) this.devices.set(id, entry = { self: false, sources: /* @__PURE__ */ new Set() });
      return entry;
    }
    setName(id, entry, name, from) {
      entry.nameFrom = from;
      if (entry.name === name) return;
      entry.name = name;
      this.dirty.add(id);
    }
    markSelf(id, entry) {
      if (entry.self) return;
      entry.self = true;
      this.dirty.add(id);
    }
    /** The protocol entry, or null when nothing is known about the device. */
    entry(id) {
      const device = this.devices.get(id);
      if (!device.name && !device.self && device.sources.size === 0) return null;
      const sources = [...device.sources].sort((a, b) => Number(a) - Number(b) || a.localeCompare(b));
      return {
        participant: id,
        ...device.name ? { name: device.name } : {},
        ...device.self ? { is_self: true } : {},
        ...sources.length ? { sources } : {}
      };
    }
  };

  // src/page/adapters/meet/csrc.ts
  var ACTIVE_MS = 300;
  var CSRC_POLL_MS = 40;
  var FRAME_SOURCE_KEEP_MS = 1e4;
  var EPOCH_THRESHOLD = 1e12;
  var isEpochStamp = (ts) => ts >= EPOCH_THRESHOLD;
  var toEpochMs = (ts, timeOrigin) => isEpochStamp(ts) ? ts : timeOrigin + ts;
  function activeSources(sources, clock) {
    const out = [];
    const now = clock.timeOrigin + clock.perfNow();
    for (const { source, timestamp } of sources) {
      if (now - toEpochMs(timestamp, clock.timeOrigin) < ACTIVE_MS) out.push(source);
    }
    return out.sort((a, b) => a - b).map(String);
  }
  var FrameSources = class {
    constructor(perfNow) {
      this.perfNow = perfNow;
    }
    perfNow;
    seen = /* @__PURE__ */ new Map();
    record(sources) {
      const now = this.perfNow();
      for (const source of sources) this.seen.set(source, now);
    }
    getContributingSources() {
      const now = this.perfNow();
      const out = [];
      for (const [source, timestamp] of this.seen) {
        if (now - timestamp > FRAME_SOURCE_KEEP_MS) this.seen.delete(source);
        else out.push({ source, timestamp });
      }
      return out;
    }
  };
  var ActivityTracker = class {
    constructor(report) {
      this.report = report;
    }
    report;
    current = /* @__PURE__ */ new Map();
    poll(lanes, clock) {
      const changes = [];
      for (const lane of lanes) {
        let sources;
        try {
          sources = activeSources(lane.receiver.getContributingSources() ?? [], clock);
        } catch (error) {
          this.report("csrc", error);
          continue;
        }
        const key = sources.join(",");
        if (key === (this.current.get(lane.stream) ?? "")) continue;
        this.current.set(lane.stream, key);
        changes.push({ stream: lane.stream, sources });
      }
      return changes;
    }
    /** The lane is gone: an empty set if someone was audible on it. */
    forget(stream) {
      const was = this.current.get(stream);
      this.current.delete(stream);
      return was ? { stream, sources: [] } : null;
    }
    reset() {
      this.current.clear();
    }
  };

  // src/page/adapters/meet/dom.ts
  var MAX_NAME2 = 80;
  var CODE_RE = /^\/([a-z]{3,4}-[a-z]{4}-[a-z]{3,4})(?:\/|$)/;
  function scanTiles(root) {
    const tiles = [];
    const seen = /* @__PURE__ */ new Set();
    for (const node of Array.from(root.querySelectorAll("[data-participant-id]"))) {
      const el = node;
      const device = el.getAttribute("data-participant-id");
      if (!device || seen.has(device) || !DEVICE_RE.test(device)) continue;
      seen.add(device);
      const name = (el.querySelector("span.notranslate")?.textContent ?? "").trim().slice(0, MAX_NAME2);
      const self = el.hasAttribute("data-self-name") || el.querySelector("[data-self-name]") !== null;
      tiles.push({ device, ...name ? { name } : {}, self });
    }
    return tiles;
  }
  var LEAVE_RE = /leave call|leave meeting|покинуть видеовстречу|покинуть встречу|покинуть звонок|выйти из (?:звонка|встречи)/i;
  var POST_CALL_RE = /\brejoin\b|return to home screen|подключиться снова|присоединиться снова|подключиться повторно|вернуться на главный экран/i;
  var MAX_TEXT_LABEL = 40;
  function callScreen(root) {
    let post = false;
    for (const node of Array.from(root.querySelectorAll('button, [role="button"]'))) {
      const el = node;
      const text = (el.textContent ?? "").trim();
      const label = (el.getAttribute("aria-label") || el.getAttribute("data-tooltip") || (text.length <= MAX_TEXT_LABEL ? text : "")).trim();
      if (!label) continue;
      if (LEAVE_RE.test(label)) return "in_call";
      if (POST_CALL_RE.test(label)) post = true;
    }
    return post ? "ended" : "other";
  }
  function cleanTitle(title, code) {
    const text = title.replace(/\s+/g, " ").trim().replace(/^Meet\s*[-–—]\s*/, "").replace(/\s*[-–—]\s*Google Meet$/, "").trim();
    if (/^(Google )?Meet$/.test(text)) return "";
    if (code && text.toLowerCase() === code.toLowerCase()) return "";
    return text;
  }
  var meetingCode = (pathname) => CODE_RE.exec(pathname)?.[1] ?? "";

  // src/page/adapters/common/mic.ts
  var MicFollower = class {
    constructor(ctx) {
      this.ctx = ctx;
    }
    ctx;
    mic = null;
    count = 0;
    /** The mic track now: a new one replaces (and stops) the stream before it; null stops it. */
    follow(track) {
      if (track === (this.mic?.track ?? null)) return;
      if (this.mic) this.ctx.stopTrack(this.mic.stream);
      this.mic = null;
      if (!track) return;
      this.count++;
      this.mic = { stream: this.count === 1 ? "mic" : `mic${this.count}`, track };
      this.ctx.recordTrack(this.mic.stream, "mic", track);
    }
    /** The stream name being recorded, null when there is none. */
    get current() {
      return this.mic?.stream ?? null;
    }
    /** A mic was recorded in this session (it may be gone now). */
    get everHad() {
      return this.count > 0;
    }
    /** A new session: names start over. Stops nothing: the core closes the old session's recorders. */
    reset() {
      this.mic = null;
      this.count = 0;
    }
  };
  function senderAudioTrack(pcs, report) {
    for (const pc of pcs) {
      try {
        for (const sender of pc.getSenders()) {
          if (sender.track?.kind === "audio" && sender.track.readyState === "live") return sender.track;
        }
      } catch (error) {
        report("mic", error);
      }
    }
    return null;
  }

  // src/page/adapters/meet/lanes.ts
  var TAP_WAIT_MS = 500;
  var Streams = class {
    constructor(ctx, hooks) {
      this.ctx = ctx;
      this.hooks = hooks;
      this.report = hooks.report;
      this.mic = new MicFollower(ctx);
    }
    ctx;
    hooks;
    lanes = [];
    nextLane = 0;
    tracks = /* @__PURE__ */ new WeakSet();
    mic;
    report;
    /** A remote audio track: record it as the next lane. A track seen before is ignored. */
    addLane(receiver, track, mid) {
      if (this.tracks.has(track)) return;
      this.tracks.add(track);
      const lane = { stream: `lane${this.nextLane++}`, receiver, track };
      this.lanes.push(lane);
      track.addEventListener("ended", () => {
        try {
          this.dropLane(lane);
        } catch (error) {
          this.report("lane", error);
        }
      });
      this.ctx.emit({ type: "raw", t: this.ctx.now(), kind: "meet.lane", data: { stream: lane.stream, mid, track: track.id } });
      if (this.ctx.audioTap) this.awaitTap(lane, receiver);
      else this.ctx.recordTrack(lane.stream, "lane", track);
    }
    /** Records the decoded frames if the page takes the receiver's encoded audio soon, else the track. */
    awaitTap(lane, receiver) {
      const tap = this.ctx.audioTap;
      let decided = false;
      let cancel = () => void 0;
      const decide = (tapped, taken) => {
        if (decided) return;
        decided = true;
        clearTimeout(timer);
        cancel();
        this.ctx.emit({ type: "raw", t: this.ctx.now(), kind: "meet.lane_source", data: { stream: lane.stream, source: tapped ? "tap" : "track" } });
        if (tapped) return this.recordTapped(lane, receiver, tapped);
        if (!taken) lane.close = tap.whenTapped(receiver, guarded(() => this.switchToTap(lane, receiver)));
        this.ctx.recordTrack(lane.stream, "lane", lane.track);
      };
      const guarded = (fn) => () => {
        try {
          fn();
        } catch (error) {
          this.report("tap", error);
        }
      };
      const timer = setTimeout(guarded(() => decide(null, false)), TAP_WAIT_MS);
      cancel = tap.whenTapped(receiver, guarded(() => decide(tap.open(receiver), true)));
      if (!decided) {
        lane.close = () => {
          decided = true;
          clearTimeout(timer);
          cancel();
        };
      }
    }
    /** The page took a lane's encoded audio after its recording started on the receiver track (a slow
     *  machine, a lazy setup): that recording stops and the lane goes on as a new stream (`lane0t`)
     *  on the decoded frames. A new name, because a stream name is never reused in a session. */
    switchToTap(lane, receiver) {
      if (!this.lanes.includes(lane)) return;
      const tapped = this.ctx.audioTap?.open(receiver) ?? null;
      if (!tapped) return;
      const from = lane.stream;
      this.hooks.log(`meet: the page took the encoded audio of ${from} after its recording started; the lane goes on from the decoded frames`);
      this.hooks.onLaneGone(from);
      this.ctx.stopTrack(from);
      lane.stream = `${from}t`;
      this.ctx.emit({ type: "raw", t: this.ctx.now(), kind: "meet.lane_source", data: { stream: lane.stream, source: "tap", late: true, from } });
      this.recordTapped(lane, receiver, tapped);
    }
    recordTapped(lane, receiver, tapped) {
      const sources = new FrameSources(this.hooks.perfNow);
      lane.receiver = sources;
      tapped.onFrame = (frame) => sources.record(frame.contributingSources);
      tapped.onDetach = () => void (lane.receiver = receiver);
      lane.close = () => tapped.close();
      this.ctx.recordTrack(lane.stream, "lane", tapped.track);
    }
    /** Lanes whose track is still live. */
    live() {
      return this.lanes.filter((lane) => lane.track.readyState === "live");
    }
    /** The audio track Meet sends: a new one (another microphone) is a new mic stream; a mic no
     *  sender carries any more is stopped, and coming back it is a new stream too. */
    pollMic(pcs) {
      this.mic.follow(senderAudioTrack(pcs, this.report));
    }
    /** True when the call looks left: lanes exist and every live one is `muted` (the browser says no
     *  packets arrive; remote tracks stay unmuted while Meet sends comfort noise, so silence alone is
     *  not this), and the mic that was recorded is gone. */
    quiet() {
      const live = this.live();
      return live.length > 0 && live.every((lane) => lane.track.muted) && this.mic.everHad && this.mic.current === null;
    }
    /** A new session: names start over (they are unique per session). */
    reset() {
      for (const lane of this.lanes) this.closeLane(lane);
      this.lanes = [];
      this.nextLane = 0;
      this.tracks = /* @__PURE__ */ new WeakSet();
      this.mic.reset();
    }
    dropLane(lane) {
      const at = this.lanes.indexOf(lane);
      if (at === -1) return;
      this.lanes.splice(at, 1);
      this.hooks.onLaneGone(lane.stream);
      this.ctx.stopTrack(lane.stream);
      this.closeLane(lane);
    }
    closeLane(lane) {
      const close = lane.close;
      lane.close = void 0;
      try {
        close?.();
      } catch (error) {
        this.report("lane", error);
      }
    }
  };

  // src/page/adapters/meet/sync.ts
  var SYNC_RE = /SyncMeetingSpaceCollections/;
  var BASE64_RE = /^[A-Za-z0-9+/_-]+={0,2}$/;
  function decodeSyncText(text) {
    const compact = text.replace(/\s+/g, "");
    if (!BASE64_RE.test(compact)) return null;
    const standard = compact.replace(/-/g, "+").replace(/_/g, "/").replace(/=+$/, "");
    if (standard.length % 4 === 1) return null;
    try {
      const binary = atob(standard + "=".repeat((4 - standard.length % 4) % 4));
      const bytes = new Uint8Array(binary.length);
      for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
      return bytes;
    } catch {
      return null;
    }
  }
  function urlOf(input) {
    if (typeof input === "string") return input;
    if (input instanceof URL) return input.href;
    const url = input?.url;
    return typeof url === "string" ? url : "";
  }
  function hookSync(win, onText, report, track = () => void 0) {
    const deliver = (text, via) => {
      try {
        onText(text, via);
      } catch (error) {
        report("sync.handler", error);
      }
    };
    const original = win.fetch;
    if (typeof original === "function") {
      win.fetch = function(...args) {
        const result = original.apply(this, args);
        try {
          if (SYNC_RE.test(urlOf(args[0]))) {
            track(
              result.then((response) => response.clone().text()).then((text) => deliver(text, "fetch")).catch((error) => report("sync.read", error))
            );
          }
        } catch (error) {
          report("sync.fetch", error);
        }
        return result;
      };
    }
    const XHR = win.XMLHttpRequest;
    if (typeof XHR === "function") {
      const urls = /* @__PURE__ */ new WeakMap();
      const proto = XHR.prototype;
      const open = proto.open;
      const send = proto.send;
      proto.open = function(...args) {
        try {
          urls.set(this, String(args[1] ?? ""));
        } catch (error) {
          report("sync.xhr", error);
        }
        return open.apply(this, args);
      };
      proto.send = function(...args) {
        try {
          if (SYNC_RE.test(urls.get(this) ?? "")) {
            this.addEventListener("load", () => {
              try {
                if (this.responseType === "" || this.responseType === "text") deliver(this.responseText, "xhr");
              } catch (error) {
                report("sync.xhr", error);
              }
            });
          }
        } catch (error) {
          report("sync.xhr", error);
        }
        return send.apply(this, args);
      };
    }
  }

  // src/page/adapters/meet/index.ts
  var MIC_POLL_MS = 1e3;
  var DOM_POLL_MS = 3e3;
  var NO_MEDIA_MS = 5e3;
  var LEFT_QUIET_MS = 15e3;
  var END_WAIT_MS = 5e3;
  var BACKLOG_MAX_EVENTS = 200;
  var BACKLOG_MAX_CHARS = 2e6;
  var MAX_RAW_TEXT = 2e5;
  function createMeetAdapter(env) {
    let session = null;
    return {
      platform: "meet",
      encodedTap: true,
      matches: (loc) => loc.hostname === "meet.google.com",
      attach: (ctx) => {
        session = new MeetSession(env ?? { win: window }, ctx);
        session.attach();
      },
      idle: () => session?.idle() ?? Promise.resolve()
    };
  }
  var MeetSession = class {
    constructor(env, ctx) {
      this.ctx = ctx;
      this.win = env.win;
      this.log = env.log ?? ((...args) => console.warn("[pleed]", ...args));
      this.activity = new ActivityTracker(this.report);
      this.streams = new Streams(ctx, {
        report: this.report,
        log: this.log,
        onLaneGone: (stream) => this.laneGone(stream),
        perfNow: () => this.clock().perfNow()
      });
    }
    ctx;
    win;
    log;
    logged = /* @__PURE__ */ new Set();
    pcs = /* @__PURE__ */ new Set();
    channels = /* @__PURE__ */ new WeakSet();
    /** Channel messages are handled in arrival order (inflating is async; the latest mapping wins). */
    collectionsQueue = Promise.resolve();
    /** Sync responses being read (`idle` waits for them). */
    reads = /* @__PURE__ */ new Set();
    directory = new MeetDirectory();
    activity;
    streams;
    report = (kind, error) => {
      if (this.logged.has(kind)) return;
      this.logged.add(kind);
      this.log(`meet: ${kind} failed`, error);
    };
    active = false;
    /** The meeting code the directory and the raw backlog belong to. */
    meeting = null;
    title = "";
    quietSince = null;
    leftQuietSince = null;
    /** The meeting code the session started with ("" for a call begun on the new-meeting page). */
    sessionCode = "";
    csrcTimer = null;
    /** Set when this adapter ended a call, until the core has closed it. */
    waitingSince = null;
    waiting = [];
    waitTimer = null;
    backlog = [];
    backlogChars = 0;
    attach() {
      this.ctx.onPeerConnection((pc) => this.guard("peer connection", () => this.watch(pc)));
      hookSync(this.win, (text, via) => this.onSync(text, via), this.report, (work) => {
        this.reads.add(work);
        void work.finally(() => this.reads.delete(work));
      });
      this.win.addEventListener("pagehide", () => this.guard("pagehide", () => this.end("page_closed")));
      setInterval(() => this.guard("mic", () => this.everySecond()), MIC_POLL_MS);
      setInterval(() => this.guard("dom", () => this.everyThreeSeconds()), DOM_POLL_MS);
    }
    guard(kind, fn) {
      try {
        fn();
      } catch (error) {
        this.report(kind, error);
      }
    }
    // ---- peer connections ----------------------------------------------------------------
    watch(pc) {
      const session = this;
      this.pcs.add(pc);
      pc.addEventListener(
        "track",
        (event) => this.guard("track", () => {
          if (event.track?.kind === "audio") this.onRemoteAudio(event.receiver, event.track, event.transceiver?.mid ?? null);
        })
      );
      pc.addEventListener("datachannel", (event) => this.guard("datachannel", () => this.hookChannel(event.channel)));
      const create = pc.createDataChannel;
      if (typeof create === "function") {
        pc.createDataChannel = function(...args) {
          const channel = create.apply(this, args);
          session.guard("datachannel", () => session.hookChannel(channel));
          return channel;
        };
      }
    }
    onRemoteAudio(receiver, track, mid) {
      if (!this.active && this.ctx.sessionId() !== null && this.waitingSince !== null) {
        this.waiting.push({ receiver, track, mid });
        this.waitForCore();
        return;
      }
      const starting = !this.active;
      if (starting) this.begin();
      this.streams.addLane(receiver, track, mid);
      if (starting) this.streams.pollMic(this.pcs);
    }
    /** Starts the new call once the core has closed the previous one (or after a bound). */
    waitForCore() {
      if (this.waitTimer !== null) return;
      this.waitTimer = setInterval(
        () => this.guard("track", () => {
          const since = this.waitingSince ?? 0;
          if (this.ctx.sessionId() !== null && this.ctx.now() - since < END_WAIT_MS) return;
          if (this.waitTimer !== null) clearInterval(this.waitTimer);
          this.waitTimer = null;
          this.waitingSince = null;
          const lanes = this.waiting;
          this.waiting = [];
          for (const lane of lanes) {
            if (lane.track.readyState === "live") this.onRemoteAudio(lane.receiver, lane.track, lane.mid);
          }
        }),
        100
      );
    }
    // ---- session -------------------------------------------------------------------------
    begin() {
      this.checkMeeting();
      this.active = true;
      this.quietSince = null;
      this.leftQuietSince = null;
      this.waitingSince = null;
      this.streams.reset();
      this.activity.reset();
      const code = meetingCode(this.win.location.pathname);
      this.sessionCode = code;
      this.title = this.readTitle();
      this.ctx.startSession({ meeting_code: code, title: this.title });
      const known = this.directory.snapshot();
      this.directory.takeChanges();
      if (known.length) this.ctx.emit({ type: "directory", t: this.ctx.now(), entries: known });
      for (const raw of this.backlog) this.ctx.emit({ type: "raw", t: raw.t, kind: raw.kind, data: raw.data });
      this.backlog = [];
      this.backlogChars = 0;
      this.csrcTimer = setInterval(() => this.guard("csrc", () => this.pollCsrc()), CSRC_POLL_MS);
    }
    end(reason) {
      if (!this.active) return;
      this.active = false;
      if (this.csrcTimer !== null) clearInterval(this.csrcTimer);
      this.csrcTimer = null;
      this.streams.reset();
      this.activity.reset();
      this.waitingSince = this.ctx.now();
      this.ctx.endSession(reason);
    }
    /** Meet is a single-page app: when it moves to another meeting (another code in the path), what
     *  was learnt about the previous one (participants, self device, waiting raw payloads) is
     *  dropped, so a second call never inherits the first call's people. Not during a call. */
    checkMeeting() {
      if (this.active) return;
      const code = meetingCode(this.win.location.pathname);
      if (code === this.meeting) return;
      this.meeting = code;
      this.directory.clear();
      this.backlog = [];
      this.backlogChars = 0;
    }
    readTitle() {
      return cleanTitle(this.win.document.title ?? "", meetingCode(this.win.location.pathname));
    }
    // ---- pollers -------------------------------------------------------------------------
    pollCsrc() {
      const changes = this.activity.poll(this.streams.live(), this.clock());
      if (changes.length) this.ctx.emit({ type: "activity", t: this.ctx.now(), changes });
    }
    /** The clock CSRC stamps are aged on; the emitted `t` stays `ctx.now()` (Date.now(), like chunk t). */
    clock() {
      const perf = this.win.performance;
      return perf ? { timeOrigin: perf.timeOrigin, perfNow: () => perf.now() } : { timeOrigin: 0, perfNow: () => this.ctx.now() };
    }
    laneGone(stream) {
      const change = this.activity.forget(stream);
      if (change) this.ctx.emit({ type: "activity", t: this.ctx.now(), changes: [change] });
    }
    everySecond() {
      for (const pc of this.pcs) if (pc.connectionState === "closed") this.pcs.delete(pc);
      if (!this.active) return;
      this.streams.pollMic(this.pcs);
      this.checkMedia();
    }
    /** Over when no lane is live and no peer connection is (being) connected for a few seconds. */
    checkMedia() {
      if (this.streams.quiet() && callScreen(this.win.document) !== "in_call") {
        const now2 = this.ctx.now();
        this.leftQuietSince ??= now2;
        if (now2 - this.leftQuietSince >= LEFT_QUIET_MS) return this.end("left");
      } else this.leftQuietSince = null;
      const alive = (state) => state === "connected" || state === "connecting";
      if (this.streams.live().length > 0 || [...this.pcs].some((pc) => alive(pc.connectionState))) {
        this.quietSince = null;
        return;
      }
      const now = this.ctx.now();
      this.quietSince ??= now;
      if (now - this.quietSince >= NO_MEDIA_MS) this.end("no_media");
    }
    everyThreeSeconds() {
      this.checkMeeting();
      this.directory.absorbDom(scanTiles(this.win.document));
      this.flushDirectory();
      if (!this.active) return;
      if (callScreen(this.win.document) === "ended") return this.end("left");
      const title = this.readTitle();
      const changed = title !== "" && title !== this.title;
      if (changed) this.title = title;
      const code = this.sessionCode === "" ? meetingCode(this.win.location.pathname) : "";
      if (code) {
        this.sessionCode = code;
        this.meeting = code;
      }
      if (changed || code) {
        this.ctx.emit({ type: "title", t: this.ctx.now(), title: this.title, ...code ? { meeting_code: code } : {} });
      }
    }
    // ---- participant data ----------------------------------------------------------------
    hookChannel(channel) {
      if (!channel || channel.label !== "collections" || this.channels.has(channel)) return;
      this.channels.add(channel);
      channel.addEventListener(
        "message",
        (event) => this.guard("collections", () => {
          const data = event.data;
          this.collectionsQueue = this.collectionsQueue.then(() => this.onCollections(data)).catch((error) => this.report("collections", error));
        })
      );
    }
    /** Resolves when the channel messages and sync responses received so far are handled. */
    async idle() {
      for (; ; ) {
        const queue = this.collectionsQueue;
        await Promise.allSettled([queue, ...this.reads]);
        if (queue === this.collectionsQueue && this.reads.size === 0) return;
      }
    }
    async onCollections(data) {
      this.checkMeeting();
      if (typeof data === "string") {
        this.raw("meet.collections", { text: data.slice(0, MAX_RAW_TEXT) });
        return;
      }
      const bytes = await toBytes(data);
      if (!bytes) return;
      const payload = await inflate(bytes);
      this.directory.absorb(extractFacts(payload.bytes));
      this.raw("meet.collections", { inflated: payload.inflated, b64: b64encode(payload.bytes) });
      this.flushDirectory();
    }
    onSync(text, via) {
      this.checkMeeting();
      const bytes = decodeSyncText(text);
      if (bytes) this.directory.absorb(extractFacts(bytes));
      this.raw("meet.sync", { via, text: text.slice(0, MAX_RAW_TEXT) });
      this.flushDirectory();
    }
    flushDirectory() {
      if (!this.active) return;
      const entries = this.directory.takeChanges();
      if (entries.length) this.ctx.emit({ type: "directory", t: this.ctx.now(), entries });
    }
    /** A raw payload: sent at once during a call, kept (bounded) for the session otherwise. */
    raw(kind, data) {
      const t = this.ctx.now();
      if (this.active) {
        this.ctx.emit({ type: "raw", t, kind, data });
        return;
      }
      const size = (data.text ?? data.b64 ?? "").length;
      this.backlog.push({ t, kind, data, size });
      this.backlogChars += size;
      while (this.backlog.length > BACKLOG_MAX_EVENTS || this.backlogChars > BACKLOG_MAX_CHARS) {
        this.backlogChars -= this.backlog.shift().size;
      }
    }
  };

  // src/page/ws.ts
  var hooked = /* @__PURE__ */ new WeakMap();
  var sockets = /* @__PURE__ */ new WeakMap();
  var foreign = /* @__PURE__ */ new WeakSet();
  function hookWebSockets(win, watch, log) {
    try {
      const existing = hooked.get(win);
      if (existing) {
        existing.watchers.add(watch);
        return;
      }
      const Native = win.WebSocket;
      if (!Native) return;
      if (Native.__pleed) {
        if (!foreign.has(win)) {
          foreign.add(win);
          log("websocket hook not installed: the page's WebSocket is already hooked by another copy of pleed");
        }
        return;
      }
      const state = { watchers: /* @__PURE__ */ new Set([watch]), said: /* @__PURE__ */ new Set() };
      hooked.set(win, state);
      win.WebSocket = hookedClass(Native, state, log);
    } catch (error) {
      log("websocket hook not installed", error);
    }
  }
  function hookedClass(Native, state, log) {
    const guard = (kind, fn) => {
      try {
        fn();
      } catch (error) {
        if (state.said.has(kind)) return;
        state.said.add(kind);
        try {
          log(`websocket tap ${kind} failed`, error);
        } catch {
        }
      }
    };
    class HookedWebSocket extends Native {
      static __pleed = true;
      constructor(...args) {
        super(...args);
        const url = String(args[0]);
        const taps = [];
        for (const watch of state.watchers) {
          guard("watch", () => {
            const tap = watch(url);
            if (tap) taps.push(tap);
          });
        }
        if (taps.length === 0) return;
        const socket = { taps, byPage: false };
        sockets.set(this, socket);
        this.addEventListener("message", (event) => {
          for (const tap of taps) guard("onMessage", () => tap.onMessage?.(event.data));
        });
        this.addEventListener("close", (event) => {
          const { code, reason } = event;
          for (const tap of taps) guard("onClose", () => tap.onClose?.({ code, reason, byPage: socket.byPage }));
        });
      }
      send(...args) {
        super.send(...args);
        const socket = sockets.get(this);
        if (socket) for (const tap of socket.taps) guard("onSend", () => tap.onSend?.(args[0]));
      }
      close(...args) {
        const socket = sockets.get(this);
        const before = socket?.byPage ?? false;
        if (socket) socket.byPage = true;
        try {
          super.close(...args);
          if (socket) for (const tap of socket.taps) guard("onClosing", () => tap.onClosing?.());
        } catch (error) {
          if (socket) socket.byPage = before;
          throw error;
        }
      }
    }
    Object.defineProperty(HookedWebSocket, "name", { value: "WebSocket" });
    return HookedWebSocket;
  }

  // src/page/adapters/telemost/levels.ts
  var FFT_SIZE = 8192;
  function createMixLevels(win) {
    const context = new win.AudioContext();
    const resume = () => {
      if (context.state === "suspended") void context.resume().catch(() => void 0);
    };
    resume();
    const probes = /* @__PURE__ */ new Map();
    const unavailable = /* @__PURE__ */ new Set();
    const samples = new Float32Array(FFT_SIZE);
    const remove = (track, probe) => {
      probes.delete(track);
      probe.source.disconnect();
      if (probe.sink) {
        probe.sink.pause();
        probe.sink.srcObject = null;
      }
    };
    const add = (track) => {
      const stream = new win.MediaStream([track]);
      const source = context.createMediaStreamSource(stream);
      let sink = null;
      try {
        const analyser = context.createAnalyser();
        analyser.fftSize = FFT_SIZE;
        source.connect(analyser);
        sink = win.Audio ? new win.Audio() : null;
        if (sink) {
          sink.muted = true;
          sink.srcObject = stream;
          void sink.play().catch(() => void 0);
        }
        probes.set(track, { source, analyser, sink });
      } catch (error) {
        source.disconnect();
        if (sink) {
          sink.pause();
          sink.srcObject = null;
        }
        throw error;
      }
    };
    return {
      sample(tracks) {
        resume();
        const live = new Set(tracks);
        for (const [track, probe] of probes) if (!live.has(track)) remove(track, probe);
        for (const track of unavailable) if (!live.has(track)) unavailable.delete(track);
        for (const track of live) {
          if (probes.has(track) || unavailable.has(track)) continue;
          try {
            add(track);
          } catch {
            unavailable.add(track);
          }
        }
        const levels = /* @__PURE__ */ new Map();
        if (context.state !== "running") return levels;
        try {
          for (const [track, probe] of probes) {
            probe.analyser.getFloatTimeDomainData(samples);
            let energy = 0;
            for (const sample of samples) energy += sample * sample;
            levels.set(track, Math.sqrt(energy / samples.length));
          }
        } finally {
          samples.fill(0);
        }
        return levels;
      },
      close() {
        for (const [track, probe] of probes) remove(track, probe);
        void context.close().catch(() => void 0);
      }
    };
  }

  // src/page/adapters/telemost/goloom.ts
  var TELEMOST_HOSTS = ["telemost.yandex.ru", "telemost.360.yandex.ru"];
  var TELEMOST_MIX = { signal: "multi", on_lag_ms: 350, off_lag_ms: 1200 };
  var GOLOOM_HOST = /^goloom[a-z0-9-]*\.strm\.yandex\.net$/;
  var isObject = (v) => typeof v === "object" && v !== null && !Array.isArray(v);
  var asArray = (v) => Array.isArray(v) ? v : [];
  var nonEmptyString = (v) => typeof v === "string" && v.length > 0;
  function isGoloomUrl(url) {
    try {
      return GOLOOM_HOST.test(new URL(url).hostname);
    } catch {
      return false;
    }
  }
  function parseGoloom(data) {
    if (typeof data !== "string") return null;
    let parsed;
    try {
      parsed = JSON.parse(data);
    } catch {
      return null;
    }
    if (!isObject(parsed)) return null;
    for (const [kind, body] of Object.entries(parsed)) {
      if (kind !== "uid" && isObject(body)) return { kind, body };
    }
    return null;
  }
  function rosterOf(m) {
    if (m.kind === "updateDescription" || m.kind === "upsertDescription") {
      const upsert = [];
      for (const d of asArray(m.body.description)) {
        if (!isObject(d) || !nonEmptyString(d.id)) continue;
        const name = isObject(d.meta) ? d.meta.name : void 0;
        upsert.push(nonEmptyString(name) ? { id: d.id, name } : { id: d.id });
      }
      return { upsert, remove: [] };
    }
    if (m.kind === "removeDescription") {
      return { upsert: [], remove: asArray(m.body.descriptionId).filter(nonEmptyString) };
    }
    return null;
  }
  var isSlotsConfig = (m) => m.kind === "slotsConfig";
  function slotParticipant(slot) {
    if (!isObject(slot) || "selfView" in slot || "participantScreenSharingByMid" in slot) return null;
    for (const key of ["participant", "participantVideoByMid"]) {
      const v = slot[key];
      if (isObject(v) && nonEmptyString(v.participantId)) return v.participantId;
    }
    return null;
  }
  function speakingOf(m) {
    if (!isSlotsConfig(m)) return null;
    const ids = /* @__PURE__ */ new Set();
    for (const slot of asArray(m.body.slots)) {
      const id = slotParticipant(slot);
      if (id !== null && slot.vad === true) ids.add(id);
    }
    return [...ids].sort();
  }
  function slotCountOf(m) {
    return isSlotsConfig(m) ? asArray(m.body.slots).length : null;
  }
  function selfOf(m) {
    if (m.kind !== "hello" || !nonEmptyString(m.body.participantId)) return null;
    const meta = m.body.participantMeta;
    const name = isObject(meta) ? meta.name : void 0;
    return nonEmptyString(name) ? { id: m.body.participantId, name } : { id: m.body.participantId };
  }
  function isLeave(m) {
    return m.kind === "leaveRoom";
  }
  function roomOf(pathname) {
    return /^\/private-join\/(\d+)(?:\/|$)/.exec(pathname)?.[1] ?? "";
  }

  // src/page/adapters/telemost/index.ts
  var MIC_POLL_MS2 = 1e3;
  var MIX_POLL_MS = 250;
  var QUIET_RMS = 5e-4;
  var AUDIBLE_RMS = 3e-3;
  var SWITCH_CONFIRMATIONS = 2;
  var EXTRA_QUIET_MS = 2e3;
  var MIX_SILENT_MS = 3e3;
  var PROBE_RETRY_MS = 5e3;
  var NO_MEDIA_MS2 = 5e3;
  var END_WAIT_MS2 = 5e3;
  var EXTRA_AUDIO_MID = /^audio_A[B-Z]$/;
  var BACKLOG_MAX = 50;
  function createTelemostAdapter(env) {
    let session = null;
    return {
      platform: "telemost",
      matches: (loc) => TELEMOST_HOSTS.includes(loc.hostname) && loc.pathname.startsWith("/private-join/"),
      attach: (ctx) => {
        session = new TelemostSession(env ?? { win: window }, ctx);
        session.attach();
      },
      recordingStateChanged: (recording) => session?.recordingStateChanged(recording)
    };
  }
  function extra(candidate) {
    return EXTRA_AUDIO_MID.test(candidate.transceiver?.mid ?? "");
  }
  function available(candidate) {
    const { pc, track, transceiver } = candidate;
    const direction = transceiver?.currentDirection;
    return track.readyState === "live" && track.enabled && pc.connectionState !== "closed" && pc.connectionState !== "failed" && direction !== "sendonly" && direction !== "inactive" && direction !== "stopped";
  }
  var receiving = (candidate) => available(candidate) && !candidate.track.muted;
  var preferred = (candidates) => candidates.find((candidate) => candidate.transceiver?.mid === "audio_AA") ?? candidates.find((candidate) => !extra(candidate)) ?? candidates[0];
  function audioMid(candidate) {
    const mid = candidate.transceiver?.mid;
    return mid && /^audio_A[A-Z]$/.test(mid) ? mid : "other";
  }
  var TelemostSession = class {
    constructor(env, ctx) {
      this.ctx = ctx;
      this.win = env.win;
      this.log = env.log ?? ((...args) => console.warn("[pleed]", ...args));
      this.mic = new MicFollower(ctx);
      this.makeMixLevels = env.mixLevels ?? (() => createMixLevels(window));
    }
    ctx;
    win;
    log;
    logged = /* @__PURE__ */ new Set();
    pcs = /* @__PURE__ */ new Set();
    mic;
    makeMixLevels;
    report = (kind, error) => {
      if (this.logged.has(kind)) return;
      this.logged.add(kind);
      this.log(`telemost: ${kind} failed`, error);
    };
    active = false;
    /** The room the roster below belongs to. */
    room = "";
    /** Participant id → display name (kept after `removeDescription`: the transcript needs names). */
    roster = /* @__PURE__ */ new Map();
    self = null;
    /** What the daemon was last sent per participant (JSON), so a directory event carries changes only. */
    sent = /* @__PURE__ */ new Map();
    /** The server's latest idea of who is speaking, and what the current mix lane was told. */
    speaking = [];
    told = [];
    slotCount = null;
    slotsReported = null;
    mix = null;
    mixCount = 0;
    candidates = /* @__PURE__ */ new Map();
    recording = false;
    mixTimer = null;
    levels = null;
    pendingSwitch = null;
    /** Since when remote speech has been reported over a silent mix, and whether that was noted. */
    silent = null;
    probeRetryAt = 0;
    extraSeen = /* @__PURE__ */ new Set();
    backlog = [];
    quietSince = null;
    /** Set when this adapter ended a call, until the core has closed it. */
    waitingSince = null;
    waiting = [];
    waitTimer = null;
    attach() {
      this.ctx.onPeerConnection((pc) => this.guard("peer connection", () => this.watch(pc)));
      hookWebSockets(this.win, (url) => isGoloomUrl(url) ? this.openSocket() : null, this.log);
      this.win.addEventListener("pagehide", () => this.guard("pagehide", () => this.end("page_closed")));
      setInterval(() => this.guard("poll", () => this.everySecond()), MIC_POLL_MS2);
    }
    guard(kind, fn) {
      try {
        fn();
      } catch (error) {
        this.report(kind, error);
      }
    }
    // ---- signalling socket ---------------------------------------------------------------
    /** A goloom socket opened: a new call (or a new room) starts from an empty roster; a reconnect
     *  during a call keeps what it knows (the server sends the snapshot again). A socket for another room while a
     *  call runs ends that call with `left`; the new room becomes a new session. */
    openSocket() {
      const room = roomOf(this.win.location.pathname);
      if (this.active && room !== this.room) this.end("left");
      if (!this.active || room !== this.room) this.forgetCall(room);
      return {
        onMessage: (data) => this.guard("message", () => this.onMessage(data)),
        onSend: (data) => this.guard("send", () => this.onSend(data))
      };
    }
    forgetCall(room) {
      if (this.room && this.room !== room) {
        this.candidates.clear();
        this.extraSeen.clear();
      }
      this.room = room;
      this.roster.clear();
      this.self = null;
      this.sent.clear();
      this.speaking = [];
      this.told = [];
      this.slotCount = null;
      this.backlog = [];
    }
    onMessage(data) {
      const m = parseGoloom(data);
      if (!m) return;
      const roster = rosterOf(m);
      if (roster) {
        for (const entry of roster.upsert) this.roster.set(entry.id, entry.name ?? this.roster.get(entry.id));
        this.flushDirectory();
        return;
      }
      const speaking = speakingOf(m);
      if (speaking) {
        this.speaking = speaking;
        this.slotCount = slotCountOf(m);
        this.reportSlots();
        this.publishActivity();
      }
    }
    onSend(data) {
      const m = parseGoloom(data);
      if (!m) return;
      const self = selfOf(m);
      if (self) {
        this.self = self;
        this.flushDirectory();
      } else if (isLeave(m)) this.end("left");
    }
    // ---- peer connections ----------------------------------------------------------------
    watch(pc) {
      this.pcs.add(pc);
      pc.addEventListener(
        "track",
        (event) => this.guard("track", () => {
          if (event.track?.kind === "audio") this.onRemoteAudio({ track: event.track, pc, transceiver: event.transceiver });
        })
      );
    }
    onRemoteAudio(candidate) {
      const { track, transceiver } = candidate;
      const mid = transceiver?.mid ?? null;
      if (this.ctx.sessionId() !== null && !this.active && this.waitingSince !== null) {
        this.waiting.push(candidate);
        this.waitForCore();
        return;
      }
      const known = this.candidates.get(track);
      if (known) {
        known.transceiver = transceiver;
        known.pc = candidate.pc;
        candidate = known;
      } else {
        this.candidates.set(track, candidate);
        track.addEventListener("ended", () => this.guard("mix", () => this.adoptStandby()));
      }
      if (mid !== null && extra(candidate)) {
        if (!this.extraSeen.has(mid)) {
          this.extraSeen.add(mid);
          this.raw("telemost.extra_audio", { mid });
        }
        return;
      }
      if (!this.active) {
        this.begin(candidate);
        return;
      }
      this.adoptStandby();
    }
    /** Starts the new call once the core has closed the previous one (or after a bound). */
    waitForCore() {
      if (this.waitTimer !== null) return;
      this.waitTimer = setInterval(
        () => this.guard("track", () => {
          if (this.ctx.sessionId() !== null && this.ctx.now() - (this.waitingSince ?? 0) < END_WAIT_MS2) return;
          if (this.waitTimer !== null) clearInterval(this.waitTimer);
          this.waitTimer = null;
          this.waitingSince = null;
          const tracks = this.waiting;
          this.waiting = [];
          for (const candidate of tracks) if (candidate.track.readyState === "live") this.onRemoteAudio(candidate);
        }),
        100
      );
    }
    // ---- session -------------------------------------------------------------------------
    begin(candidate) {
      this.active = true;
      this.quietSince = null;
      this.waitingSince = null;
      this.mic.reset();
      this.mix = null;
      this.mixCount = 0;
      this.pendingSwitch = null;
      this.told = [];
      this.slotsReported = null;
      this.sent.clear();
      this.ctx.startSession({ meeting_code: roomOf(this.win.location.pathname), title: "" });
      this.startMix(candidate);
      this.flushDirectory();
      for (const raw of this.backlog) this.ctx.emit({ type: "raw", t: raw.t, kind: raw.kind, data: raw.data });
      this.backlog = [];
      this.reportSlots();
      this.publishActivity();
      this.mic.follow(senderAudioTrack(this.pcs, this.report));
    }
    recordingStateChanged(recording) {
      this.recording = recording;
      this.pendingSwitch = null;
      this.silent = null;
      if (recording) {
        this.probeRetryAt = 0;
        this.mixTimer ??= setInterval(() => this.guard("mix poll", () => this.pollMix()), MIX_POLL_MS);
        return;
      }
      if (this.mixTimer !== null) clearInterval(this.mixTimer);
      this.mixTimer = null;
      this.closeLevels();
    }
    closeLevels() {
      const levels = this.levels;
      this.levels = null;
      if (levels) this.guard("mix probe close", () => levels.close());
    }
    end(reason) {
      if (!this.active) return;
      this.active = false;
      this.mic.reset();
      this.mix = null;
      this.candidates.clear();
      this.recordingStateChanged(false);
      this.speaking = [];
      this.told = [];
      this.extraSeen.clear();
      this.waitingSince = this.ctx.now();
      this.ctx.endSession(reason);
    }
    // ---- the mix lane --------------------------------------------------------------------
    startMix(candidate) {
      this.mixCount++;
      const stream = this.mixCount === 1 ? "mix" : `mix${this.mixCount}`;
      this.mix = { stream, candidate };
      this.ctx.recordTrack(stream, "lane", candidate.track, void 0, TELEMOST_MIX);
    }
    /** The mix track ended and the page already has another one: record that as the next mix. */
    adoptStandby() {
      if (!this.active || !this.mix || available(this.mix.candidate)) return;
      const standby = preferred([...this.candidates.values()].filter((candidate) => candidate !== this.mix?.candidate && !extra(candidate) && receiving(candidate)));
      if (standby) this.replaceMix(standby, "receiver_unavailable");
    }
    /** One audible lane at a time: an alternative must be receiving and demonstrably louder than
     *  a quiet incumbent. Keep the incumbent through ordinary pauses and whenever both have signal,
     *  except that a regular mix with sound always wins over an extra receiver.
     *  The measurements are private, instantaneous, and only made while recording is permitted. */
    pollMix() {
      if (!this.active || !this.mix) return;
      this.adoptStandby();
      const current = this.mix.candidate;
      const candidates = [...this.candidates.values()];
      const mixConnections = new Set(candidates.filter((candidate) => !extra(candidate)).map((candidate) => candidate.pc));
      const options = candidates.filter((candidate) => available(candidate) && (!extra(candidate) || candidate.pc === current.pc || mixConnections.has(candidate.pc)));
      if (!this.recording || this.ctx.now() < this.probeRetryAt) {
        this.closeLevels();
        this.pendingSwitch = null;
        this.silent = null;
        return;
      }
      let levels;
      try {
        this.levels ??= this.makeMixLevels();
        levels = this.levels.sample(options.map((candidate) => candidate.track));
      } catch (error) {
        this.probeRetryAt = this.ctx.now() + PROBE_RETRY_MS;
        this.closeLevels();
        this.report("mix probe", error);
        return;
      }
      const ownLevel = levels.get(current.track);
      const currentQuiet = !receiving(current) || ownLevel !== void 0 && ownLevel <= QUIET_RMS;
      const remoteSpeaking = this.speaking.some((id) => id !== this.self?.id);
      const audible = options.filter((candidate) => candidate !== current && receiving(candidate) && (!extra(candidate) || remoteSpeaking) && (levels.get(candidate.track) ?? 0) >= AUDIBLE_RMS);
      this.noteSilentMix(current, currentQuiet && remoteSpeaking, options.length, audible.length);
      const regular = extra(current) ? preferred(audible.filter((candidate) => !extra(candidate))) : void 0;
      if (regular) {
        this.replaceMix(regular, "mix_returned");
        return;
      }
      const next = currentQuiet ? preferred(audible) : void 0;
      if (!next) {
        this.pendingSwitch = null;
        return;
      }
      if (this.pendingSwitch?.candidate !== next) this.pendingSwitch = { candidate: next, confirmations: 0, since: this.ctx.now() };
      const pending = this.pendingSwitch;
      pending.confirmations++;
      const quietLongEnough = !extra(next) || this.ctx.now() - pending.since >= EXTRA_QUIET_MS;
      if (pending.confirmations >= SWITCH_CONFIRMATIONS && quietLongEnough) this.replaceMix(next, "quiet_mix");
    }
    /** Raw `telemost.mix_silent`, once per episode: the server says someone else is speaking, but the
     *  selected mix has no sound. Also when there is no receiver to switch to. Technical values only. */
    noteSilentMix(current, silent, receivers, audible) {
      if (!silent || !this.self) {
        this.silent = null;
        return;
      }
      this.silent ??= { since: this.ctx.now(), noted: false };
      if (this.silent.noted || this.ctx.now() - this.silent.since < MIX_SILENT_MS) return;
      this.silent.noted = true;
      this.raw("telemost.mix_silent", { mid: audioMid(current), receiving: receiving(current), receivers, audible });
    }
    replaceMix(candidate, reason) {
      const old = this.mix;
      if (old) this.ctx.stopTrack(old.stream);
      this.told = [];
      this.pendingSwitch = null;
      this.silent = null;
      this.startMix(candidate);
      this.publishActivity();
      if (old && this.recording) {
        this.raw("telemost.mix_switch", { from: audioMid(old.candidate), to: audioMid(candidate), reason });
      }
    }
    /** The speaking set the mix lane has not been told yet (only on change, stamped on arrival). */
    publishActivity() {
      if (!this.active || !this.mix) return;
      const same = this.speaking.length === this.told.length && this.speaking.every((id, i) => id === this.told[i]);
      if (same) return;
      this.told = this.speaking;
      this.ctx.emit({ type: "activity", t: this.ctx.now(), changes: [{ stream: this.mix.stream, sources: [...this.speaking] }] });
    }
    /** Raw `telemost.slots {count}` when the number of slots changes: diagnoses the 12-slot limit. */
    reportSlots() {
      if (!this.active || this.slotCount === null || this.slotCount === this.slotsReported) return;
      this.slotsReported = this.slotCount;
      this.ctx.emit({ type: "raw", t: this.ctx.now(), kind: "telemost.slots", data: { count: this.slotCount } });
    }
    // ---- participants --------------------------------------------------------------------
    entryOf(id) {
      const isSelf = this.self?.id === id;
      const name = this.roster.get(id) ?? (isSelf ? this.self?.name : void 0);
      const base = name === void 0 ? { participant: id } : { participant: id, name };
      return isSelf ? { ...base, sources: [id], is_self: true } : { ...base, sources: [id] };
    }
    /** Sends the participants that are new or changed since the last directory event. */
    flushDirectory() {
      if (!this.active) return;
      const ids = new Set(this.roster.keys());
      if (this.self) ids.add(this.self.id);
      const entries = [];
      for (const id of ids) {
        const entry = this.entryOf(id);
        const json = JSON.stringify(entry);
        if (this.sent.get(id) === json) continue;
        this.sent.set(id, json);
        entries.push(entry);
      }
      if (entries.length) this.ctx.emit({ type: "directory", t: this.ctx.now(), entries });
    }
    /** A diagnostic payload: sent at once during a call, kept (bounded) for the session otherwise. */
    raw(kind, data) {
      const t = this.ctx.now();
      if (this.active) {
        this.ctx.emit({ type: "raw", t, kind, data });
        return;
      }
      this.backlog.push({ t, kind, data });
      if (this.backlog.length > BACKLOG_MAX) this.backlog.shift();
    }
    // ---- pollers -------------------------------------------------------------------------
    everySecond() {
      for (const pc of this.pcs) if (pc.connectionState === "closed") this.pcs.delete(pc);
      for (const [track, candidate] of this.candidates) {
        if (candidate !== this.mix?.candidate && (track.readyState !== "live" || candidate.pc.connectionState === "closed")) {
          this.candidates.delete(track);
        }
      }
      if (!this.active) return;
      this.adoptStandby();
      this.mic.follow(senderAudioTrack(this.pcs, this.report));
      this.checkMedia();
    }
    /** Over when the mix is gone and no peer connection is (being) connected for a few seconds. */
    checkMedia() {
      const alive = (state) => state === "connected" || state === "connecting";
      if (this.mix?.candidate.track.readyState === "live" || [...this.pcs].some((pc) => alive(pc.connectionState))) {
        this.quietSince = null;
        return;
      }
      const now = this.ctx.now();
      this.quietSince ??= now;
      if (now - this.quietSince >= NO_MEDIA_MS2) this.end("no_media");
    }
  };

  // src/page/adapters/discord/dom.ts
  var AVATAR_ID = /\/(?:avatars|users)\/(\d{17,20})\//;
  var NAME_SELECTOR = '[class*="username"], [class*="name_"]';
  var AVATAR_CANDIDATES = 'img[src], [style*="avatars"]';
  var DEFAULT_AVATAR = /\/embed\/avatars\//;
  var MAX_ANCESTORS = 4;
  var MAX_TEXT = 100;
  var clean = (text) => (text ?? "").replace(/\s+/g, " ").trim().slice(0, MAX_TEXT).trim();
  function avatarUrlOf(el) {
    const src = el.getAttribute("src");
    if (src !== null && el.tagName === "IMG") return src;
    return /url\(\s*(?:&quot;|["']?)([^"')]+)/.exec(el.getAttribute("style") ?? "")?.[1] ?? "";
  }
  var isAvatar = (el) => {
    const url = avatarUrlOf(el);
    return AVATAR_ID.test(url) || DEFAULT_AVATAR.test(url);
  };
  function scanNames(root) {
    const avatars = [...root.querySelectorAll(AVATAR_CANDIDATES)].filter(isAvatar);
    const found = /* @__PURE__ */ new Map();
    for (const avatar of avatars) {
      const userId = AVATAR_ID.exec(avatarUrlOf(avatar))?.[1];
      if (userId === void 0 || found.has(userId)) continue;
      let container = avatar.parentElement;
      for (let depth = 0; container !== null && depth < MAX_ANCESTORS; depth++, container = container.parentElement) {
        const held = avatars.filter((a) => container.contains(a)).length;
        if (held !== 1) break;
        const label = container.querySelector(NAME_SELECTOR);
        if (label === null) continue;
        const name = clean(label.textContent);
        if (name !== "") found.set(userId, name);
        break;
      }
    }
    return [...found].map(([userId, name]) => ({ userId, name }));
  }
  function channelTitle(root, serverId, channelId) {
    const wanted = [`/channels/${serverId}/${channelId}`, `/channels/@me/${channelId}`];
    for (const link of root.querySelectorAll("a[href]")) {
      const href = link.getAttribute("href") ?? "";
      if (!wanted.some((w) => href.endsWith(w))) continue;
      const text = clean(link.textContent);
      if (text !== "") return text;
    }
    return "";
  }

  // src/page/adapters/discord/voice.ts
  var DISCORD_HOSTS = ["discord.com", "ptb.discord.com", "canary.discord.com"];
  var VOICE_HOST_SUFFIX = ".discord.media";
  var SNOWFLAKE = /^\d{5,20}$/;
  var STREAM_ID = /^(?<userId>\d{5,20})-(?<ssrc>\d+)$/;
  var isObject2 = (v) => typeof v === "object" && v !== null && !Array.isArray(v);
  var snowflake = (v) => typeof v === "string" && SNOWFLAKE.test(v) ? v : null;
  var wholeNumber = (v) => typeof v === "number" && Number.isInteger(v) && v >= 0 ? v : null;
  function isVoiceUrl(url) {
    try {
      return new URL(url).hostname.toLowerCase().endsWith(VOICE_HOST_SUFFIX);
    } catch {
      return false;
    }
  }
  function parseVoiceFrame(data) {
    if (typeof data !== "string") return null;
    let parsed;
    try {
      parsed = JSON.parse(data);
    } catch {
      return null;
    }
    if (!isObject2(parsed)) return null;
    const op = wholeNumber(parsed.op);
    if (op === null) return null;
    return { op, d: isObject2(parsed.d) ? parsed.d : {} };
  }
  function identityOf(f) {
    if (f.op !== 0) return null;
    const serverId = snowflake(f.d.server_id);
    const channelId = snowflake(f.d.channel_id);
    if (serverId === null || channelId === null) return null;
    const userId = snowflake(f.d.user_id);
    return userId === null ? { serverId, channelId } : { serverId, channelId, userId };
  }
  function resumeOf(f) {
    return f.op === 7 ? snowflake(f.d.server_id) : null;
  }
  function speakingOf2(f) {
    if (f.op !== 5) return null;
    const userId = snowflake(f.d.user_id);
    const ssrc = wholeNumber(f.d.ssrc);
    const speaking = wholeNumber(f.d.speaking);
    if (userId === null || ssrc === null || speaking === null) return null;
    return { userId, ssrc, speaking };
  }
  function connectedOf(f) {
    if (f.op !== 11 || !Array.isArray(f.d.user_ids)) return null;
    return f.d.user_ids.map(snowflake).filter((id) => id !== null);
  }
  function disconnectedOf(f) {
    return f.op === 13 ? snowflake(f.d.user_id) : null;
  }
  function userOfStreamId(id) {
    const g = STREAM_ID.exec(id)?.groups;
    if (!g?.userId || !g.ssrc) return null;
    const ssrc = Number(g.ssrc);
    return Number.isSafeInteger(ssrc) ? { userId: g.userId, ssrc } : null;
  }
  function meetingCode2(c) {
    return c.serverId === c.channelId ? `@me/${c.channelId}` : `${c.serverId}/${c.channelId}`;
  }

  // src/page/adapters/discord/index.ts
  var POLL_MS = 1e3;
  var CONTINUE_MS = 3e3;
  var NAMES_MS = 3e3;
  var END_WAIT_MS3 = 5e3;
  var BACKLOG_MAX2 = 50;
  var CALL_REGION_SELECTOR = '[class*="voiceCallWrapper"], [class*="callContainer"], [class*="videoGrid"]';
  function createDiscordAdapter(env) {
    let session = null;
    return {
      platform: "discord",
      matches: (loc) => DISCORD_HOSTS.includes(loc.hostname),
      attach: (ctx) => {
        session = new DiscordSession(env ?? { win: window, document }, ctx);
        session.attach();
      }
    };
  }
  var isDead = (pc) => pc.connectionState === "closed" || pc.connectionState === "failed";
  var sameCall = (a, b) => a.serverId === b.serverId && a.channelId === b.channelId;
  var DiscordSession = class {
    constructor(env, ctx) {
      this.ctx = ctx;
      this.win = env.win;
      this.doc = env.document ?? document;
      this.log = env.log ?? ((...args) => console.warn("[pleed]", ...args));
      this.mic = new MicFollower(ctx);
    }
    ctx;
    win;
    doc;
    log;
    logged = /* @__PURE__ */ new Set();
    mic;
    report = (kind, error) => {
      if (this.logged.has(kind)) return;
      this.logged.add(kind);
      this.log(`discord: ${kind} failed`, error);
    };
    active = false;
    callPc = null;
    callSocket = null;
    /** The close code of the call socket when the server (not the page) closed it; null otherwise. */
    dropped = null;
    extraPcSaid = false;
    /** Where this call is and who we are: the latest client op 0. */
    identity = null;
    /** The identity the running session started with (null until one is known). */
    sessionIdentity = null;
    title = "";
    /** Every user id the call has shown (op 11, track owners); kept after they leave: transcripts need names. */
    known = /* @__PURE__ */ new Set();
    names = /* @__PURE__ */ new Map();
    /** What the daemon was last sent per participant (JSON), so a directory event carries changes only. */
    sent = /* @__PURE__ */ new Map();
    users = /* @__PURE__ */ new Map();
    streamCount = 0;
    /** Participant tracks that arrived before the session started. */
    held = [];
    backlog = [];
    continueTimer = null;
    /** Set when this adapter ended a call, until the core has closed it. */
    waitingSince = null;
    waitTimer = null;
    attach() {
      this.ctx.onPeerConnection((pc) => this.guard("peer connection", () => this.watch(pc)));
      hookWebSockets(this.win, (url) => isVoiceUrl(url) ? this.openSocket() : null, this.log);
      this.win.addEventListener("pagehide", () => this.guard("pagehide", () => this.pageClosed()));
      setInterval(() => this.guard("poll", () => this.everySecond()), POLL_MS);
      setInterval(() => this.guard("names", () => this.readDom()), NAMES_MS);
    }
    guard(kind, fn) {
      try {
        fn();
      } catch (error) {
        this.report(kind, error);
      }
    }
    // ---- voice socket --------------------------------------------------------------------
    /** A voice socket opened: the first one is the call's; one opened while it is open is Go Live's. */
    openSocket() {
      if (this.callSocket !== null) return null;
      const socket = { ignored: false };
      this.callSocket = socket;
      this.dropped = null;
      if (!this.active && this.continueTimer === null) this.forgetCall();
      return {
        onMessage: (data) => this.guard("message", () => this.onMessage(socket, data)),
        onSend: (data) => this.guard("send", () => this.onSend(socket, data)),
        // The page's close() frees the call slot at once: its close event comes after the handshake, and Discord opens
        // the next call socket (channel switch, reconnect) before that. What the closing socket still says is not the call's.
        onClosing: () => this.guard("closing", () => {
          socket.ignored = true;
          if (this.callSocket !== socket) return;
          this.callSocket = null;
          this.dropped = null;
        }),
        onClose: ({ code, byPage }) => this.guard("close", () => {
          if (this.callSocket !== socket) return;
          this.callSocket = null;
          this.dropped = byPage ? null : code;
        })
      };
    }
    forgetCall() {
      this.identity = null;
      this.known.clear();
      this.names.clear();
      this.backlog = [];
    }
    onSend(socket, data) {
      if (socket.ignored) return;
      const frame = parseVoiceFrame(data);
      if (!frame) return;
      const identity = identityOf(frame);
      if (identity) {
        this.onIdentity(identity);
        return;
      }
      const resumed = resumeOf(frame);
      if (resumed !== null && this.identity !== null && resumed !== this.identity.serverId) {
        socket.ignored = true;
        this.report("resume of another server", resumed);
      }
    }
    onIdentity(next) {
      this.identity = next;
      if (!this.active) return;
      if (this.sessionIdentity === null) {
        this.sessionIdentity = next;
        return;
      }
      if (sameCall(this.sessionIdentity, next)) return;
      this.cancelContinue();
      this.forgetCall();
      this.identity = next;
      this.end("left");
      this.tryStart();
    }
    onMessage(socket, data) {
      if (socket.ignored) return;
      const frame = parseVoiceFrame(data);
      if (!frame) return;
      const speaking = speakingOf2(frame);
      if (speaking) {
        this.raw("discord.voice", { op: 5, user_id: speaking.userId, ssrc: speaking.ssrc });
        return;
      }
      const connected = connectedOf(frame);
      if (connected) {
        for (const id of connected) {
          this.known.add(id);
          this.raw("discord.voice", { op: 11, user_id: id });
        }
        this.flushDirectory();
        return;
      }
      const left = disconnectedOf(frame);
      if (left !== null) {
        this.raw("discord.voice", { op: 13, user_id: left });
        this.dropUser(left);
      }
    }
    // ---- peer connection -----------------------------------------------------------------
    watch(pc) {
      if (this.callPc !== null && !isDead(this.callPc)) {
        if (!this.extraPcSaid) {
          this.extraPcSaid = true;
          this.raw("discord.extra_pc", {});
        }
        return;
      }
      this.callPc = pc;
      pc.addEventListener("track", (event) => this.guard("track", () => this.onTrack(pc, event)));
      pc.addEventListener("connectionstatechange", () => this.guard("pc state", () => this.onPcState(pc)));
      if (this.continueTimer !== null) this.cancelContinue();
      this.tryStart();
    }
    onPcState(pc) {
      if (pc !== this.callPc) return;
      if (pc.connectionState === "connected") this.tryStart();
      else if (isDead(pc)) this.callEnded();
    }
    onTrack(pc, event) {
      if (pc !== this.callPc || event.track?.kind !== "audio") return;
      const owner = userOfStreamId(event.streams?.[0]?.id ?? "");
      if (owner === null) return;
      this.known.add(owner.userId);
      if (this.active) {
        this.recordUser(owner.userId, event.track);
        this.flushDirectory();
        return;
      }
      if (!this.held.some((h) => h.track === event.track)) this.held.push({ userId: owner.userId, track: event.track });
      this.tryStart();
    }
    // ---- session -------------------------------------------------------------------------
    /** Starts when the call connection is connected or has delivered a participant track. */
    tryStart() {
      if (this.active || this.callPc === null || isDead(this.callPc)) return;
      if (this.callPc.connectionState === "connected" || this.held.length > 0) this.begin();
    }
    begin() {
      if (this.ctx.sessionId() !== null && this.waitingSince !== null) {
        this.waitForCore();
        return;
      }
      this.active = true;
      this.waitingSince = null;
      this.mic.reset();
      this.users.clear();
      this.streamCount = 0;
      this.sent.clear();
      this.sessionIdentity = this.identity;
      const id = this.identity;
      this.title = id ? channelTitle(this.doc, id.serverId, id.channelId) : "";
      this.ctx.startSession({ meeting_code: id ? meetingCode2(id) : "", title: this.title });
      const held = this.held;
      this.held = [];
      for (const { userId, track } of held) {
        if (track.readyState === "live") this.guard("track", () => this.recordUser(userId, track));
      }
      this.readNames();
      this.flushDirectory();
      for (const raw of this.backlog) this.ctx.emit({ type: "raw", t: raw.t, kind: raw.kind, data: raw.data });
      this.backlog = [];
      this.mic.follow(senderAudioTrack(this.callPc ? [this.callPc] : [], this.report));
    }
    /** Starts the new call once the core has closed the previous one (or after a bound). */
    waitForCore() {
      if (this.waitTimer !== null) return;
      this.waitTimer = setInterval(
        () => this.guard("start", () => {
          if (this.ctx.sessionId() !== null && this.ctx.now() - (this.waitingSince ?? 0) < END_WAIT_MS3) return;
          if (this.waitTimer !== null) clearInterval(this.waitTimer);
          this.waitTimer = null;
          this.waitingSince = null;
          this.tryStart();
        }),
        100
      );
    }
    end(reason) {
      if (this.callPc !== null && isDead(this.callPc)) this.callPc = null;
      this.held = [];
      if (!this.active) return;
      this.active = false;
      this.mic.reset();
      this.users.clear();
      this.sessionIdentity = null;
      this.waitingSince = this.ctx.now();
      this.ctx.endSession(reason);
    }
    pageClosed() {
      this.cancelContinue();
      this.end("page_closed");
    }
    /** The call connection closed or failed: the call goes on only if a connection for it appears soon. */
    callEnded() {
      this.held = [];
      if (!this.active) {
        this.callPc = null;
        return;
      }
      for (const { stream } of this.users.values()) this.ctx.stopTrack(stream);
      this.users.clear();
      if (this.continueTimer === null) this.continueTimer = setTimeout(() => this.guard("end", () => this.leave()), CONTINUE_MS);
    }
    /** No new connection came: the call is over. A server-closed voice socket is told to the popup. */
    leave() {
      this.continueTimer = null;
      const code = this.dropped;
      this.end("left");
      if (code !== null) this.ctx.notice("discord_dropped", code);
    }
    cancelContinue() {
      if (this.continueTimer !== null) clearTimeout(this.continueTimer);
      this.continueTimer = null;
    }
    // ---- participant streams -------------------------------------------------------------
    /** `track` is `userId`'s stream now: a new track replaces the one before it; the same track again is nothing. */
    recordUser(userId, track) {
      const current = this.users.get(userId);
      if (current?.track === track) return;
      if (current) this.ctx.stopTrack(current.stream);
      this.users.delete(userId);
      const stream = `p${this.streamCount++}`;
      this.ctx.recordTrack(stream, "participant", track, userId);
      this.users.set(userId, { stream, track });
      track.addEventListener("ended", () => this.guard("track end", () => this.dropUser(userId, track)));
    }
    /** The user left (op 13) or their track ended (`track` given): stop their stream if it is still the current one. */
    dropUser(userId, track) {
      const current = this.users.get(userId);
      if (!current || track !== void 0 && current.track !== track) return;
      this.users.delete(userId);
      this.ctx.stopTrack(current.stream);
    }
    // ---- participants --------------------------------------------------------------------
    entryOf(id) {
      const name = this.names.get(id);
      const base = name === void 0 ? { participant: id } : { participant: id, name };
      return id === this.sessionIdentity?.userId ? { ...base, is_self: true } : base;
    }
    /** Sends the participants that are new or changed since the last directory event. */
    flushDirectory() {
      if (!this.active) return;
      const ids = new Set(this.known);
      if (this.sessionIdentity?.userId) ids.add(this.sessionIdentity.userId);
      const entries = [];
      for (const id of ids) {
        const entry = this.entryOf(id);
        const json = JSON.stringify(entry);
        if (this.sent.get(id) === json) continue;
        this.sent.set(id, json);
        entries.push(entry);
      }
      if (entries.length) this.ctx.emit({ type: "directory", t: this.ctx.now(), entries });
    }
    /** The call UI's regions, else the whole document (unverified selector: see CALL_REGION_SELECTOR). The first region to show a user names them. */
    readNames() {
      const regions = [...this.doc.querySelectorAll(CALL_REGION_SELECTOR)];
      const found = /* @__PURE__ */ new Map();
      for (const root of regions.length > 0 ? regions : [this.doc]) {
        for (const { userId, name } of scanNames(root)) if (!found.has(userId)) found.set(userId, name);
      }
      for (const [userId, name] of found) this.names.set(userId, name);
    }
    /** Every few seconds: names (a rename shows up as a directory upsert) and a title that was not there at the start. */
    readDom() {
      if (!this.active) return;
      this.readNames();
      this.flushDirectory();
      const id = this.sessionIdentity;
      if (this.title === "" && id) {
        const title = channelTitle(this.doc, id.serverId, id.channelId);
        if (title !== "") {
          this.title = title;
          this.ctx.emit({ type: "title", t: this.ctx.now(), title });
        }
      }
    }
    /** A diagnostic payload: sent at once during a call, kept (bounded) for the session otherwise. */
    raw(kind, data) {
      const t = this.ctx.now();
      if (this.active) {
        this.ctx.emit({ type: "raw", t, kind, data });
        return;
      }
      this.backlog.push({ t, kind, data });
      if (this.backlog.length > BACKLOG_MAX2) this.backlog.shift();
    }
    // ---- poller --------------------------------------------------------------------------
    everySecond() {
      const pc = this.callPc;
      if (pc === null) return;
      if (isDead(pc)) {
        if (this.active && this.continueTimer === null) this.callEnded();
        return;
      }
      this.tryStart();
      if (this.active) this.mic.follow(senderAudioTrack([pc], this.report));
    }
  };

  // src/page/adapters/zoom/rwg.ts
  var RWG_EVENTS = { ROSTER: 7937, ACTIVE_SPEAKERS: 12033, MEDIA_NEGOTIATION: 32769, MEDIA_ACTION: 32770 };
  var WHITELIST = new Set(Object.values(RWG_EVENTS));
  var isObject3 = (v) => typeof v === "object" && v !== null && !Array.isArray(v);
  var asArray2 = (v) => Array.isArray(v) ? v : [];
  function parseFrame(data) {
    if (typeof data !== "string") return null;
    let parsed;
    try {
      parsed = JSON.parse(data);
    } catch {
      return null;
    }
    if (!isObject3(parsed)) return null;
    const evt = parsed.evt;
    if (typeof evt !== "number" || !WHITELIST.has(evt)) return null;
    const body = parsed.body;
    return isObject3(body) ? { evt, body } : null;
  }
  function parseRwg(data) {
    return parseFrame(data);
  }
  function parseRtChannel(data) {
    return parseFrame(data);
  }
  function userIdOf(v) {
    if (typeof v === "string" && /^\d{1,16}$/.test(v)) v = Number(v);
    return typeof v === "number" && Number.isFinite(v) && Number.isInteger(v) && v >= 0 ? v : null;
  }
  function nodeKey(userId) {
    const n = userIdOf(userId);
    return n === null ? null : String(Math.floor(n / 1024) * 1024);
  }
  function isShareAudio(userId) {
    return Math.floor(userId / 512) % 2 === 1;
  }
  var NAME_DECODER = new TextDecoder("utf-8", { fatal: true });
  function decodeName(dn2) {
    if (typeof dn2 !== "string" || dn2.length === 0) return void 0;
    try {
      const bin = atob(dn2);
      const bytes = Uint8Array.from(bin, (c) => c.charCodeAt(0));
      const name = NAME_DECODER.decode(bytes).trim();
      return name.length > 0 ? name : void 0;
    } catch {
      return void 0;
    }
  }
  function rosterEntries(list) {
    const out = [];
    for (const e of asArray2(list)) {
      if (!isObject3(e)) continue;
      const id = nodeKey(e.id);
      if (id === null) continue;
      const name = decodeName(e.dn2);
      out.push(name === void 0 ? { id } : { id, name });
    }
    return out;
  }
  function rosterOf2(m) {
    if (m.evt !== RWG_EVENTS.ROSTER) return null;
    const remove = [];
    for (const e of asArray2(m.body.remove)) {
      const id = isObject3(e) ? nodeKey(e.id) : null;
      if (id !== null) remove.push(id);
    }
    return { upsert: [...rosterEntries(m.body.add), ...rosterEntries(m.body.update)], remove };
  }
  function activeSpeakersOf(m) {
    if (m.evt !== RWG_EVENTS.ACTIVE_SPEAKERS) return null;
    const out = [];
    for (const key of ["asn1", "asn2", "asn3"]) {
      const n = userIdOf(m.body[key]);
      if (n === null || n === 0) continue;
      const k = nodeKey(n);
      if (k !== null && !out.includes(k)) out.push(k);
    }
    return out;
  }
  function associateLists(body) {
    const lists = [];
    if (Array.isArray(body.associate)) lists.push(body.associate);
    for (const v of Object.values(body)) {
      if (isObject3(v) && Array.isArray(v.associate)) lists.push(v.associate);
    }
    return lists;
  }
  function associationsOf(m) {
    if (m.evt !== RWG_EVENTS.MEDIA_NEGOTIATION && m.evt !== RWG_EVENTS.MEDIA_ACTION) return null;
    const lists = associateLists(m.body);
    if (lists.length === 0) return null;
    const out = [];
    for (const a of lists.flat()) {
      if (!isObject3(a)) continue;
      const mid = typeof a.mid === "string" && a.mid.length > 0 ? a.mid : typeof a.mid === "number" && Number.isFinite(a.mid) ? String(a.mid) : null;
      if (mid === null) continue;
      const u = a.user_id;
      const user = isObject3(u) && u.is_current !== false ? nodeKey(u.node_id) : null;
      out.push({ mid, user });
    }
    return out;
  }
  function userOfStreamId2(id) {
    if (typeof id !== "string") return null;
    let decoded;
    try {
      decoded = decodeURIComponent(id);
    } catch {
      return null;
    }
    const head = decoded.split("+")[0] ?? "";
    if (!/^\d+$/.test(head)) return null;
    const n = userIdOf(head);
    const user = nodeKey(n);
    return n === null || user === null ? null : { user, shareAudio: isShareAudio(n) };
  }

  // src/page/adapters/zoom/mode.ts
  var WASM_AUDIO_CHANNEL = /^ZoomWebclientAudioDataChannel$/;
  var RT_CHANNEL = "rt_channel";
  var WASM_ENERGY_MS = 3e3;
  var ModeTracker = class {
    live = { webrtc1: 0, webrtc2: 0 };
    /** The latest evidence, whichever kind; with per-user tracks live this is only a fallback. */
    latest = "unknown";
    /** Gate-open milliseconds since the last WebRTC evidence. */
    energyMs = 0;
    lastAt = 0;
    lastOpen = false;
    /** A DataChannel was created by the page. */
    dataChannel(label, _now) {
      if (label === RT_CHANNEL) this.webrtcEvidence("webrtc2");
      else if (WASM_AUDIO_CHANNEL.test(label)) this.latest = "wasm";
    }
    /** The number of live per-user remote audio tracks, by stack. Call whenever it changes. */
    userTracks(live, _now) {
      this.live = { webrtc1: live.webrtc1, webrtc2: live.webrtc2 };
      if (live.webrtc1 > 0) this.webrtcEvidence("webrtc1");
      else if (live.webrtc2 > 0) this.webrtcEvidence("webrtc2");
    }
    /** The playback tap's gate state at `now`: open = Zoom's mixed playout has sound. Call on every gate sample. */
    playbackEnergy(open, now) {
      if (this.lastOpen && !this.hasLiveTracks && now > this.lastAt) this.energyMs += now - this.lastAt;
      this.lastAt = now;
      this.lastOpen = open;
      if (this.energyMs >= WASM_ENERGY_MS) this.latest = "wasm";
    }
    get mode() {
      if (this.live.webrtc1 > 0) return "webrtc1";
      if (this.live.webrtc2 > 0) return "webrtc2";
      return this.latest;
    }
    get hasLiveTracks() {
      return this.live.webrtc1 > 0 || this.live.webrtc2 > 0;
    }
    webrtcEvidence(mode) {
      this.latest = mode;
      this.energyMs = 0;
    }
  };
  var watchers = /* @__PURE__ */ new WeakMap();
  function hookDataChannels(win, onChannel, log) {
    try {
      const proto = win.RTCPeerConnection?.prototype;
      const original = proto?.createDataChannel;
      if (!proto || typeof original !== "function") return;
      const existing = watchers.get(proto);
      if (existing) {
        existing.add(onChannel);
        return;
      }
      const callbacks = /* @__PURE__ */ new Set([onChannel]);
      watchers.set(proto, callbacks);
      proto.createDataChannel = function(...args) {
        const channel = original.apply(this, args);
        for (const callback of callbacks) {
          try {
            callback(String(args[0]), channel);
          } catch (error) {
            safeLog(log, "datachannel tap failed", error);
          }
        }
        return channel;
      };
    } catch (error) {
      safeLog(log, "datachannel hook not installed", error);
    }
  }
  function safeLog(log, ...args) {
    try {
      log(...args);
    } catch {
    }
  }

  // src/page/adapters/zoom/audio.ts
  var ANALYSER_FFT = 2048;
  var installed = /* @__PURE__ */ new WeakMap();
  function hookAudioGraph(win, hooks, log) {
    try {
      const proto = win.AudioNode?.prototype;
      const nativeConnect = proto?.connect;
      const nativeDisconnect = proto?.disconnect;
      if (!proto || typeof nativeConnect !== "function" || typeof nativeDisconnect !== "function") return;
      const existing = installed.get(proto);
      if (existing) {
        existing.hooks.add(hooks);
        return;
      }
      const state = {
        hooks: /* @__PURE__ */ new Set([hooks]),
        edges: /* @__PURE__ */ new WeakMap(),
        feeders: /* @__PURE__ */ new WeakMap(),
        tapped: /* @__PURE__ */ new WeakMap(),
        taps: /* @__PURE__ */ new WeakMap(),
        failed: /* @__PURE__ */ new WeakSet(),
        mics: /* @__PURE__ */ new WeakSet(),
        own: /* @__PURE__ */ new WeakSet(),
        said: /* @__PURE__ */ new Set()
      };
      installed.set(proto, state);
      const isA = (value, ctor) => (
        // eslint-disable-line @typescript-eslint/no-unsafe-function-type
        typeof ctor === "function" && value instanceof ctor
      );
      const isWorklet = (value) => isA(value, win.AudioWorkletNode);
      const isGain = (value) => isA(value, win.GainNode);
      const guard = (kind, fn) => {
        try {
          fn();
        } catch (error) {
          if (state.said.has(kind)) return;
          state.said.add(kind);
          try {
            log(`audio tap ${kind} failed`, error);
          } catch {
          }
        }
      };
      const each = (kind, call) => {
        for (const h of state.hooks) guard(kind, () => call(h));
      };
      const isPlaybackTarget = (target) => isA(target, win.AudioDestinationNode) || isA(target, win.MediaStreamAudioDestinationNode) && !state.own.has(target);
      const addEdge = (from, to, output) => {
        const edges = state.edges.get(from) ?? [];
        if (edges.some((e) => e.to === to && e.output === output)) return;
        state.edges.set(from, [...edges, { to, output }]);
        if (!isGain(to)) return;
        const feeders = state.feeders.get(to) ?? /* @__PURE__ */ new Set();
        state.feeders.set(to, feeders.add(from));
      };
      const dropEdges = (from, args) => {
        const edges = state.edges.get(from) ?? [];
        const [target, second] = args;
        const gone = (e) => {
          if (target === void 0) return true;
          if (typeof target === "number") return e.output === target;
          return e.to === target && (typeof second !== "number" || e.output === second);
        };
        const kept = edges.filter((e) => !gone(e));
        state.edges.set(from, kept);
        for (const { to } of edges) if (!kept.some((e) => e.to === to)) state.feeders.get(to)?.delete(from);
      };
      const playingOutput = (node, seen = /* @__PURE__ */ new Set()) => {
        seen.add(node);
        for (const { to, output } of state.edges.get(node) ?? []) {
          if (!isGain(to)) return output;
          if (!seen.has(to) && playingOutput(to, seen) !== null) return output;
        }
        return null;
      };
      const workletsBehind = (node, seen = /* @__PURE__ */ new Set()) => {
        if (seen.has(node)) return [];
        seen.add(node);
        if (isWorklet(node)) return [node];
        return [...state.feeders.get(node) ?? []].flatMap((feeder) => workletsBehind(feeder, seen));
      };
      const newTap = (context) => new ContextTap(context, nativeConnect, nativeDisconnect, state.own, (tap, sources) => {
        if (state.taps.get(context) === tap) state.taps.delete(context);
        for (const source of sources) state.tapped.delete(source);
      });
      const attach = (node, output) => {
        try {
          const running = state.taps.get(node.context);
          const tap = running ?? newTap(node.context);
          tap.feed(node, output);
          state.tapped.set(node, { tap, output });
          if (running) return;
          state.taps.set(node.context, tap);
          tap.onGone = () => each("onPlaybackGone", (h) => h.onPlaybackGone(tap));
          each("onPlayback", (h) => h.onPlayback(tap));
        } catch (error) {
          state.failed.add(node);
          throw error;
        }
      };
      const follow = (node) => {
        const output = playingOutput(node);
        const current = state.tapped.get(node);
        if (output === null) state.failed.delete(node);
        if (output === (current?.output ?? null)) return;
        if (current) {
          state.tapped.delete(node);
          current.tap.unfeed(node);
        }
        if (output !== null && !state.failed.has(node)) attach(node, output);
      };
      const followAll = (worklets) => {
        for (const worklet of worklets) guard("build", () => follow(worklet));
      };
      proto.connect = function(...args) {
        const result = nativeConnect.apply(this, args);
        if (state.own.has(this)) return result;
        const target = args[0];
        if (isWorklet(this) || isGain(this)) {
          guard("connect", () => {
            if (!isGain(target) && !isPlaybackTarget(target)) return;
            addEdge(this, target, typeof args[1] === "number" ? args[1] : 0);
            followAll(workletsBehind(this));
          });
        } else if (isA(this, win.MediaStreamAudioSourceNode) && !state.mics.has(this)) {
          state.mics.add(this);
          guard("mic", () => {
            const track = this.mediaStream.getAudioTracks()[0];
            if (track) each("onMicSource", (h) => h.onMicSource(track));
          });
        }
        return result;
      };
      proto.disconnect = function(...args) {
        nativeDisconnect.apply(this, args);
        if (state.own.has(this) || !state.edges.has(this)) return;
        guard("disconnect", () => {
          dropEdges(this, args);
          followAll(workletsBehind(this));
        });
      };
    } catch (error) {
      try {
        log("audio hook not installed", error);
      } catch {
      }
    }
  }
  var ContextTap = class {
    constructor(context, nativeConnect, nativeDisconnect, own, released) {
      this.context = context;
      this.nativeConnect = nativeConnect;
      this.nativeDisconnect = nativeDisconnect;
      this.released = released;
      this.sink = context.createMediaStreamDestination();
      this.analyser = context.createAnalyser();
      this.analyser.fftSize = ANALYSER_FFT;
      own.add(this.sink);
      own.add(this.analyser);
      const track = this.sink.stream.getAudioTracks()[0];
      if (!track) throw new Error("the tap's stream has no audio track");
      this.track = track;
      context.addEventListener("statechange", this.onState);
    }
    context;
    nativeConnect;
    nativeDisconnect;
    released;
    track;
    onGone = () => void 0;
    sink;
    analyser;
    samples = new Float32Array(ANALYSER_FFT);
    sources = /* @__PURE__ */ new Set();
    open = true;
    onState = () => {
      if (this.context.state === "closed") this.gone();
    };
    /** Adds a playing worklet. Throws, with nothing of it left connected, when the browser refuses. */
    feed(node, output) {
      this.sources.add(node);
      try {
        this.nativeConnect.call(node, this.sink, output);
        this.nativeConnect.call(node, this.analyser, output);
      } catch (error) {
        this.sources.delete(node);
        this.detach(node);
        if (this.sources.size === 0) this.release();
        throw error;
      }
    }
    /** The worklet stopped playing; with the last one the tap is gone. */
    unfeed(node) {
      if (!this.sources.delete(node)) return;
      this.detach(node);
      if (this.sources.size === 0) this.gone();
    }
    level() {
      if (!this.open) return 0;
      this.analyser.getFloatTimeDomainData(this.samples);
      let sum = 0;
      for (const sample of this.samples) sum += sample * sample;
      return Math.sqrt(sum / this.samples.length);
    }
    close() {
      this.release();
    }
    gone() {
      if (this.release()) this.onGone();
    }
    detach(node) {
      for (const target of [this.sink, this.analyser]) {
        try {
          this.nativeDisconnect.call(node, target);
        } catch {
        }
      }
    }
    /** Frees our nodes and track and forgets the tap; true the first time. */
    release() {
      if (!this.open) return false;
      this.open = false;
      this.context.removeEventListener("statechange", this.onState);
      const sources = [...this.sources];
      this.sources.clear();
      for (const node of sources) this.detach(node);
      try {
        this.track.stop();
      } catch {
      }
      this.released(this, sources);
      return true;
    }
  };

  // src/page/adapters/zoom/gate.ts
  var ZOOM_GATE_RMS = 0.015;
  var ZOOM_GATE_HOLD_MS = 700;
  var EnergyGate = class {
    constructor(threshold = ZOOM_GATE_RMS, holdMs = ZOOM_GATE_HOLD_MS) {
      this.threshold = threshold;
      this.holdMs = holdMs;
    }
    threshold;
    holdMs;
    lastLoud = Number.NEGATIVE_INFINITY;
    /** Feed one level sample taken at `now` (ms); returns whether the gate is open. */
    update(rms, now) {
      if (rms >= this.threshold) this.lastLoud = now;
      return now - this.lastLoud < this.holdMs;
    }
  };

  // src/page/adapters/zoom/dom.ts
  var ACTIVE_SELECTORS = [".speaker-active-container__wrap", '[class*="video-frame--active"]'];
  var NAME_SELECTORS = [".video-avatar__avatar-footer", '[class*="avatar-name"]', '[class*="display-name"]'];
  var BOT_WALL_TEXTS = [/automated bots aren.t allowed/i, /detected you may be a bot/i, /must use zoom rtms/i];
  var FOOTER_SELECTOR = '[class*="footer"]';
  var AUDIO_BUTTON_SELECTORS = ["button.join-audio-container__btn", '[class*="join-audio-container"] button[aria-label]'];
  var MUTED_LABEL = /^(?:unmute(?!d)|включить\s+(?:звук|микрофон)|вкл\.?\s*(?:звук|микрофон))/i;
  var UNMUTED_LABEL = /^(?:mute(?!d)|(?:выключить|отключить)\s+(?:звук|микрофон)|(?:выкл|откл)\.?\s*(?:звук|микрофон))/i;
  var OTHERS_LABEL = /\b(?:all|everyone)\b|всем|всех|участник/i;
  var PARTICIPANTS_BUTTON_SELECTOR = '#participant button[aria-label], button[aria-label*="participants list" i]';
  var NOT_A_NAME = '[role="alert"]';
  var NOT_TOOLBAR = '[class*="participants"], [class*="avatar"]';
  var SELF_SUFFIX = /\s*\((?:you|me|я)\)\s*$/i;
  var MEETING_PATH = /^\/wc\/(?:(\d+)\/(?:join|start)|join\/(\d+))\/?$/;
  var MAX_TEXT2 = 100;
  var squash = (text) => (text ?? "").replace(/\s+/g, " ").trim();
  var cap = (text) => text.slice(0, MAX_TEXT2).trim();
  var hasSelfSuffix = (text) => SELF_SUFFIX.test(text);
  var withoutSelfSuffix = (text) => text.replace(SELF_SUFFIX, "");
  function labelIn(scope) {
    for (const selector of NAME_SELECTORS) {
      for (const label of scope.querySelectorAll(selector)) {
        if (label.querySelector(NOT_A_NAME) !== null) continue;
        const text = squash(label.textContent);
        if (text !== "") return text;
      }
    }
    return "";
  }
  function activeSpeakerName(root) {
    for (const selector of ACTIVE_SELECTORS) {
      for (const tile of root.querySelectorAll(selector)) {
        const name = cap(withoutSelfSuffix(labelIn(tile) || squash(tile.getAttribute("aria-label"))));
        if (name !== "") return name;
      }
    }
    return null;
  }
  function selfName(root) {
    for (const selector of NAME_SELECTORS) {
      for (const label of root.querySelectorAll(selector)) {
        const text = squash(label.textContent);
        if (!hasSelfSuffix(text)) continue;
        const name = cap(withoutSelfSuffix(text));
        if (name !== "") return name;
      }
    }
    return null;
  }
  function labelState(label) {
    if (OTHERS_LABEL.test(label)) return null;
    if (MUTED_LABEL.test(label)) return true;
    if (UNMUTED_LABEL.test(label)) return false;
    return null;
  }
  function micMuted(root) {
    for (const selector of AUDIO_BUTTON_SELECTORS) {
      const button = root.querySelector(selector);
      if (button !== null) return labelState(squash(button.getAttribute("aria-label")));
    }
    let state = null;
    for (const button of root.querySelectorAll(`${FOOTER_SELECTOR} button[aria-label]`)) {
      if (button.closest(NOT_TOOLBAR) !== null) continue;
      const found = labelState(squash(button.getAttribute("aria-label")));
      if (found === null) continue;
      if (state !== null && state !== found) return null;
      state = found;
    }
    return state;
  }
  function soundJoined(root) {
    if (micMuted(root) !== null) return true;
    return AUDIO_BUTTON_SELECTORS.some((selector) => root.querySelector(selector) !== null) ? false : null;
  }
  function participantCount(root) {
    for (const button of root.querySelectorAll(PARTICIPANTS_BUTTON_SELECTOR)) {
      const count = /(\d+)/.exec(button.getAttribute("aria-label") ?? "")?.[1];
      if (count !== void 0) return Number(count);
    }
    return null;
  }
  function meetingId(pathname) {
    const m = MEETING_PATH.exec(pathname);
    return m?.[1] ?? m?.[2] ?? "";
  }
  var HIDDEN_TEXT = /* @__PURE__ */ new Set(["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE"]);
  var SHOW_ELEMENT_AND_TEXT = 1 | 4;
  var FILTER_ACCEPT = 1;
  var FILTER_REJECT = 2;
  var FILTER_SKIP = 3;
  function shownText(scope) {
    const doc = scope.ownerDocument ?? scope;
    const walker = doc.createTreeWalker(scope, SHOW_ELEMENT_AND_TEXT, {
      acceptNode: (node) => node.nodeType === 1 ? HIDDEN_TEXT.has(node.tagName) ? FILTER_REJECT : FILTER_SKIP : FILTER_ACCEPT
    });
    let text = "";
    for (let node = walker.nextNode(); node !== null; node = walker.nextNode()) text += node.nodeValue ?? "";
    return text;
  }
  function botWall(root) {
    const scope = "body" in root ? root.body ?? null : root;
    const text = scope === null ? "" : shownText(scope);
    return BOT_WALL_TEXTS.some((pattern) => pattern.test(text));
  }

  // src/page/adapters/zoom/index.ts
  var ZOOM_ASN_MIX = { signal: "single", on_lag_ms: 500, off_lag_ms: ZOOM_GATE_HOLD_MS };
  var ZOOM_DOM_MIX = { signal: "single", on_lag_ms: 800, off_lag_ms: ZOOM_GATE_HOLD_MS };
  var POLL_MS2 = 1e3;
  var GATE_MS = 100;
  var FLAG_MS = 250;
  var CONTINUE_MS2 = 3e3;
  var NO_SIGNAL_MS = 1e4;
  var NO_SOUND_MS = 12e3;
  var STAY_MS = 10 * 6e4;
  var BUTTON_GONE_MS = 3e3;
  var END_WAIT_MS4 = 5e3;
  var BACKLOG_MAX3 = 50;
  var MAX_SAMPLE_MS = 1e3;
  var MIC_SOURCES_MAX = 8;
  var isZoomHost = (hostname) => hostname === "zoom.us" || hostname.endsWith(".zoom.us");
  function isZoomSocket(url) {
    try {
      return isZoomHost(new URL(url).hostname);
    } catch {
      return false;
    }
  }
  function createZoomAdapter(env) {
    let session = null;
    return {
      platform: "zoom",
      matches: (loc) => isZoomHost(loc.hostname) && loc.pathname.startsWith("/wc/") && !loc.pathname.startsWith("/wc/home"),
      attach: (ctx) => {
        session = new ZoomSession(env ?? { win: window, document }, ctx);
        session.attach();
      }
    };
  }
  function asnKey(value) {
    const key = nodeKey(value);
    return key === null || key === "0" ? null : key;
  }
  var isLive = (track) => track.readyState === "live";
  var sameList = (a, b) => a.length === b.length && a.every((x, i) => x === b[i]);
  var ZoomSession = class {
    constructor(env, ctx) {
      this.ctx = ctx;
      this.win = env.win;
      this.doc = env.document ?? document;
      this.log = env.log ?? ((...args) => console.warn("[pleed]", ...args));
      this.mic = new MicFollower(ctx);
    }
    ctx;
    win;
    doc;
    log;
    logged = /* @__PURE__ */ new Set();
    mic;
    modes = new ModeTracker();
    pcs = /* @__PURE__ */ new Set();
    report = (kind, error) => {
      if (this.logged.has(kind)) return;
      this.logged.add(kind);
      this.log(`zoom: ${kind} failed`, error);
    };
    // ---- what the frame knows (kept across sessions) --------------------------------------
    mode = "unknown";
    /** WebRTC 1.0: each user's latest remote track. */
    userTracks = /* @__PURE__ */ new Map();
    /** WebRTC 2.0: each mid's latest remote track. */
    midTracks = /* @__PURE__ */ new Map();
    /** WebRTC 2.0: mid → user (null: unbound). */
    midUsers = /* @__PURE__ */ new Map();
    /** The peer connection each per-user track came from. */
    trackPcs = /* @__PURE__ */ new WeakMap();
    /** Node key → display name (kept after removal: the transcript needs names). */
    roster = /* @__PURE__ */ new Map();
    rosterSeen = false;
    /** Users seen on the wire (tracks, bindings) that the roster may not name. */
    seen = /* @__PURE__ */ new Set();
    /** DOM names no single roster entry has: `name:<name>` → name. */
    domNames = /* @__PURE__ */ new Map();
    conferenceSockets = /* @__PURE__ */ new Set();
    /** Playouts (one per audio context) that are live, oldest first, each with its own energy gate. */
    taps = [];
    gates = /* @__PURE__ */ new Map();
    /** The playout that is recorded and gated. */
    tap = null;
    playoutsSaid = false;
    open = false;
    lastSample = 0;
    /** The latest `asn1` (node key) and whether any 12033 arrived in this frame. */
    asn1 = null;
    asnSeen = false;
    flagSpeaker = null;
    /** The page's own getUserMedia audio tracks, and the microphone sources Zoom connected into its graph. */
    userMedia = /* @__PURE__ */ new WeakSet();
    micSources = [];
    wallSaid = false;
    /** Milliseconds the user has been in the call's sound with nothing to record. */
    unheardMs = 0;
    buttonGoneMs = 0;
    lastSoundCheck = 0;
    soundMissing = false;
    backlog = [];
    // ---- the session ----------------------------------------------------------------------
    active = false;
    userStreams = /* @__PURE__ */ new Map();
    laneStreams = /* @__PURE__ */ new Map();
    streamCount = 0;
    laneCount = 0;
    mix = null;
    mixCount = 0;
    selfId = null;
    /** What the daemon was last sent per participant (JSON), so a directory event carries changes only. */
    sent = /* @__PURE__ */ new Map();
    shareSaid = false;
    noSignalSaid = /* @__PURE__ */ new Set();
    /** The playouts that were live when the last session ended: they do not start a new one. */
    endedTaps = /* @__PURE__ */ new Set();
    quietSince = null;
    continueTimer = null;
    /** Set when this adapter ended a call, until the core has closed it. */
    waitingSince = null;
    waitTimer = null;
    attach() {
      this.ctx.onPeerConnection((pc) => this.guard("peer connection", () => this.watch(pc)));
      hookWebSockets(this.win, (url) => isZoomSocket(url) ? this.openSocket() : null, this.log);
      hookDataChannels(this.win, (label, channel) => this.guard("datachannel", () => this.onDataChannel(label, channel)), this.log);
      hookAudioGraph(
        this.win,
        {
          onPlayback: (tap) => this.guard("playback", () => this.onPlayback(tap)),
          onPlaybackGone: (tap) => this.guard("playback", () => this.onPlaybackGone(tap)),
          onMicSource: (track) => this.guard("mic source", () => this.onMicSource(track))
        },
        this.log
      );
      hookUserMedia(this.win, (track) => this.userMedia.add(track), this.log);
      this.win.addEventListener("pagehide", () => this.guard("pagehide", () => this.end("page_closed")));
      this.lastSoundCheck = this.ctx.now();
      setInterval(() => this.guard("gate", () => this.sampleGate()), GATE_MS);
      setInterval(() => this.guard("flag", () => this.readFlag()), FLAG_MS);
      setInterval(() => this.guard("poll", () => this.everySecond()), POLL_MS2);
    }
    guard(kind, fn) {
      try {
        fn();
      } catch (error) {
        this.report(kind, error);
      }
    }
    // ---- conference socket and rt_channel -------------------------------------------------
    openSocket() {
      const socket = { conference: false };
      return {
        onMessage: (data) => this.guard("message", () => this.onSocketMessage(socket, data)),
        onClose: () => this.guard("close", () => this.onSocketClose(socket))
      };
    }
    onSocketMessage(socket, data) {
      const m = parseRwg(data);
      if (!m) return;
      if (!socket.conference) {
        socket.conference = true;
        this.conferenceSockets.add(socket);
        this.cancelContinue();
      }
      this.onConference(m);
    }
    /** The conference socket closed: the call goes on only if a new one shows up soon. */
    onSocketClose(socket) {
      if (!this.conferenceSockets.delete(socket)) return;
      if (this.conferenceSockets.size > 0 || !this.active || this.continueTimer !== null) return;
      this.continueTimer = setTimeout(
        () => this.guard("end", () => {
          this.continueTimer = null;
          if (this.conferenceSockets.size === 0) this.end("left");
        }),
        CONTINUE_MS2
      );
    }
    cancelContinue() {
      if (this.continueTimer !== null) clearTimeout(this.continueTimer);
      this.continueTimer = null;
    }
    onDataChannel(label, channel) {
      this.modes.dataChannel(label, this.ctx.now());
      this.updateMode();
      if (label !== RT_CHANNEL) return;
      channel.addEventListener(
        "message",
        (event) => this.guard("rt_channel", () => {
          const m = parseRtChannel(event.data);
          if (m) this.onConference(m);
        })
      );
    }
    /** A whitelisted frame (roster, active speakers, mid bindings); its body is read through the parser's helpers only. */
    onConference(m) {
      const roster = rosterOf2(m);
      if (roster) {
        for (const entry of roster.upsert) this.roster.set(entry.id, entry.name ?? this.roster.get(entry.id));
        this.rosterSeen = true;
        if (this.active) this.flushDirectory();
        else this.begin();
        return;
      }
      if (activeSpeakersOf(m)) {
        this.asnSeen = true;
        this.asn1 = asnKey(m.body.asn1);
        this.raw("zoom.active_speakers", { asn1: this.asn1, asn2: asnKey(m.body.asn2), asn3: asnKey(m.body.asn3) });
        this.publishMix();
        return;
      }
      const bindings = associationsOf(m);
      if (!bindings) return;
      for (const { mid, user } of bindings) {
        this.midUsers.set(mid, user);
        if (user !== null) this.seen.add(user);
      }
      this.flushDirectory();
      this.publishLanes();
    }
    // ---- peer connections -----------------------------------------------------------------
    watch(pc) {
      this.pcs.add(pc);
      pc.addEventListener("track", (event) => this.guard("track", () => this.onTrack(pc, event)));
    }
    onTrack(pc, event) {
      const track = event.track;
      if (track?.kind !== "audio" || !isLive(track)) return;
      const owner = userOfStreamId2(event.streams?.[0]?.id ?? "");
      if (owner?.shareAudio) {
        if (!this.shareSaid) {
          this.shareSaid = true;
          this.raw("zoom.share_audio", {});
        }
        return;
      }
      let registry;
      let key;
      if (owner) {
        registry = this.userTracks;
        key = owner.user;
        this.seen.add(key);
      } else {
        const transceiver = event.transceiver;
        const mid = transceiver?.mid;
        const recvonly = transceiver?.direction === "recvonly" || transceiver?.currentDirection === "recvonly";
        if (mid === null || mid === void 0 || !recvonly) return;
        registry = this.midTracks;
        key = mid;
      }
      registry.set(key, track);
      this.trackPcs.set(track, pc);
      track.addEventListener(
        "ended",
        () => this.guard("track end", () => {
          if (registry.get(key) !== track) return;
          registry.delete(key);
          this.tracksChanged();
        })
      );
      this.tracksChanged();
      if (!this.active) this.begin();
    }
    /** Tracks that are gone without an `ended` event: a closed or failed peer connection (or a stopped transceiver)
     *  ends its remote tracks silently. Dropped like the `ended` handler does; true when any was. */
    pruneTracks() {
      let pruned = false;
      for (const registry of [this.userTracks, this.midTracks]) {
        for (const [key, track] of registry) {
          const state = this.trackPcs.get(track)?.connectionState;
          if (isLive(track) && state !== "closed" && state !== "failed") continue;
          registry.delete(key);
          pruned = true;
        }
      }
      return pruned;
    }
    /** A per-user track came or went: the mode, then the streams, follow. */
    tracksChanged() {
      const live = (registry) => [...registry.values()].filter(isLive).length;
      this.modes.userTracks({ webrtc1: live(this.userTracks), webrtc2: live(this.midTracks) }, this.ctx.now());
      this.updateMode();
      this.syncStreams();
      this.flushDirectory();
    }
    /** The recorded per-user streams and lanes follow the live tracks: a new track replaces its stream, a gone one stops it. */
    syncStreams() {
      if (!this.active) return;
      for (const [user, track] of this.userTracks) {
        const current = this.userStreams.get(user);
        if (current?.track === track || !isLive(track)) continue;
        if (current) this.ctx.stopTrack(current.stream);
        const stream = `p${this.streamCount++}`;
        this.userStreams.set(user, { stream, track });
        this.ctx.recordTrack(stream, "participant", track, user);
      }
      for (const [user, { stream, track }] of this.userStreams) {
        if (this.userTracks.get(user) === track) continue;
        this.userStreams.delete(user);
        this.ctx.stopTrack(stream);
      }
      for (const [mid, track] of this.midTracks) {
        const current = this.laneStreams.get(mid);
        if (current?.track === track || !isLive(track)) continue;
        if (current) this.ctx.stopTrack(current.stream);
        const stream = `m${this.laneCount++}`;
        this.laneStreams.set(mid, { stream, track });
        this.ctx.recordTrack(stream, "lane", track);
      }
      for (const [mid, { stream, track }] of this.laneStreams) {
        if (this.midTracks.get(mid) === track) continue;
        this.laneStreams.delete(mid);
        this.ctx.stopTrack(stream);
      }
      this.publishLanes();
    }
    /** Each lane's binding as its activity, on change (a re-bound mid is new activity on the same lane). */
    publishLanes() {
      if (!this.active) return;
      const changes = [];
      for (const [mid, lane] of this.laneStreams) {
        if (!this.midUsers.has(mid)) continue;
        const user = this.midUsers.get(mid) ?? null;
        if (lane.told === (user ?? "")) continue;
        lane.told = user ?? "";
        changes.push({ stream: lane.stream, sources: user === null ? [] : [user] });
      }
      if (changes.length) this.ctx.emit({ type: "activity", t: this.ctx.now(), changes });
    }
    // ---- mode -----------------------------------------------------------------------------
    updateMode() {
      const mode = this.modes.mode;
      if (mode !== this.mode) {
        this.mode = mode;
        if (this.active) this.ctx.emit({ type: "raw", t: this.ctx.now(), kind: "zoom.mode", data: { mode } });
      }
      this.syncMix();
    }
    // ---- WASM: the playout, the gate, the mix lane ----------------------------------------
    /** A new playout takes over the mix (one mix at a time, never two), unless the recorded one has sound right now:
     *  then the new one has to earn it (`sampleGate`). */
    onPlayback(tap) {
      this.taps = [...this.taps.filter((t) => t !== tap), tap];
      this.gates.set(tap, new EnergyGate());
      if (this.taps.length > 1 && !this.playoutsSaid) {
        this.playoutsSaid = true;
        this.raw("zoom.playouts", { count: this.taps.length });
      }
      if (this.tap === null || !this.open) this.useTap(tap);
      this.updateMode();
    }
    /** A playout went: if it was the recorded one, the latest still-live playout is recorded instead. */
    onPlaybackGone(tap) {
      this.taps = this.taps.filter((t) => t !== tap);
      this.gates.delete(tap);
      if (this.tap !== tap) return;
      this.useTap(this.taps[this.taps.length - 1] ?? null);
      this.syncMix();
    }
    useTap(tap) {
      this.tap = tap;
      this.open = false;
      this.lastSample = this.ctx.now();
    }
    /** Records the playout as the mix lane only in WASM mode; never next to per-user tracks. */
    syncMix() {
      const tap = this.tap;
      const wanted = this.mode === "wasm" && tap !== null;
      if (this.mix && (!wanted || this.mix.track !== tap?.track)) {
        this.ctx.stopTrack(this.mix.stream);
        this.mix = null;
      }
      if (!wanted || this.mix) return;
      if (!this.active) {
        if (!this.endedTaps.has(tap)) this.begin();
        return;
      }
      this.startMix(tap);
    }
    startMix(tap) {
      this.mixCount++;
      const stream = this.mixCount === 1 ? "mix" : `mix${this.mixCount}`;
      const source = this.rosterSeen ? "asn" : "dom";
      this.mix = { stream, track: tap.track, source, told: [], silentMs: 0, flagSeen: false };
      this.ctx.recordTrack(stream, "lane", tap.track, void 0, source === "asn" ? ZOOM_ASN_MIX : ZOOM_DOM_MIX);
      if (source === "dom") this.readFlag();
      else this.publishMix();
    }
    /** Every GATE_MS while a playout is live: its energy feeds the mode (WASM evidence) and gates the speaker signal.
     *  With several playouts the recorded one is left only when it is silent and another has sound. */
    sampleGate() {
      if (!this.tap) return;
      const now = this.ctx.now();
      const loud = this.taps.filter((t) => this.gates.get(t)?.update(t.level(), now));
      if (loud.length > 0 && !loud.includes(this.tap)) this.useTap(loud[loud.length - 1]);
      const elapsed = Math.min(Math.max(now - this.lastSample, 0), MAX_SAMPLE_MS);
      this.lastSample = now;
      this.open = loud.includes(this.tap);
      this.modes.playbackEnergy(this.open, now);
      this.updateMode();
      if (!this.active || !this.mix) return;
      if (this.open) this.countMissingSignal(this.mix, elapsed);
      this.publishMix();
    }
    /** Speech without a speaker signal: `asn` gives way to the DOM flag after NO_SIGNAL_MS; each source is reported once. */
    countMissingSignal(lane, elapsed) {
      if (lane.source === "asn" ? this.asnSeen : lane.flagSeen) return;
      lane.silentMs += elapsed;
      if (lane.silentMs < NO_SIGNAL_MS) return;
      this.reportNoSignal(lane.source);
      if (lane.source !== "asn") return;
      lane.source = "dom";
      lane.silentMs = 0;
      this.readFlag();
    }
    reportNoSignal(source) {
      if (this.noSignalSaid.has(source)) return;
      this.noSignalSaid.add(source);
      this.ctx.emit({ type: "raw", t: this.ctx.now(), kind: "zoom.no_speaker_signal", data: { source } });
    }
    /** The DOM active-speaker flag, while it is the mix lane's speaker signal. */
    readFlag() {
      const lane = this.mix;
      if (!this.active || !lane || lane.source !== "dom") return;
      const name = activeSpeakerName(this.doc);
      if (name !== null) lane.flagSeen = true;
      this.flagSpeaker = name === null ? null : this.idOfName(name);
      this.publishMix();
    }
    /** A DOM name → the roster id when exactly one entry has that name, else `name:<name>` with its own entry. */
    idOfName(name) {
      const ids = [...this.roster].filter(([, n]) => n === name).map(([id2]) => id2);
      if (ids.length === 1) return ids[0];
      const id = `name:${name}`;
      if (!this.domNames.has(id)) {
        this.domNames.set(id, name);
        this.flushDirectory();
      }
      return id;
    }
    /** The mix lane's activity: the speaker while the gate is open, nobody otherwise; on change only. */
    publishMix() {
      const lane = this.mix;
      if (!this.active || !lane) return;
      const speaker = lane.source === "asn" ? this.asn1 : this.flagSpeaker;
      const sources = this.open && speaker !== null ? [speaker] : [];
      if (sameList(sources, lane.told)) return;
      lane.told = sources;
      this.ctx.emit({ type: "activity", t: this.ctx.now(), changes: [{ stream: lane.stream, sources }] });
    }
    // ---- microphone -----------------------------------------------------------------------
    onMicSource(track) {
      if (!this.userMedia.has(track)) return;
      this.micSources = [...this.micSources.filter((t) => t !== track && isLive(t)), track].slice(-MIC_SOURCES_MAX);
    }
    /** WebRTC: the track a peer connection sends. WASM: the page's own getUserMedia track that Zoom connected into its
     *  graph (our recorders connect sources too: those are never the page's getUserMedia tracks). */
    micCandidate() {
      if (this.mode !== "wasm") return senderAudioTrack(this.pcs, this.report);
      for (let i = this.micSources.length - 1; i >= 0; i--) {
        const track = this.micSources[i];
        if (isLive(track) && this.userMedia.has(track)) return track;
      }
      return null;
    }
    /** Only while Zoom shows the mic on: Zoom keeps the microphone open while muted, and unknown records nothing. */
    followMic() {
      this.mic.follow(micMuted(this.doc) === false ? this.micCandidate() : null);
    }
    // ---- session --------------------------------------------------------------------------
    begin() {
      if (this.active) return;
      if (this.ctx.sessionId() !== null && this.waitingSince !== null) {
        this.waitForCore();
        return;
      }
      this.active = true;
      this.waitingSince = null;
      this.quietSince = null;
      this.mic.reset();
      this.userStreams.clear();
      this.laneStreams.clear();
      this.streamCount = 0;
      this.laneCount = 0;
      this.mix = null;
      this.mixCount = 0;
      this.selfId = null;
      this.sent.clear();
      this.endedTaps = /* @__PURE__ */ new Set();
      this.ctx.startSession({ meeting_code: meetingId(this.win.location.pathname), title: "" });
      if (this.mode !== "unknown") this.ctx.emit({ type: "raw", t: this.ctx.now(), kind: "zoom.mode", data: { mode: this.mode } });
      for (const raw of this.backlog) this.ctx.emit({ type: "raw", t: raw.t, kind: raw.kind, data: raw.data });
      this.backlog = [];
      this.flushDirectory();
      this.syncStreams();
      this.syncMix();
      this.followMic();
    }
    /** Starts the new call once the core has closed the previous one (or after a bound). */
    waitForCore() {
      if (this.waitTimer !== null) return;
      this.waitTimer = setInterval(
        () => this.guard("start", () => {
          if (this.ctx.sessionId() !== null && this.ctx.now() - (this.waitingSince ?? 0) < END_WAIT_MS4) return;
          if (this.waitTimer !== null) clearInterval(this.waitTimer);
          this.waitTimer = null;
          this.waitingSince = null;
          this.begin();
        }),
        100
      );
    }
    end(reason) {
      this.cancelContinue();
      if (!this.active) return;
      this.active = false;
      this.mic.reset();
      this.userStreams.clear();
      this.laneStreams.clear();
      this.mix = null;
      this.endedTaps = new Set(this.taps);
      this.quietSince = null;
      this.shareSaid = false;
      this.noSignalSaid.clear();
      this.waitingSince = this.ctx.now();
      this.ctx.endSession(reason);
    }
    // ---- participants ---------------------------------------------------------------------
    /** The roster entry whose name is the page's own name (only when exactly one has it); kept once found. */
    findSelf() {
      if (this.selfId !== null) return this.selfId;
      const name = selfName(this.doc);
      if (name === null) return null;
      const ids = [...this.roster].filter(([, n]) => n === name).map(([id]) => id);
      if (ids.length === 1) this.selfId = ids[0];
      return this.selfId;
    }
    entryOf(id, self) {
      const name = this.roster.get(id) ?? this.domNames.get(id);
      const base = name === void 0 ? { participant: id } : { participant: id, name };
      return id === self ? { ...base, sources: [id], is_self: true } : { ...base, sources: [id] };
    }
    /** Without a roster entry for self (no conference socket): the DOM-flag entry carrying the page's own name. */
    domSelf() {
      const name = selfName(this.doc);
      const id = name === null ? null : `name:${name}`;
      return id !== null && this.domNames.has(id) ? id : null;
    }
    /** Sends the participants that are new or changed since the last directory event. */
    flushDirectory() {
      if (!this.active) return;
      const self = this.findSelf() ?? this.domSelf();
      const ids = /* @__PURE__ */ new Set([...this.roster.keys(), ...this.seen, ...this.domNames.keys()]);
      const entries = [];
      for (const id of ids) {
        const entry = this.entryOf(id, self);
        const json = JSON.stringify(entry);
        if (this.sent.get(id) === json) continue;
        this.sent.set(id, json);
        entries.push(entry);
      }
      if (entries.length) this.ctx.emit({ type: "directory", t: this.ctx.now(), entries });
    }
    /** A diagnostic payload: sent at once during a call, kept (bounded) for the session otherwise. */
    raw(kind, data) {
      const t = this.ctx.now();
      if (this.active) {
        this.ctx.emit({ type: "raw", t, kind, data });
        return;
      }
      this.backlog.push({ t, kind, data });
      if (this.backlog.length > BACKLOG_MAX3) this.backlog.shift();
    }
    // ---- poller ---------------------------------------------------------------------------
    everySecond() {
      for (const pc of this.pcs) if (pc.connectionState === "closed") this.pcs.delete(pc);
      if (this.pruneTracks()) this.tracksChanged();
      this.checkSound();
      if (!this.active) {
        if (this.ctx.sessionId() === null && !this.wallSaid && botWall(this.doc)) {
          this.wallSaid = true;
          this.ctx.notice("zoom_blocked");
        }
        return;
      }
      this.followMic();
      this.flushDirectory();
      this.checkMedia();
    }
    /** Says so when the user has been in the call's sound for NO_SOUND_MS and there is nothing to record. A silent
     *  call has its playout, so silence is never taken for this; nor is a join page, a waiting room or a call whose
     *  sound is not joined (no audio button, or one that offers to join). */
    checkSound() {
      const now = this.ctx.now();
      const elapsed = Math.min(Math.max(now - this.lastSoundCheck, 0), 2 * POLL_MS2);
      this.lastSoundCheck = now;
      const joined = soundJoined(this.doc);
      this.buttonGoneMs = joined === null ? this.buttonGoneMs + elapsed : 0;
      if (joined === false || this.buttonGoneMs >= BUTTON_GONE_MS || !this.soundExpected()) this.unheardMs = 0;
      else if (joined) this.unheardMs += elapsed;
      const missing = this.unheardMs >= NO_SOUND_MS || this.soundMissing && this.unheardMs > 0;
      if (missing === this.soundMissing) return;
      this.soundMissing = missing;
      this.ctx.soundMissing(missing, meetingId(this.win.location.pathname));
    }
    /** Nothing of the call is being recorded although, by what is known of its audio stack, something should be. */
    soundExpected() {
      if (this.active && (this.mix !== null || this.userStreams.size > 0 || this.laneStreams.size > 0)) return false;
      if (participantCount(this.doc) === 0) return false;
      if (this.mode === "wasm") return true;
      if (this.mode !== "unknown" || this.hasAudioReceivers()) return false;
      return (participantCount(this.doc) ?? this.roster.size) > 1;
    }
    hasAudioReceivers() {
      return [...this.pcs].some((pc) => pc.getReceivers().some((receiver) => receiver.track?.kind === "audio"));
    }
    /** With no conference socket to follow (none seen, or it closed before the session): over when no per-user track
     *  and no playout is live for CONTINUE_MS (STAY_MS while people are still in the meeting around the user: leaving
     *  the call's audio and joining it again is one recording). An open conference socket, or its pending continue, decides instead. */
    checkMedia() {
      const media = this.tap !== null || [...this.userTracks.values(), ...this.midTracks.values()].some(isLive);
      if (this.conferenceSockets.size > 0 || this.continueTimer !== null || media) {
        this.quietSince = null;
        return;
      }
      const now = this.ctx.now();
      this.quietSince ??= now;
      const inMeeting = (participantCount(this.doc) ?? 0) > 0;
      if (now - this.quietSince >= (inMeeting ? STAY_MS : CONTINUE_MS2)) this.end("left");
    }
  };
  var userMediaWatchers = /* @__PURE__ */ new WeakMap();
  function hookUserMedia(win, onTrack, log) {
    try {
      const devices = win.navigator?.mediaDevices;
      let owner = devices ?? null;
      while (owner !== null && !Object.prototype.hasOwnProperty.call(owner, "getUserMedia")) {
        owner = Object.getPrototypeOf(owner);
      }
      const original = owner?.getUserMedia;
      if (owner === null || typeof original !== "function") return;
      const existing = userMediaWatchers.get(owner);
      if (existing) {
        existing.add(onTrack);
        return;
      }
      const callbacks = /* @__PURE__ */ new Set([onTrack]);
      userMediaWatchers.set(owner, callbacks);
      owner.getUserMedia = function(...args) {
        const result = original.apply(this, args);
        try {
          if (typeof result === "object" && result !== null && typeof result.then === "function") {
            result.then(
              (stream) => {
                for (const track of stream?.getAudioTracks?.() ?? []) {
                  for (const callback of callbacks) {
                    try {
                      callback(track);
                    } catch (error) {
                      log("getUserMedia tap failed", error);
                    }
                  }
                }
              },
              () => void 0
              // the page's rejection is the page's to handle
            );
          }
        } catch (error) {
          log("getUserMedia tap failed", error);
        }
        return result;
      };
    } catch (error) {
      log("getUserMedia hook not installed", error);
    }
  }

  // src/shared/protocol.ts
  var PROTOCOL_VERSION = 1;
  var SESSION_ID_RE = /^[a-z][a-z0-9]*-[0-9]{8}T[0-9]{6}-[a-z2-7]{4}$/;
  var BASE32 = "abcdefghijklmnopqrstuvwxyz234567";
  var pad = (n, width = 2) => String(n).padStart(width, "0");
  function newSessionId(platform, nowMs = Date.now(), random = Math.random) {
    const d = new Date(nowMs);
    const stamp = `${d.getUTCFullYear()}${pad(d.getUTCMonth() + 1)}${pad(d.getUTCDate())}T${pad(d.getUTCHours())}${pad(d.getUTCMinutes())}${pad(d.getUTCSeconds())}`;
    let suffix = "";
    for (let i = 0; i < 4; i++) suffix += BASE32[Math.min(31, Math.floor(random() * 32))];
    return `${platform}-${stamp}-${suffix}`;
  }

  // src/shared/messages.ts
  function bytesToBase64(bytes) {
    let binary = "";
    const step = 32768;
    for (let i = 0; i < bytes.length; i += step) {
      binary += String.fromCharCode(...bytes.subarray(i, i + step));
    }
    return btoa(binary);
  }

  // src/shared/bridge.ts
  var BRIDGE_TAG = "pleed/1";
  var RECORDER_STOP_TIMEOUT_MS = 1500;
  var MAX_CHUNK_BASE64 = 2 * 1024 * 1024;
  var isObj = (v) => typeof v === "object" && v !== null && !Array.isArray(v);
  var isSession = (v) => typeof v === "string" && SESSION_ID_RE.test(v);
  function toRelay(message) {
    return { __ct: BRIDGE_TAG, from: "page", ...message };
  }
  function parseRelayMessage(data) {
    if (!isObj(data) || data.__ct !== BRIDGE_TAG || data.from !== "relay") return null;
    switch (data.cmd) {
      case "probe":
        return { cmd: "probe" };
      case "allow":
        return isSession(data.session) && typeof data.allow === "boolean" ? { cmd: "allow", session: data.session, allow: data.allow } : null;
      case "restart":
        return isSession(data.session) ? { cmd: "restart", session: data.session } : null;
      case "stop":
        return isSession(data.session) ? { cmd: "stop", session: data.session } : null;
      default:
        return null;
    }
  }

  // src/page/opus.ts
  var SAMPLE_RATE = 48e3;
  var MAX_DECODER_ERRORS = 3;
  var FRAME_SAMPLES = 960;
  var MAX_PENDING_WRITES = 50;
  function redPrimary(data) {
    let offset = 0;
    let redundant = 0;
    for (; ; ) {
      const header = data[offset];
      if (header === void 0) return null;
      if ((header & 128) === 0) {
        offset += 1;
        const start = offset + redundant;
        if (start > data.length) return null;
        return { payloadType: header & 127, payload: data.subarray(start) };
      }
      if (offset + 4 > data.length) return null;
      redundant += (data[offset + 2] & 3) << 8 | data[offset + 3];
      offset += 4;
    }
  }
  function codecMap(codecs) {
    const map = /* @__PURE__ */ new Map();
    for (const { payloadType, mimeType, sdpFmtpLine } of codecs ?? []) {
      const mime = mimeType.toLowerCase();
      const codec = mime === "audio/opus" ? "opus" : mime === "audio/red" ? "red" : mime;
      const stereo = codec === "opus" && /(?:^|;)\s*stereo=1\s*(?:;|$)/.test(sdpFmtpLine ?? "");
      map.set(payloadType, { codec, channels: stereo ? 2 : 1 });
    }
    return map;
  }
  var LaneDecoder = class {
    constructor(env, negotiated, log, now) {
      this.env = env;
      this.negotiated = negotiated;
      this.log = log;
      this.now = now;
      this.track = new env.MediaStreamTrackGenerator({ kind: "audio" });
      this.writer = this.track.writable.getWriter();
    }
    env;
    negotiated;
    log;
    now;
    track;
    writer;
    codecs = /* @__PURE__ */ new Map();
    decoder = null;
    /** Decoders found closed before their error callback ran: the callback still counts or forgives. */
    retired = /* @__PURE__ */ new WeakSet();
    channels = 0;
    /** Decoder failures since the last decoded output. */
    errors = 0;
    /** Where chunk timestamps come from, fixed by the first frame: its RTP timestamp, or the clock when it has none. */
    timing = null;
    lastSeq = null;
    lastRtp = null;
    /** The RTP timestamp unwrapped past 2^32. */
    rtp = 0;
    closed = false;
    said = /* @__PURE__ */ new Set();
    /** True when the frame was handed to the decoder. */
    push(frame) {
      if (this.closed || !this.inSequence(frame.sequenceNumber)) return false;
      const opus = this.opusPayload(frame);
      if (!opus || opus.payload.length === 0) return false;
      const decoder2 = this.decoderFor(opus.channels);
      if (!decoder2) return false;
      decoder2.decode(new this.env.EncodedAudioChunk({ type: "key", timestamp: this.timestampUs(frame.rtpTimestamp), data: opus.payload }));
      return true;
    }
    close() {
      if (this.closed) return;
      this.closed = true;
      if (this.decoder && this.decoder.state !== "closed") this.decoder.close();
      this.decoder = null;
      this.track.stop();
    }
    /** A new sequence number (modulo 2^16) moves on; a duplicate or an older one is dropped. A
     *  jump forward is a gap: nothing is fed for it. */
    inSequence(seq) {
      if (seq === void 0) return true;
      if (this.lastSeq !== null) {
        const ahead = seq - this.lastSeq & 65535;
        if (ahead === 0 || ahead >= 32768) return false;
      }
      this.lastSeq = seq;
      return true;
    }
    opusPayload(frame) {
      const data = new Uint8Array(frame.data);
      const info = this.codecFor(frame.payloadType);
      if (!info) return null;
      if (info.codec === "opus") return { payload: data, channels: info.channels };
      if (info.codec !== "red") return null;
      const primary = redPrimary(data);
      if (!primary) {
        this.once("red", "malformed RED payload: frame skipped");
        return null;
      }
      const inner = this.codecFor(primary.payloadType);
      return inner?.codec === "opus" ? { payload: primary.payload, channels: inner.channels } : null;
    }
    /** The codec of a payload type; an unknown one makes it read the negotiated codecs again (a renegotiation). */
    codecFor(payloadType) {
      if (payloadType === void 0) {
        this.once("no-pt", "encoded frame without a payload type: skipped");
        return null;
      }
      let info = this.codecs.get(payloadType);
      if (!info) {
        this.codecs = codecMap(this.negotiated());
        info = this.codecs.get(payloadType);
      }
      if (!info) this.once(`pt-${payloadType}`, `payload type ${payloadType} is not negotiated on this receiver: skipped`);
      return info ?? null;
    }
    decoderFor(channels) {
      if (this.errors >= MAX_DECODER_ERRORS) return null;
      if (this.decoder?.state === "closed") {
        this.retired.add(this.decoder);
        this.decoder = null;
      }
      if (this.decoder && this.channels === channels) return this.decoder;
      if (!this.decoder) {
        const decoder2 = new this.env.AudioDecoder({
          output: (data) => {
            this.errors = 0;
            this.write(data);
          },
          error: (error) => this.onDecoderError(decoder2, error)
        });
        this.decoder = decoder2;
      }
      this.decoder.configure({ codec: "opus", sampleRate: SAMPLE_RATE, numberOfChannels: channels });
      this.channels = channels;
      return this.decoder;
    }
    write(data) {
      if ((this.writer.desiredSize ?? 0) <= -MAX_PENDING_WRITES) {
        data.close();
        this.once("backlog", "decoded audio is not being consumed: frames dropped");
        return;
      }
      this.writer.write(data).catch(() => data.close());
    }
    /** A failed decoder is closed by the browser: the next frame gets a new one. A reclaimed codec
     *  always; a real failure only a few times in a row. */
    onDecoderError(decoder2, error) {
      if (this.decoder === decoder2) this.decoder = null;
      else if (!this.retired.delete(decoder2)) return;
      if (error?.name === "QuotaExceededError") {
        this.once("reclaimed", "opus decoder reclaimed by the browser: rebuilt on the next frame");
        return;
      }
      this.errors++;
      this.once("decoder", "opus decoder failed", error);
      if (this.errors >= MAX_DECODER_ERRORS) this.once("gave-up", `opus decoder failed ${this.errors} times: gave up on this lane`);
    }
    /** Chunk timestamp in microseconds, from one source per decoder: the RTP timestamp (48 kHz,
     *  32-bit, unwrapped; a frame without one is one frame after the previous), or the injected clock
     *  when the first frame had no RTP timestamp. */
    timestampUs(rtpTimestamp) {
      this.timing ??= rtpTimestamp === void 0 ? "clock" : "rtp";
      if (this.timing === "clock") return Math.round(this.now() * 1e3);
      if (rtpTimestamp === void 0) rtpTimestamp = (this.lastRtp ?? 0) + FRAME_SAMPLES >>> 0;
      if (this.lastRtp === null) this.rtp = rtpTimestamp;
      else {
        const delta = rtpTimestamp - this.lastRtp >>> 0;
        this.rtp += delta < 2147483648 ? delta : delta - 4294967296;
      }
      this.lastRtp = rtpTimestamp;
      return Math.round(this.rtp * 1e6 / SAMPLE_RATE);
    }
    once(kind, ...args) {
      if (this.said.has(kind)) return;
      this.said.add(kind);
      this.log(...args);
    }
  };

  // src/page/tap.ts
  var MAX_TAP_ERRORS = 3;
  var TAP_KEY = /* @__PURE__ */ Symbol.for("pleed.audio-tap");
  var isAudio = (receiver) => receiver?.track?.kind === "audio";
  function copyFrame(frame) {
    const meta = frame.getMetadata();
    return {
      data: frame.data.slice(0),
      // a copy: the page's buffer is never detached
      contributingSources: [...meta.contributingSources ?? []],
      synchronizationSource: meta.synchronizationSource,
      payloadType: meta.payloadType,
      sequenceNumber: meta.sequenceNumber,
      rtpTimestamp: meta.rtpTimestamp
    };
  }
  function installAudioTap(win, log) {
    const say = (...args) => {
      try {
        log(...args);
      } catch {
      }
    };
    try {
      return install(win, say);
    } catch (error) {
      say("encoded-frame tap not installed", error);
      return null;
    }
  }
  function install(win, log) {
    const proto = win.RTCRtpReceiver?.prototype;
    if (!proto) return null;
    if (Object.prototype.hasOwnProperty.call(proto, TAP_KEY)) return proto[TAP_KEY];
    const original = proto.createEncodedStreams;
    if (typeof original !== "function") return null;
    const decode = win.AudioDecoder && win.EncodedAudioChunk && win.MediaStreamTrackGenerator && win.TransformStream ? { AudioDecoder: win.AudioDecoder, EncodedAudioChunk: win.EncodedAudioChunk, MediaStreamTrackGenerator: win.MediaStreamTrackGenerator } : null;
    const Transform = win.TransformStream;
    const perf = win.performance;
    const now = perf ? () => perf.now() : () => Date.now();
    const entries = /* @__PURE__ */ new WeakMap();
    const entryOf = (receiver) => {
      let entry = entries.get(receiver);
      if (!entry) {
        entry = { tapped: false, detached: false, errors: 0, sink: null, onDetach: null, current: null, waiters: /* @__PURE__ */ new Set(), said: /* @__PURE__ */ new Set() };
        entries.set(receiver, entry);
      }
      return entry;
    };
    const once = (entry, kind, ...args) => {
      if (entry.said.has(kind)) return;
      entry.said.add(kind);
      log(...args);
    };
    const tapFrame = (entry, frame) => {
      if (entry.detached || !entry.sink) return;
      try {
        entry.sink(copyFrame(frame));
        entry.errors = 0;
      } catch (error) {
        entry.errors++;
        if (entry.errors < MAX_TAP_ERRORS) return;
        entry.detached = true;
        entry.sink = null;
        once(entry, "detached", `encoded-frame tap detached from a receiver after ${entry.errors} errors; its lane gets no more audio`, error);
        const onDetach = entry.onDetach;
        entry.onDetach = null;
        try {
          onDetach?.();
        } catch (detachError) {
          log("encoded-frame tap detach listener failed", detachError);
        }
      }
    };
    const tapStreams = (receiver, streams) => {
      if (!isAudio(receiver)) return streams;
      const entry = entryOf(receiver);
      if (!decode || !Transform) {
        once(entry, "skip", "page took a receiver's encoded audio but this browser cannot decode it (no AudioDecoder or MediaStreamTrackGenerator): its lane stays silent");
        return streams;
      }
      const through = new Transform({
        transform(frame, controller) {
          try {
            tapFrame(entry, frame);
          } catch {
          } finally {
            controller.enqueue(frame);
          }
        }
      });
      streams.readable.pipeTo(through.writable).catch(() => void 0);
      entry.tapped = true;
      queueMicrotask(() => {
        const waiters = [...entry.waiters];
        entry.waiters.clear();
        for (const waiter of waiters) {
          try {
            waiter();
          } catch (error) {
            log("encoded-frame tap listener failed", error);
          }
        }
      });
      return { ...streams, readable: through.readable };
    };
    {
      const wrapped = function(...args) {
        const streams = original.apply(this, args);
        try {
          return tapStreams(this, streams);
        } catch (error) {
          log("encoded-frame tap failed; the page gets its frames untouched", error);
          return streams;
        }
      };
      Object.defineProperty(wrapped, "name", { value: "createEncodedStreams" });
      Object.defineProperty(proto, "createEncodedStreams", { value: wrapped, writable: true, configurable: true, enumerable: true });
    }
    const tap = decode ? {
      whenTapped(receiver, callback) {
        const entry = entryOf(receiver);
        if (entry.tapped && !entry.detached) {
          callback();
          return () => void 0;
        }
        entry.waiters.add(callback);
        return () => void entry.waiters.delete(callback);
      },
      open(receiver) {
        const entry = entries.get(receiver);
        if (!entry?.tapped || entry.detached) return null;
        let decoder2;
        try {
          decoder2 = new LaneDecoder(decode, () => receiver.getParameters().codecs, log, now);
        } catch (error) {
          once(entry, "decoder", "cannot build a decoder for a tapped receiver; its lane stays on the receiver track", error);
          return null;
        }
        const audio = {
          track: decoder2.track,
          onFrame: null,
          onDetach: null,
          close() {
            if (entry.current === audio) {
              entry.current = null;
              entry.sink = null;
              entry.onDetach = null;
            }
            decoder2.close();
          }
        };
        const sink = (frame) => {
          let failure = null;
          try {
            audio.onFrame?.(frame);
          } catch (error) {
            failure = error;
          }
          decoder2.push(frame);
          if (failure) throw failure;
        };
        const previous = entry.current;
        if (previous) {
          log("a tapped receiver was opened twice; the first decoder is closed and replaced");
          previous.close();
        }
        entry.current = audio;
        entry.sink = sink;
        entry.onDetach = () => audio.onDetach?.();
        return audio;
      }
    } : null;
    if (tap) wrapScriptTransformSetter(
      win,
      proto,
      (receiver) => once(entryOf(receiver), "script", "page set an RTCRtpScriptTransform on an audio receiver: its frames go to a worker the tap cannot see; its lane may be silent")
    );
    Object.defineProperty(proto, TAP_KEY, { value: tap, configurable: true });
    return tap;
  }
  function wrapScriptTransformSetter(win, proto, report) {
    if (typeof win.RTCRtpScriptTransform !== "function") return;
    const transform = Object.getOwnPropertyDescriptor(proto, "transform");
    const setTransform = transform?.set;
    if (!transform?.configurable || !setTransform) return;
    Object.defineProperty(proto, "transform", {
      ...transform,
      set(value) {
        setTransform.call(this, value);
        try {
          if (value && isAudio(this)) report(this);
        } catch {
        }
      }
    });
  }

  // src/shared/browser.ts
  function browserOf(userAgent) {
    for (const [pattern, name] of [[/Firefox\/(\d+)/, "firefox"], [/Edg\/(\d+)/, "edge"], [/Chrome\/(\d+)/, "chrome"]]) {
      const match = pattern.exec(userAgent);
      if (match) return `${name}/${match[1]}`;
    }
    return "unknown";
  }

  // src/page/core.ts
  var peerCallbacks = /* @__PURE__ */ new WeakMap();
  var Core = class {
    constructor(options) {
      this.options = options;
      this.win = options.win;
      this.now = options.now ?? Date.now;
      this.random = options.random ?? Math.random;
      this.log = options.log ?? ((...args) => console.warn("[pleed]", ...args));
      this.recorders = () => this.recorderInstance ??= options.recorders();
      let callbacks = peerCallbacks.get(this.win);
      if (!callbacks) peerCallbacks.set(this.win, callbacks = /* @__PURE__ */ new Set());
      this.callbacks = callbacks;
    }
    options;
    win;
    now;
    random;
    log;
    recorders;
    recorderInstance = null;
    session = null;
    platform = null;
    adapter = null;
    audioTap = null;
    callbacks;
    /** Hook the page and attach the adapter that matches it. Never throws. */
    start() {
      this.win.addEventListener("message", (event) => this.onMessage(event));
      const adapter = this.options.adapters.find((candidate) => {
        try {
          return candidate.matches(this.win.location);
        } catch (error) {
          this.log("adapter.matches failed", error);
          return false;
        }
      });
      if (!adapter) return;
      this.adapter = adapter;
      this.platform = adapter.platform;
      this.hookPeerConnection();
      this.audioTap = adapter.encodedTap ? installAudioTap(this.win, this.log) : null;
      try {
        adapter.attach(this.contextFor(adapter));
      } catch (error) {
        this.log(`adapter ${adapter.platform} failed to attach`, error);
      }
      this.hello(adapter.platform);
    }
    hello(platform) {
      const session = this.session;
      const recording = session?.phase === "asking" || session?.phase === "live";
      this.send({ type: "hello", platform, ...session && recording ? { session: session.id } : {} });
    }
    // ---- RTCPeerConnection hook ----------------------------------------------------------
    hookPeerConnection() {
      const Native = this.win.RTCPeerConnection;
      if (!Native || Native.__pleed) return;
      const callbacks = this.callbacks;
      const log = this.log;
      class HookedPeerConnection extends Native {
        static __pleed = true;
        constructor(...args) {
          super(...args);
          for (const callback of callbacks) {
            try {
              callback(this);
            } catch (error) {
              log("peer connection callback failed", error);
            }
          }
        }
      }
      Object.defineProperty(HookedPeerConnection, "name", { value: "RTCPeerConnection" });
      this.win.RTCPeerConnection = HookedPeerConnection;
      if (this.win.webkitRTCPeerConnection) this.win.webkitRTCPeerConnection = HookedPeerConnection;
    }
    // ---- adapter API ---------------------------------------------------------------------
    contextFor(adapter) {
      return {
        emit: (event) => this.emit(event),
        recordTrack: (stream, kind, track, participant, mixed) => this.recordTrack(stream, kind, track, participant, mixed),
        stopTrack: (stream) => void this.stopTrack(stream),
        audioTap: this.audioTap,
        onPeerConnection: (callback) => void this.callbacks.add(callback),
        now: this.now,
        sessionId: () => this.session?.id ?? null,
        startSession: (meta) => this.startSession(adapter.platform, meta),
        endSession: (reason) => void this.endSession(reason),
        notice: (kind, code) => this.send(code === void 0 ? { type: "notice", kind } : { type: "notice", kind, code }),
        soundMissing: (missing, meetingCode3 = "") => this.send({ type: "sound", missing, meeting_code: meetingCode3 })
      };
    }
    startSession(platform, meta, continues) {
      if (this.session) return this.session.id;
      const startedAt = this.now();
      const id = newSessionId(platform, startedAt, this.random);
      this.session = { id, platform, phase: "asking", tracks: /* @__PURE__ */ new Map(), used: /* @__PURE__ */ new Set(), meta, directory: /* @__PURE__ */ new Map(), activity: /* @__PURE__ */ new Map() };
      this.send({
        type: "event",
        event: {
          type: "session_start",
          protocol: PROTOCOL_VERSION,
          session: id,
          platform,
          meeting_code: meta.meeting_code,
          title: meta.title ?? "",
          url: meta.url ?? this.win.location.href,
          started_at: startedAt,
          // The relay stamps the real version (the page has no extension API).
          ext_version: "",
          browser: browserOf(this.win.navigator.userAgent),
          ...continues === void 0 ? {} : { continues }
        }
      });
      return id;
    }
    emit(event) {
      if (!this.session || this.session.phase !== "asking" && this.session.phase !== "live") return;
      this.remember(this.session, event);
      this.send({ type: "event", event });
    }
    remember(session, event) {
      if (event.type === "title") {
        const { title, meeting_code } = event;
        session.meta = { ...session.meta, title, meeting_code: session.meta.meeting_code || (meeting_code ?? "") };
      } else if (event.type === "activity") {
        for (const { stream, sources } of event.changes) session.activity.set(stream, sources);
      } else if (event.type === "directory") {
        for (const entry of event.entries) {
          const known = session.directory.get(entry.participant);
          const sources = [.../* @__PURE__ */ new Set([...known?.sources ?? [], ...entry.sources ?? []])];
          session.directory.set(entry.participant, { ...known, ...entry, ...sources.length > 0 ? { sources } : {} });
        }
      }
    }
    /** The relay that took this session is gone (the extension was reloaded mid-call), and a new one
     *  asks for it: the same tracks go on under a new session, which needs a WebM header of its own and
     *  chunk numbers from 0. The daemon joins the two (`continues`). The adapter notices nothing. */
    restart(old) {
      this.session = null;
      if (old.phase === "live") this.notifyRecordingState(false);
      const tracks = [...old.tracks];
      void this.stopAll(old);
      this.startSession(old.platform, old.meta, old.id);
      const t = this.now();
      if (old.directory.size > 0) this.emit({ type: "directory", t, entries: [...old.directory.values()] });
      for (const [stream, { kind, track, participant, mixed }] of tracks) this.recordTrack(stream, kind, track, participant, mixed);
      const changes = tracks.flatMap(([stream]) => {
        const sources = old.activity.get(stream);
        return sources?.length ? [{ stream, sources }] : [];
      });
      if (changes.length > 0) this.emit({ type: "activity", t, changes });
    }
    recordTrack(stream, kind, track, participant, mixed) {
      const session = this.session;
      if (!session || session.phase !== "asking" && session.phase !== "live") return;
      if (session.used.has(stream)) {
        this.log(`stream ${stream} is already used in this session; stream ids are unique per session`);
        return;
      }
      session.used.add(stream);
      if (mixed && kind !== "lane") {
        this.log(`stream ${stream}: mixed is only for lanes, ignored`);
        mixed = void 0;
      }
      const entry = { track, kind, participant, mixed, announced: false, held: [], gone: false };
      session.tracks.set(stream, entry);
      if (session.phase === "live") this.startRecording(session, stream, entry);
    }
    startRecording(session, stream, entry) {
      let recording;
      try {
        recording = this.recorders().start(
          entry.track,
          (chunk) => this.onChunk(session, stream, entry, chunk),
          (reason) => void this.onRecorderEnded(session, stream, entry, reason)
        );
      } catch (error) {
        session.tracks.delete(stream);
        session.used.delete(stream);
        this.log(`cannot record ${stream}`, error);
        return;
      }
      entry.recording = recording;
      void recording.started.then((info) => this.announce(session, stream, entry, info));
    }
    announce(session, stream, entry, info) {
      if (entry.gone || this.session !== session || session.phase !== "live") return;
      entry.announced = true;
      this.emit({
        type: "stream_added",
        t: this.now(),
        stream,
        kind: entry.kind,
        ...entry.participant === void 0 ? {} : { participant: entry.participant },
        ...entry.mixed === void 0 ? {} : { mixed: entry.mixed },
        recorder_start: info.at
      });
      if (!info.running) {
        this.emit({ type: "raw", t: this.now(), kind: "audio_context_suspended", data: { stream } });
      }
      const held = entry.held;
      entry.held = [];
      for (const chunk of held) this.sendChunk(session, stream, chunk);
    }
    onChunk(session, stream, entry, chunk) {
      if (entry.announced) this.sendChunk(session, stream, chunk);
      else if (!entry.gone) entry.held.push(chunk);
    }
    sendChunk(session, stream, chunk) {
      if (this.session !== session || session.phase === "stopped") return;
      this.send({ type: "chunk", session: session.id, stream, ...chunk });
    }
    async stopTrack(stream) {
      const session = this.session;
      const entry = session?.tracks.get(stream);
      if (!session || !entry) return;
      session.tracks.delete(stream);
      entry.gone = true;
      entry.held = [];
      const t = this.now();
      if (!entry.recording) return;
      await this.stopRecording(entry.recording);
      if (entry.announced) this.emit({ type: "stream_removed", t, stream });
    }
    /** The recording stopped by itself (a recorder error, the track ended). */
    async onRecorderEnded(session, stream, entry, reason) {
      if (session.tracks.get(stream) !== entry) return;
      this.log(`recording of ${stream} ended: ${reason}`);
      session.tracks.delete(stream);
      entry.gone = true;
      const t = this.now();
      if (entry.recording) await this.stopRecording(entry.recording);
      if (entry.announced && this.session === session) this.emit({ type: "stream_removed", t, stream });
    }
    async stopRecording(recording) {
      try {
        await recording.stop();
      } catch (error) {
        this.log("recorder did not stop cleanly", error);
      }
    }
    async endSession(reason) {
      const session = this.session;
      if (!session) return;
      const t = this.now();
      if (session.phase === "stopped") {
        this.session = null;
        return;
      }
      if (session.phase === "stopping") {
        session.endRequested = true;
        return;
      }
      session.phase = "stopping";
      this.notifyRecordingState(false);
      await this.stopAll(session);
      if (this.session !== session) return;
      this.send({ type: "event", event: { type: "session_end", t, reason } });
      this.session = null;
    }
    /** Stops every recorder (the last chunks are still posted) and forgets the tracks. */
    async stopAll(session) {
      const entries = [...session.tracks.values()];
      const recordings = entries.flatMap((entry) => entry.recording ? [entry.recording] : []);
      session.tracks.clear();
      for (const entry of entries) {
        entry.gone = true;
        entry.held = [];
      }
      await Promise.all(recordings.map((recording) => this.stopRecording(recording)));
    }
    // ---- relay ---------------------------------------------------------------------------
    /** Never throws into adapter code: a message that cannot be posted (DataCloneError...) is logged. */
    send(message) {
      try {
        this.win.postMessage(toRelay(message), "*");
      } catch (error) {
        this.log("could not post to the relay", error);
      }
    }
    onMessage(event) {
      if (event.source !== this.win) return;
      const command = parseRelayMessage(event.data);
      if (command) void this.onCommand(command);
    }
    async onCommand(command) {
      if (command.cmd === "probe") {
        if (this.platform) this.hello(this.platform);
        return;
      }
      const session = this.session;
      if (!session || session.id !== command.session) return;
      if (command.cmd === "restart") {
        if (session.phase === "asking" || session.phase === "live") this.restart(session);
        return;
      }
      if (command.cmd === "allow") {
        if (session.phase !== "asking") return;
        if (!command.allow) {
          session.phase = "stopped";
          session.tracks.clear();
          return;
        }
        session.phase = "live";
        for (const [stream, entry] of [...session.tracks]) this.startRecording(session, stream, entry);
        this.notifyRecordingState(true);
        return;
      }
      if (session.phase === "stopped" || session.phase === "stopping") return;
      session.phase = "stopping";
      this.notifyRecordingState(false);
      await this.stopAll(session);
      session.phase = "stopped";
      this.send({ type: "stopped", session: session.id });
      if (session.endRequested && this.session === session) this.session = null;
    }
    notifyRecordingState(recording) {
      try {
        this.adapter?.recordingStateChanged?.(recording);
      } catch (error) {
        this.log("adapter recording state callback failed", error);
      }
    }
  };

  // src/page/recorder.ts
  var MIME_TYPE = "audio/webm;codecs=opus";
  var BITS_PER_SECOND = 32e3;
  var CHUNK_MS = 2e3;
  var STOP_TIMEOUT_MS = RECORDER_STOP_TIMEOUT_MS;
  var CONTEXT_WAIT_MS = 5e3;
  var SAMPLE_RATE2 = 48e3;
  var GESTURES = ["pointerdown", "keydown", "click"];
  function createRecorders(env, now = Date.now, log = () => void 0) {
    let current = null;
    let defaultRate = false;
    let gesturesHooked = false;
    const open = /* @__PURE__ */ new Set();
    const resume = (shared) => {
      if (shared.ctx.state === "suspended") shared.ctx.resume().catch(() => void 0);
    };
    const resumeAll = () => open.forEach(resume);
    const acquire = () => {
      if (!current) {
        const ctx = defaultRate ? new env.AudioContext() : new env.AudioContext({ sampleRate: SAMPLE_RATE2 });
        current = { ctx, users: 0 };
        open.add(current);
        if (!gesturesHooked) {
          gesturesHooked = true;
          for (const gesture of GESTURES) env.addEventListener(gesture, resumeAll, true);
        }
      }
      current.users++;
      resume(current);
      return current;
    };
    const release = (shared) => {
      shared.users--;
      if (shared.users > 0) return;
      open.delete(shared);
      if (current === shared) current = null;
      shared.ctx.close().catch(() => void 0);
    };
    return {
      start(track, onChunk, onEnded = () => void 0) {
        const input = new env.MediaStream([track]);
        let shared;
        let source;
        const connect = () => {
          shared = acquire();
          try {
            source = shared.ctx.createMediaStreamSource(input);
          } catch (error) {
            current = current === shared ? null : current;
            release(shared);
            throw error;
          }
        };
        try {
          connect();
        } catch (error) {
          if (defaultRate) throw error;
          log("48 kHz audio context refused, using the default rate", error);
          defaultRate = true;
          connect();
        }
        let sink = null;
        let tornDown = false;
        let onTrackEnded = null;
        const teardown = () => {
          if (tornDown) return;
          tornDown = true;
          if (onTrackEnded) track.removeEventListener("ended", onTrackEnded);
          source.disconnect();
          if (sink) {
            sink.pause();
            sink.srcObject = null;
          }
          release(shared);
        };
        let recorder;
        let seq = 0;
        let chain = Promise.resolve();
        let settle;
        const started = new Promise((resolve) => settle = resolve);
        let waitTimer;
        let onState;
        const settleStart = (running) => {
          clearTimeout(waitTimer);
          if (onState) shared.ctx.removeEventListener("statechange", onState);
          settle({ at: now(), running });
        };
        let stopping = null;
        const stop = () => {
          stopping ??= (async () => {
            settleStart(false);
            const stopped = new Promise((resolve) => {
              recorder.onstop = () => resolve();
              if (recorder.state === "inactive") resolve();
              else recorder.stop();
            });
            let timer;
            const timeout = new Promise((resolve) => timer = setTimeout(resolve, STOP_TIMEOUT_MS));
            await Promise.race([stopped, timeout]);
            clearTimeout(timer);
            await chain;
            teardown();
          })();
          return stopping;
        };
        let ended = false;
        const end = (reason, detail) => {
          if (ended || stopping) return;
          ended = true;
          log(`recording ended: ${reason}`, detail);
          void stop().then(() => onEnded(reason));
        };
        try {
          if (env.Audio) {
            sink = new env.Audio();
            sink.muted = true;
            sink.srcObject = input;
            sink.play().catch((error) => log("audio sink did not start", error));
          }
          const destination = shared.ctx.createMediaStreamDestination();
          source.connect(destination);
          recorder = new env.MediaRecorder(destination.stream, { mimeType: MIME_TYPE, audioBitsPerSecond: BITS_PER_SECOND });
          recorder.ondataavailable = (event) => {
            const t = now();
            const blob = event.data;
            if (!blob || blob.size === 0) return;
            const chunkSeq = seq++;
            chain = chain.then(async () => onChunk({ seq: chunkSeq, t, data: bytesToBase64(new Uint8Array(await blob.arrayBuffer())) })).catch((error) => log("chunk dropped", error));
          };
          recorder.onerror = (event) => end("error", event);
          recorder.onstart = () => {
            if (tornDown || stopping) return;
            if (shared.ctx.state === "running") return settleStart(true);
            onState = () => shared.ctx.state === "running" && settleStart(true);
            shared.ctx.addEventListener("statechange", onState);
          };
          waitTimer = setTimeout(() => settleStart(false), CONTEXT_WAIT_MS);
          recorder.start(CHUNK_MS);
        } catch (error) {
          clearTimeout(waitTimer);
          teardown();
          throw error;
        }
        onTrackEnded = () => end("track_ended");
        track.addEventListener("ended", onTrackEnded);
        return { started, stop };
      }
    };
  }

  // src/page/main.ts
  var adapters = [createMeetAdapter(), createTelemostAdapter(), createDiscordAdapter(), createZoomAdapter()];
  if (typeof window !== "undefined" && "document" in globalThis) {
    const win = window;
    new Core({
      win,
      adapters,
      recorders: () => createRecorders(window, Date.now, (...args) => console.warn("[pleed]", ...args))
    }).start();
  }
})();
