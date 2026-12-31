"use strict";
(() => {
  // src/shared/messages.ts
  var PAGE_NOTICES = ["discord_dropped", "zoom_blocked"];
  function isExtensionPage(sender, runtimeId, origin) {
    if (sender.id !== runtimeId) return false;
    if (typeof sender.url === "string") return sender.url.startsWith(origin);
    return sender.tab === void 0;
  }
  function isTrustedPageCommand(sender, runtimeId, origin) {
    return isExtensionPage(sender, runtimeId, origin);
  }

  // src/shared/protocol.ts
  var PROTOCOL_VERSION = 1;
  var PLATFORM_HAS_TITLE = { meet: true, telemost: false, discord: true, zoom: false };
  function platformHasTitle(platform) {
    return PLATFORM_HAS_TITLE[platform] ?? true;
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
      if (!optional(e.continues, isStr)) return "continues must be a string";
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

  // src/shared/bridge.ts
  var BRIDGE_TAG = "pleed/1";
  var RECORDER_STOP_TIMEOUT_MS = 1500;
  var MAX_CHUNK_BASE64 = 2 * 1024 * 1024;
  var MAX_MEETING_CODE = 200;
  var isObj2 = (v) => typeof v === "object" && v !== null && !Array.isArray(v);
  var isMillis2 = (v) => typeof v === "number" && Number.isFinite(v) && v >= 0;
  var isSession = (v) => typeof v === "string" && SESSION_ID_RE.test(v);
  function toPage(message) {
    return { __ct: BRIDGE_TAG, from: "relay", ...message };
  }
  function parsePageMessage(data) {
    if (!isObj2(data) || data.__ct !== BRIDGE_TAG || data.from !== "page") return null;
    switch (data.type) {
      case "hello":
        return typeof data.platform === "string" && /^[a-z][a-z0-9]*$/.test(data.platform) ? { type: "hello", platform: data.platform, ...isSession(data.session) ? { session: data.session } : {} } : null;
      case "event": {
        if (!isObj2(data.event) || data.event.type === "consent") return null;
        return validateEvent(data.event) === null ? { type: "event", event: data.event } : null;
      }
      case "chunk": {
        const { session, stream, seq, t, data: bytes } = data;
        const ok = isSession(session) && typeof stream === "string" && STREAM_RE.test(stream) && typeof seq === "number" && Number.isInteger(seq) && seq >= 0 && isMillis2(t) && typeof bytes === "string" && bytes.length <= MAX_CHUNK_BASE64;
        return ok ? { type: "chunk", session, stream, seq, t, data: bytes } : null;
      }
      case "stopped":
        return isSession(data.session) ? { type: "stopped", session: data.session } : null;
      case "notice": {
        const { kind, code } = data;
        if (typeof kind !== "string" || !PAGE_NOTICES.includes(kind)) return null;
        if (code === void 0) return { type: "notice", kind };
        return typeof code === "number" && Number.isInteger(code) && code >= 0 && code <= 65535 ? { type: "notice", kind, code } : null;
      }
      case "sound": {
        const { missing, meeting_code } = data;
        return typeof missing === "boolean" && typeof meeting_code === "string" && meeting_code.length <= MAX_MEETING_CODE ? { type: "sound", missing, meeting_code } : null;
      }
      default:
        return null;
    }
  }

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

  // src/shared/join-off.ts
  var DEVICES = ["camera", "mic"];
  var JOIN_OFF_KEYS = { camera: "joinOffCamera", mic: "joinOffMic" };
  var JOIN_OFF_DEFAULT = { camera: false, mic: false };
  async function loadJoinOff(store) {
    const stored = await store.get(Object.values(JOIN_OFF_KEYS));
    return { camera: stored[JOIN_OFF_KEYS.camera] === true, mic: stored[JOIN_OFF_KEYS.mic] === true };
  }

  // src/page/adapters/meet/protobuf.ts
  var decoder = new TextDecoder("utf-8", { fatal: true });

  // src/page/adapters/meet/dom.ts
  var CODE_RE = /^\/([a-z]{3,4}-[a-z]{4}-[a-z]{3,4})(?:\/|$)/;
  var meetingCode = (pathname) => CODE_RE.exec(pathname)?.[1] ?? "";

  // src/content/join-off.ts
  var SETTLE_MS = 3e3;
  var KEY_MS = 1e3;
  var GIVE_UP_MS = 15e3;
  var MAX_PRESSES = 12;
  var MEET_BUTTONS = 'button[data-is-muted], [role="button"][data-is-muted]';
  var MEET_JSNAME = { mic: "hw0c9", camera: "psRWwc" };
  var MEET_ICON = { mic: /^mic(_|$)/, camera: /^videocam(_|$)/ };
  function meetPage(doc, path) {
    let code = meetingCode(path());
    return {
      // Loaded, Meet answers in about 20 ms. While it loads it may act on a press up to 0.3 s later, or lose it.
      retryMs: 500,
      control(device) {
        const all = [...doc.querySelectorAll(MEET_BUTTONS)];
        const el = all.find((e) => e.getAttribute("jsname") === MEET_JSNAME[device]) ?? all.find((e) => MEET_ICON[device].test((e.textContent ?? "").trim()));
        if (!el) return null;
        return { el, off: el.getAttribute("data-is-muted") === "true", ready: el.querySelector("svg") === null };
      },
      // Tiles are there only once we are in; the hang-up button alone also exists in the waiting room.
      inCall: () => doc.querySelector("[data-participant-id]") !== null,
      newJoin() {
        const now = meetingCode(path());
        const left = code !== "" && now !== code;
        code = now;
        return left;
      }
    };
  }
  var testId = (id) => `[data-testid="${id}"]`;
  function telemostPage(doc) {
    const inCall = () => doc.querySelector(testId("join-call-screen")) === null && doc.querySelector(testId("call-toolbar")) !== null;
    let wasIn = false;
    return {
      // The camera button changes only after the devices were reopened (0.6 s with a fast one): a press before that would undo the first.
      retryMs: 5e3,
      control(device) {
        const name = device === "mic" ? "mic" : "camera";
        const on = doc.querySelector(testId(`turn-off-${name}-button`));
        const el = on ?? doc.querySelector(testId(`turn-on-${name}-button`));
        return el && { el, off: on === null, ready: !el.hasAttribute("disabled") && el.getAttribute("aria-disabled") !== "true" };
      },
      inCall,
      newJoin() {
        if (inCall()) wasIn = true;
        else if (wasIn && doc.querySelector(testId("join-call-screen")) !== null) {
          wasIn = false;
          return true;
        }
        return false;
      }
    };
  }
  var fresh = () => ({ armed: true, presses: 0, pressingSince: null, pressedAt: null, waitMs: 0, frame: "none", offSince: null, wasOff: false });
  var JoinOffGuard = class {
    constructor(deps) {
      this.deps = deps;
      this.now = deps.now ?? (() => performance.now());
      this.nextFrame = deps.nextFrame ?? ((callback) => void requestAnimationFrame(callback));
    }
    deps;
    settings = { ...JOIN_OFF_DEFAULT };
    state = { camera: fresh(), mic: fresh() };
    observer = null;
    timer = null;
    keyAt = -Infinity;
    now;
    nextFrame;
    /** The stored switches; called again when the user changes them. A page with both off is not watched. */
    configure(settings, late = false) {
      this.followJoin();
      if (late && this.deps.page.inCall()) {
        for (const d of DEVICES) if (settings[d] && !this.settings[d]) this.state[d].armed = false;
      }
      this.settings = settings;
      if (settings.camera || settings.mic) this.watch();
      else this.unwatch();
    }
    watch() {
      if (!this.observer) {
        this.observer = new MutationObserver(() => this.check());
        this.observer.observe(this.deps.doc, { subtree: true, childList: true, attributes: true, attributeFilter: ["data-is-muted", "data-testid", "disabled", "aria-disabled"] });
        this.deps.doc.addEventListener("click", this.onClick, true);
        this.deps.doc.addEventListener("keydown", this.onKey, true);
      }
      this.check();
    }
    unwatch() {
      this.observer?.disconnect();
      this.observer = null;
      this.deps.doc.removeEventListener("click", this.onClick, true);
      this.deps.doc.removeEventListener("keydown", this.onKey, true);
      if (this.timer !== null) clearTimeout(this.timer);
      this.timer = null;
    }
    /** The user's own press on a device that is off: it is theirs from now on. */
    onClick = (event) => {
      if (!event.isTrusted) return;
      for (const device of DEVICES) {
        const control = this.deps.page.control(device);
        if (control?.off && event.composedPath().includes(control.el)) this.state[device].armed = false;
      }
    };
    onKey = (event) => {
      if (!event.isTrusted || event.key === "Enter") return;
      const target = event.target;
      const typing = target?.isContentEditable === true || /^(INPUT|TEXTAREA)$/.test(target?.tagName ?? "");
      if (!typing || event.ctrlKey || event.metaKey) this.keyAt = this.now();
    };
    followJoin() {
      if (this.deps.page.newJoin()) this.state = { camera: fresh(), mic: fresh() };
    }
    /** Is there a device on the page that still has to be switched off? */
    get waiting() {
      return DEVICES.some((d) => this.settings[d] && this.state[d].armed && this.deps.page.control(d)?.off === false);
    }
    /** Looks at the page and presses what has to be pressed. Cheap: it runs on every page change. */
    check() {
      this.followJoin();
      let next = Infinity;
      for (const device of DEVICES) if (this.settings[device] && this.state[device].armed) next = Math.min(next, this.checkDevice(device, this.state[device]));
      if (this.timer !== null) clearTimeout(this.timer);
      this.timer = Number.isFinite(next) ? setTimeout(() => this.check(), next) : null;
    }
    /** Returns in how many ms to look again even if the page does not change. */
    checkDevice(device, state) {
      const { page, allowed } = this.deps;
      const control = page.control(device);
      if (!control) return Infinity;
      const now = this.now();
      if (control.off) {
        state.wasOff = true;
        state.pressedAt = null;
        state.pressingSince = null;
      }
      const access = allowed ? allowed(device) : true;
      if (!control.off && control.ready && access === void 0) {
        state.offSince = null;
        return Infinity;
      }
      if (control.off || !control.ready || !access) {
        if (!page.inCall()) {
          state.offSince = null;
          return Infinity;
        }
        state.offSince ??= now;
        const left = SETTLE_MS - (now - state.offSince);
        if (left > 0) return left;
        state.armed = false;
        return Infinity;
      }
      state.offSince = null;
      if (state.wasOff && now - this.keyAt < KEY_MS) {
        state.armed = false;
        return Infinity;
      }
      state.wasOff = false;
      if (state.pressedAt !== null) {
        const left = state.waitMs - (now - state.pressedAt);
        if (left > 0) return left;
        if (state.frame === "none") this.askFrame(state);
        if (state.frame !== "drawn") return Infinity;
      }
      state.pressingSince ??= now;
      if (state.presses >= MAX_PRESSES || now - state.pressingSince >= GIVE_UP_MS) {
        state.armed = false;
        return Infinity;
      }
      state.presses++;
      state.waitMs = state.pressedAt === null ? page.retryMs : state.waitMs * 2;
      state.pressedAt = now;
      state.frame = "none";
      control.el.click();
      return state.waitMs;
    }
    /** Two frames: the page's own update may be queued behind our callback in the first one. */
    askFrame(state) {
      state.frame = "asked";
      const press = state.pressedAt;
      this.nextFrame(
        () => this.nextFrame(() => {
          if (state.pressedAt !== press) return;
          state.frame = "drawn";
          this.check();
        })
      );
    }
  };
  function callPageOf(win) {
    const { hostname, pathname } = win.location;
    if (hostname === "meet.google.com") return meetPage(win.document, () => win.location.pathname);
    if (/^telemost\.(360\.)?yandex\.ru$/.test(hostname) && pathname.startsWith("/private-join/")) return telemostPage(win.document);
    return null;
  }
  function permittedDevices(win) {
    const granted = { camera: false, mic: false };
    return {
      allowed: (device) => granted[device],
      start(guard) {
        for (const device of DEVICES) {
          const name = device === "mic" ? "microphone" : "camera";
          win.navigator.permissions.query({ name }).then(
            (status) => {
              const update = () => {
                granted[device] = status.state === "granted";
                guard.check();
              };
              status.addEventListener("change", update);
              update();
            },
            () => {
              granted[device] = true;
              guard.check();
            }
          );
        }
      }
    };
  }
  var ASK_MS = 100;
  var KIND = { camera: "videoinput", mic: "audioinput" };
  function openedDevices(win) {
    let opened = { camera: void 0, mic: void 0 };
    return {
      allowed: (device) => opened[device],
      start(guard) {
        const ask = async () => {
          if (guard.waiting && DEVICES.some((d) => !opened[d])) {
            try {
              const devices = await win.navigator.mediaDevices.enumerateDevices();
              const named = (device) => devices.some((d) => d.kind === KIND[device] && d.label !== "");
              opened = { camera: named("camera"), mic: named("mic") };
            } catch {
              opened = { camera: false, mic: false };
            }
            guard.check();
          }
          if (DEVICES.some((d) => !opened[d])) setTimeout(() => void ask(), ASK_MS);
        };
        void ask();
      }
    };
  }
  function startJoinOff(win) {
    const page = callPageOf(win);
    if (!page) return;
    const access = /Firefox\//.test(win.navigator.userAgent) ? openedDevices(win) : permittedDevices(win);
    const guard = new JoinOffGuard({ doc: win.document, page, allowed: access.allowed });
    access.start(guard);
    const store = chrome.storage.local;
    const read = (late) => loadJoinOff(store).then(
      (settings) => guard.configure(settings, late),
      (error) => console.warn("[pleed] could not read the camera and microphone switches", error)
    );
    void read(win.document.readyState !== "loading");
    chrome.storage.onChanged.addListener((changes, area) => {
      if (area === "local" && Object.values(JOIN_OFF_KEYS).some((key) => key in changes)) void read(true);
    });
  }

  // src/shared/lang.ts
  function pickLang(tag) {
    return tag?.toLowerCase().startsWith("ru") ? "ru" : "en";
  }

  // src/content/consent.ts
  var ACCENT = "#4f46e5";
  var INDIGO = "#6366f1";
  var BRAND = "#a5b4fc";
  var SVG_NS = "http://www.w3.org/2000/svg";
  var PLATFORM_NAMES = {
    en: { meet: "Google Meet", zoom: "Zoom", discord: "Discord", telemost: "Telemost" },
    ru: { meet: "Google Meet", zoom: "Zoom", discord: "Discord", telemost: "\u0422\u0435\u043B\u0435\u043C\u043E\u0441\u0442" }
  };
  function bannerPlatformName(platform, lang) {
    return PLATFORM_NAMES[lang][platform] ?? platform;
  }
  var RU_LOCATIVE = { telemost: "\u0422\u0435\u043B\u0435\u043C\u043E\u0441\u0442\u0435" };
  function platformAfterPreposition(platform, lang) {
    return lang === "ru" ? RU_LOCATIVE[platform] ?? bannerPlatformName(platform, lang) : bannerPlatformName(platform, lang);
  }
  var TEXT = {
    en: {
      title: "Record this call?",
      question: (platform) => `Record this call in ${platform}?`,
      always: (platform) => `Always record calls in ${platform}`,
      hint: "You can change this in the extension settings",
      yes: "Record",
      no: "No"
    },
    ru: {
      title: "\u0417\u0430\u043F\u0438\u0441\u0430\u0442\u044C \u0437\u0432\u043E\u043D\u043E\u043A?",
      question: (platform) => `\u0417\u0430\u043F\u0438\u0441\u0430\u0442\u044C \u0437\u0432\u043E\u043D\u043E\u043A \u0432 ${platform}?`,
      always: (platform) => `\u0412\u0441\u0435\u0433\u0434\u0430 \u0437\u0430\u043F\u0438\u0441\u044B\u0432\u0430\u0442\u044C \u0437\u0432\u043E\u043D\u043A\u0438 \u0432 ${platform}`,
      hint: "\u042D\u0442\u043E \u043C\u043E\u0436\u043D\u043E \u043F\u043E\u043C\u0435\u043D\u044F\u0442\u044C \u0432 \u043D\u0430\u0441\u0442\u0440\u043E\u0439\u043A\u0430\u0445 \u0440\u0430\u0441\u0448\u0438\u0440\u0435\u043D\u0438\u044F",
      yes: "\u0417\u0430\u043F\u0438\u0441\u0430\u0442\u044C",
      no: "\u041D\u0435\u0442"
    }
  };
  function styled(doc, tag, css) {
    const element = doc.createElement(tag);
    Object.assign(element.style, css);
    return element;
  }
  function logoMark(doc) {
    const svg = doc.createElementNS(SVG_NS, "svg");
    const set = (element, attributes) => {
      for (const [name, value] of Object.entries(attributes)) element.setAttribute(name, value);
    };
    set(svg, { viewBox: "0 0 24 24", width: "40", height: "40", fill: "none", "stroke-linecap": "round", "aria-hidden": "true" });
    svg.style.flex = "none";
    const square = doc.createElementNS(SVG_NS, "rect");
    set(square, { x: "1", y: "1", width: "22", height: "22", rx: "7", fill: ACCENT });
    const bars = doc.createElementNS(SVG_NS, "g");
    set(bars, { stroke: "#ffffff", "stroke-width": "2.2" });
    for (const [x, y1, y2] of [["7", "10", "14"], ["10.33", "6.5", "17.5"], ["13.67", "8.5", "15.5"], ["17", "11", "13"]]) {
      const bar = doc.createElementNS(SVG_NS, "line");
      set(bar, { x1: x, y1, x2: x, y2 });
      bars.append(bar);
    }
    svg.append(square, bars);
    return svg;
  }
  var INDIGO_RGB = "99,102,241";
  var RING = `0 0 0 3px rgba(${INDIGO_RGB},0.35)`;
  var RESTING_SHADOW = `0 18px 48px rgba(0,0,0,0.5), ${RING}`;
  var SLIDE_MS = 220;
  function mediaMatches(doc, query) {
    try {
      return doc.defaultView?.matchMedia?.(query).matches === true;
    } catch {
      return false;
    }
  }
  var prefersReducedMotion = (doc) => mediaMatches(doc, "(prefers-reduced-motion: reduce)");
  function animateIn(doc, host, box, rgb = INDIGO_RGB) {
    if (prefersReducedMotion(doc)) return;
    if (typeof host.animate !== "function") return;
    host.animate(
      [
        { opacity: 0, transform: "translateX(-50%) translateY(-12px)" },
        { opacity: 1, transform: "translateX(-50%) translateY(0)" }
      ],
      { duration: SLIDE_MS, easing: "ease-out" }
    );
    box.animate(
      [
        { boxShadow: `0 18px 48px rgba(0,0,0,0.5), 0 0 0 3px rgba(${rgb},0.75)` },
        { boxShadow: `0 18px 48px rgba(0,0,0,0.5), 0 0 0 16px rgba(${rgb},0)` }
      ],
      { duration: 1e3, iterations: 3, delay: SLIDE_MS, easing: "ease-out" }
    );
  }
  function bannerHost(doc) {
    return styled(doc, "div", {
      position: "fixed",
      top: "16px",
      left: "50%",
      transform: "translateX(-50%)",
      width: "470px",
      maxWidth: "calc(100vw - 32px)",
      zIndex: "2147483647"
    });
  }
  function islandBox(doc, boxShadow) {
    const box = styled(doc, "div", {
      boxSizing: "border-box",
      width: "100%",
      padding: "12px 12px 12px 14px",
      background: "rgba(22,22,28,0.86)",
      color: "#ffffff",
      font: "15px/1.35 system-ui, -apple-system, sans-serif",
      border: "1px solid rgba(255,255,255,0.1)",
      borderRadius: "26px",
      boxShadow
    });
    box.style.setProperty("backdrop-filter", "blur(18px) saturate(1.4)");
    box.style.setProperty("-webkit-backdrop-filter", "blur(18px) saturate(1.4)");
    return box;
  }
  function showConsentBanner(options) {
    const { doc } = options;
    const lang = pickLang(options.language);
    const text = TEXT[lang];
    const platform = bannerPlatformName(options.platform, lang);
    const inPlatform = platformAfterPreposition(options.platform, lang);
    const host = bannerHost(doc);
    try {
      return build(options, host, text, platform, inPlatform);
    } catch (error) {
      host.remove();
      throw error;
    }
  }
  function build(options, host, text, platform, inPlatform) {
    const { doc } = options;
    const root = host.attachShadow({ mode: "closed" });
    const motion = !prefersReducedMotion(doc);
    const forced = mediaMatches(doc, "(forced-colors: active)");
    const box = islandBox(doc, RESTING_SHADOW);
    box.setAttribute("role", "dialog");
    box.setAttribute("aria-label", text.question(inPlatform));
    let decided = false;
    const decide = (decision) => {
      if (decided) return;
      decided = true;
      const always = decision === "yes" && alwaysBox.checked;
      close();
      options.onDecision({ decision, always });
    };
    const heading = styled(doc, "div", { display: "flex", flexWrap: "wrap", alignItems: "center", gap: "10px 12px" });
    const title = styled(doc, "div", { flex: "1 1 150px", minWidth: "0", display: "flex", flexDirection: "column" });
    const label = styled(doc, "span", {
      fontSize: "17px",
      fontWeight: "650",
      lineHeight: "1.2",
      whiteSpace: "nowrap",
      overflow: "hidden",
      textOverflow: "ellipsis"
    });
    label.setAttribute("aria-live", "polite");
    label.textContent = text.title;
    const source = styled(doc, "span", {
      marginTop: "2px",
      fontSize: "12.5px",
      color: "rgba(255,255,255,0.62)",
      whiteSpace: "nowrap",
      overflow: "hidden",
      textOverflow: "ellipsis"
    });
    const brand = styled(doc, "span", { color: BRAND, fontWeight: "600" });
    brand.textContent = "pleed";
    source.append(brand, doc.createTextNode(` \xB7 ${platform}`));
    title.append(label, source);
    const button = (caption, decision, primary) => {
      const element = styled(doc, "button", {
        flex: "none",
        marginLeft: primary ? "auto" : "",
        height: "44px",
        padding: "0 20px",
        border: "0",
        borderRadius: "999px",
        background: primary ? "linear-gradient(180deg,#6d6af8,#4f46e5)" : "rgba(255,255,255,0.12)",
        boxShadow: primary ? "0 6px 16px rgba(79,70,229,0.45)" : "",
        color: "#ffffff",
        font: "inherit",
        fontSize: "15px",
        fontWeight: "650",
        whiteSpace: "nowrap",
        cursor: "pointer"
      });
      element.type = "button";
      element.textContent = caption;
      element.addEventListener("click", () => decide(decision));
      return element;
    };
    heading.append(logoMark(doc), title, button(text.yes, "yes", true), button(text.no, "no", false));
    const separator = styled(doc, "div", { height: "1px", background: "rgba(255,255,255,0.1)", margin: "12px 2px 10px" });
    const alwaysBox = styled(doc, "input", { position: "absolute", opacity: "0", width: "1px", height: "1px", margin: "0", pointerEvents: "none" });
    alwaysBox.type = "checkbox";
    alwaysBox.checked = false;
    alwaysBox.setAttribute("role", "switch");
    alwaysBox.setAttribute("aria-describedby", "pleed-always-hint");
    const knob = styled(doc, "span", {
      position: "absolute",
      top: "3px",
      left: "3px",
      width: "16px",
      height: "16px",
      borderRadius: "50%",
      background: "#ffffff",
      boxShadow: "0 1px 2px rgba(0,0,0,0.3)",
      transform: "translateX(0px)",
      transition: motion ? "transform 0.2s" : ""
    });
    knob.dataset.knob = "";
    const track = styled(doc, "span", {
      position: "relative",
      flex: "none",
      width: "36px",
      height: "22px",
      borderRadius: "999px",
      background: "rgba(255,255,255,0.22)",
      transition: motion ? "background 0.2s" : ""
    });
    if (forced) {
      track.style.setProperty("forced-color-adjust", "none");
      knob.style.setProperty("forced-color-adjust", "none");
      track.style.border = "2px solid CanvasText";
      track.style.boxSizing = "border-box";
      knob.style.top = "1px";
      knob.style.left = "1px";
      knob.style.boxShadow = "";
    }
    track.append(knob);
    const alwaysRow = styled(doc, "label", {
      position: "relative",
      display: "flex",
      alignItems: "center",
      gap: "10px",
      padding: "0 2px",
      fontSize: "13.5px",
      lineHeight: "1.3",
      color: "rgba(255,255,255,0.85)",
      cursor: "pointer"
    });
    alwaysRow.title = text.hint;
    const alwaysText = doc.createElement("span");
    alwaysText.textContent = text.always(inPlatform);
    alwaysRow.append(alwaysBox, track, alwaysText);
    const hint = doc.createElement("span");
    hint.id = "pleed-always-hint";
    hint.hidden = true;
    hint.textContent = text.hint;
    let focused = false;
    let usingPointer = false;
    const paint = () => {
      const on = alwaysBox.checked;
      alwaysBox.setAttribute("aria-checked", String(on));
      const ring = focused && !usingPointer;
      if (forced) {
        track.style.background = on ? "Highlight" : "Canvas";
        knob.style.background = on ? "HighlightText" : "CanvasText";
        track.style.outline = ring ? "2px solid Highlight" : "";
        track.style.outlineOffset = "2px";
      } else {
        track.style.background = on ? INDIGO : "rgba(255,255,255,0.22)";
        track.style.boxShadow = ring ? `0 0 0 2px #16161c, 0 0 0 4px ${BRAND}` : "";
      }
      knob.style.transform = on ? "translateX(14px)" : "translateX(0px)";
    };
    alwaysBox.addEventListener("change", paint);
    alwaysBox.addEventListener("focus", () => (focused = true, paint()));
    alwaysBox.addEventListener("blur", () => (focused = false, usingPointer = false, paint()));
    paint();
    box.append(heading, separator, alwaysRow, hint);
    root.addEventListener("pointerdown", () => (usingPointer = true, paint()), true);
    root.addEventListener("keydown", (event) => {
      usingPointer = false;
      paint();
      if (event.key === "Escape") decide("no");
    });
    root.append(box);
    (doc.body ?? doc.documentElement).append(host);
    try {
      animateIn(doc, host, box);
    } catch {
    }
    function close() {
      host.remove();
    }
    return { host, root, close };
  }

  // src/content/alert.ts
  var AMBER_RGB = "249,171,0";
  var GAP_PX = 12;
  var TEXT2 = {
    en: {
      title: "Cannot record",
      body: (platform) => `You are in a call in ${platform}, but pleed does not hear it. Reload the tab and join again. If that does not help, record this call another way.`,
      dismiss: "Got it"
    },
    ru: {
      title: "\u041D\u0435 \u043C\u043E\u0433\u0443 \u0437\u0430\u043F\u0438\u0441\u0430\u0442\u044C",
      body: (platform) => `\u0412\u044B \u0432 \u0441\u043E\u0437\u0432\u043E\u043D\u0435 \u0432 ${platform}, \u043D\u043E pleed \u0435\u0433\u043E \u043D\u0435 \u0441\u043B\u044B\u0448\u0438\u0442. \u041F\u0435\u0440\u0435\u0437\u0430\u0433\u0440\u0443\u0437\u0438\u0442\u0435 \u0432\u043A\u043B\u0430\u0434\u043A\u0443 \u0438 \u0432\u043E\u0439\u0434\u0438\u0442\u0435 \u0441\u043D\u043E\u0432\u0430. \u0415\u0441\u043B\u0438 \u043D\u0435 \u043F\u043E\u043C\u043E\u0436\u0435\u0442, \u0437\u0430\u043F\u0438\u0448\u0438\u0442\u0435 \u044D\u0442\u043E\u0442 \u0441\u043E\u0437\u0432\u043E\u043D \u0434\u0440\u0443\u0433\u0438\u043C \u0441\u043F\u043E\u0441\u043E\u0431\u043E\u043C.`,
      dismiss: "\u041F\u043E\u043D\u044F\u0442\u043D\u043E"
    }
  };
  function showNoSoundAlert(options) {
    const { doc } = options;
    const lang = pickLang(options.language);
    const text = TEXT2[lang];
    const host = bannerHost(doc);
    if (options.below?.isConnected) host.style.top = `${Math.round(options.below.getBoundingClientRect().bottom) + GAP_PX}px`;
    const root = host.attachShadow({ mode: "closed" });
    const close = () => host.remove();
    const box = islandBox(doc, `0 18px 48px rgba(0,0,0,0.5), 0 0 0 3px rgba(${AMBER_RGB},0.6)`);
    box.setAttribute("role", "alert");
    const row = styled(doc, "div", { display: "flex", alignItems: "center", gap: "12px" });
    const words = styled(doc, "div", { flex: "1 1 auto", minWidth: "0" });
    const title = styled(doc, "div", { fontSize: "17px", fontWeight: "650", lineHeight: "1.2", color: `rgb(${AMBER_RGB})` });
    title.textContent = text.title;
    const body = styled(doc, "div", { marginTop: "4px", fontSize: "13.5px", lineHeight: "1.35", color: "rgba(255,255,255,0.85)" });
    body.textContent = text.body(platformAfterPreposition(options.platform, lang));
    words.append(title, body);
    const dismiss = styled(doc, "button", {
      flex: "none",
      height: "44px",
      padding: "0 18px",
      border: "0",
      borderRadius: "999px",
      background: "rgba(255,255,255,0.12)",
      color: "#ffffff",
      font: "inherit",
      fontWeight: "650",
      cursor: "pointer"
    });
    dismiss.type = "button";
    dismiss.textContent = text.dismiss;
    dismiss.addEventListener("click", close);
    row.append(logoMark(doc), words, dismiss);
    box.append(row);
    root.append(box);
    (doc.body ?? doc.documentElement).append(host);
    try {
      animateIn(doc, host, box, AMBER_RGB);
    } catch {
    }
    return { host, root, close };
  }

  // src/content/relay.ts
  var MAX_BUFFER_MS = 10 * 60 * 1e3;
  var TITLE_WAIT_MS = 1e4;
  var NOTICE_TTL_MS = 30 * 6e4;
  var CONFIG_TIMEOUT_MS = 5e3;
  var CONFIG_RETRY_START_MS = 1e3;
  var CONFIG_RETRY_MAX_MS = 15e3;
  var MAX_BUFFER_BYTES = 64 * 1024 * 1024;
  var FLUSH_BATCH_CHARS = 1024 * 1024;
  var MAX_BUFFER_EVENTS = 1e4;
  var SEND_QUEUE_MAX_CHARS = MAX_BUFFER_BYTES + 32 * 1024 * 1024;
  var SEND_RETRY_START_MS = 250;
  var SEND_RETRY_MAX_MS = 5e3;
  var STOP_ACK_TIMEOUT_MS = RECORDER_STOP_TIMEOUT_MS + 3500;
  var MODES = ["always", "ask", "manual"];
  var BLANK = /^[\t\n\v\f\r \u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]*$/;
  var normalize = (text) => text.normalize("NFKC").toLowerCase();
  function isExcluded(patterns, ...texts) {
    const haystacks = texts.map(normalize);
    return patterns.some((pattern) => {
      const needle = normalize(pattern);
      return !BLANK.test(needle) && haystacks.some((text) => text.includes(needle));
    });
  }
  var Relay = class {
    win;
    runtime;
    showBanner;
    showAlert;
    log;
    platform = null;
    session = null;
    /** The recording's own state, and what the background was last told (`blocked` goes over it). */
    callState = null;
    tabState = null;
    /** The user is in a call whose sound the page cannot reach, and pleed was meant to record it. */
    noSound = false;
    alert = null;
    /** The last notice the page posted: for the popup only, never forwarded. */
    notice = null;
    /** The extension was reloaded under this page: nothing can be sent any more. */
    dead = false;
    /** Page messages are handled one at a time: `session_start` waits for the config. */
    queue = Promise.resolve();
    /** Messages for the background not handed over yet, in order (`n`); and those the background did
     *  not take, waiting for the retry timer. Sent at once while all is well. */
    outbox = [];
    retrying = [];
    /** Characters of every message not yet taken by the background (queued, in flight, retrying). */
    outboxChars = 0;
    sentCount = 0;
    retryTimer = null;
    retryMs = 0;
    /** Streams (per session) whose chunks are refused since the send queue overflowed. */
    lostStreams = /* @__PURE__ */ new Map();
    constructor(deps) {
      this.win = deps.win;
      this.runtime = deps.runtime;
      this.showBanner = deps.showBanner ?? showConsentBanner;
      this.showAlert = deps.showAlert ?? showNoSoundAlert;
      this.log = deps.log ?? ((...args) => console.warn("[pleed]", ...args));
    }
    start() {
      this.win.addEventListener("message", (event) => {
        if (event.source !== this.win) return;
        const message = parsePageMessage(event.data);
        if (message) this.queue = this.queue.then(() => this.onPageMessage(message)).catch((error) => this.log("relay error", error));
      });
      this.win.addEventListener("pagehide", () => this.onPageHide());
      this.runtime.onMessage.addListener((message, sender, sendResponse) => {
        if (!isTrustedPageCommand(sender, this.runtime.id, this.runtime.origin)) return false;
        const command = message;
        const owns = this.session !== null;
        if (command?.kind === "page_status") {
          const status = this.status();
          if (status) sendResponse(status);
        } else if (command?.kind === "page_session") sendResponse(this.pageSession());
        else if (command?.kind === "record_start") {
          const ok = this.recordStart();
          if (owns || this.noSound) sendResponse(ok ? { ok } : { ok, reason: this.refusal() });
        } else if (command?.kind === "record_stop") {
          const ok = this.recordStop();
          if (owns) sendResponse({ ok });
        }
        return false;
      });
      this.toPage({ cmd: "probe" });
    }
    // ---- popup commands -----------------------------------------------------------------
    status() {
      const platform = this.session?.platform ?? this.platform;
      if (!platform) return void 0;
      const state = this.pageState();
      const session = this.session;
      const notice = this.notice && Date.now() - this.notice.at < NOTICE_TTL_MS ? { notice: this.notice } : {};
      const extra = { ...notice, ...this.noSound ? { noSound: true } : {} };
      if (state === "recording" && session) {
        return { platform, state, session: session.id, title: session.title, startedAt: session.bufferedFrom, ...extra };
      }
      return { platform, state, ...extra };
    }
    /** For the background after the tab loaded something: the session this document owns (in any
     *  phase: a closed one may still have its end in the send queue) and the badge state. */
    pageSession() {
      return { session: this.session?.id ?? null, tabState: this.tabState };
    }
    pageState() {
      const session = this.session;
      if (!session) return "idle";
      switch (session.phase) {
        case "gate":
          return "buffering";
        case "pending":
          return session.mode === "ask" ? "consent" : "buffering";
        case "live":
        case "stopping":
          return "recording";
        case "closed":
          return session.why === "disabled" ? "disabled" : session.why === "excluded" ? "excluded" : "idle";
      }
    }
    /** Popup «Record this call»: the same as «Record» on the banner. */
    recordStart() {
      const session = this.session;
      if (!session) return false;
      if (session.phase === "gate") {
        session.consented = true;
        return true;
      }
      if (session.phase !== "pending") return false;
      this.goLive(session);
      return true;
    }
    /** Why `recordStart` said no. */
    refusal() {
      if (this.noSound) return "no_sound";
      const session = this.session;
      return session === null || session.why === "ended" ? "no_call" : "closed";
    }
    /** Popup «Stop». */
    recordStop() {
      const session = this.session;
      if (!session) return false;
      if (session.phase === "live") {
        this.stopLive(session);
        return true;
      }
      if (session.phase === "gate" || session.phase === "pending") {
        this.close(session, "declined", true);
        return true;
      }
      return false;
    }
    // ---- page messages ------------------------------------------------------------------
    async onPageMessage(message) {
      if (this.dead) return;
      switch (message.type) {
        case "hello":
          this.platform = message.platform;
          if (message.session !== void 0 && this.session === null) this.toPage({ cmd: "restart", session: message.session });
          return;
        case "event":
          return message.event.type === "session_start" ? this.onSessionStart(message.event) : this.onEvent(message.event);
        case "chunk":
          return this.onChunk(message);
        case "stopped":
          if (this.session?.id === message.session && this.session.phase === "stopping") this.finishStop(this.session);
          return;
        case "sound":
          return message.missing ? this.onSoundMissing(message.meeting_code) : this.clearNoSound();
        case "notice":
          this.notice = { kind: message.kind, ...message.code === void 0 ? {} : { code: message.code }, at: Date.now() };
      }
    }
    async onSessionStart(event) {
      const previous = this.session;
      if (previous && previous.phase !== "closed") {
        if (previous.phase !== "stopping" || previous.id === event.session) return;
        this.finishStop(previous);
      }
      this.notice = null;
      const config = await this.fetchConfig();
      const session = {
        id: event.session,
        platform: event.platform,
        mode: "ask",
        exclude: [],
        phase: "gate",
        buffer: [],
        bufferedFrom: event.started_at,
        bufferedBytes: 0,
        bufferedEvents: 0,
        title: event.title,
        code: event.meeting_code,
        // A platform that never names its calls (Telemost, Zoom) has nothing to wait for.
        titleKnown: event.title.trim() !== "" || !platformHasTitle(event.platform),
        consented: false,
        configKnown: false,
        gateSince: Date.now(),
        banner: null,
        timers: []
      };
      this.session = session;
      if (config === "unknown") {
        this.startBuffering(session, event);
        this.retryConfig(session, CONFIG_RETRY_START_MS);
        return;
      }
      if (!this.applyConfig(session, config)) return this.deny(session, session.why ?? "unpaired");
      this.startBuffering(session, event);
      this.armTitleWait(session);
    }
    // ---- a call that cannot be heard ----------------------------------------------------
    /** The user is in a call and the page cannot reach its sound. Said out loud unless this call was not
     *  going to be recorded anyway: not paired, platform off, excluded, or the user already said no. In
     *  `manual` mode nobody expects a recording until they press the button, so only the popup knows. */
    async onSoundMissing(code) {
      const refused = () => this.session?.phase === "closed" && this.session.why !== "ended";
      if (this.noSound || !this.platform || refused()) return;
      const config = await this.fetchConfig();
      if (this.dead || config === null || refused()) return;
      const entry = config === "unknown" ? void 0 : config.platforms[this.platform];
      if (config !== "unknown" && (!config.paired || !entry?.enabled || isExcluded(config.exclude, code))) return;
      this.noSound = true;
      if (entry?.start === "manual" && this.callState !== "recording") return;
      this.setTabState(this.callState);
      try {
        this.alert = this.showAlert({
          doc: this.win.document,
          language: this.win.navigator.language,
          platform: this.platform,
          below: this.session?.banner?.host
        });
      } catch (error) {
        this.log("no-sound alert failed", error);
      }
    }
    clearNoSound() {
      if (!this.noSound) return;
      this.noSound = false;
      this.alert?.close();
      this.alert = null;
      this.setTabState(this.callState);
    }
    /** Takes the config's mode and exclude list; false (with `why` set) when the call must not be
     *  recorded at all: not paired, platform off, or excluded by its code or title. */
    applyConfig(session, config) {
      const entry = config?.platforms[session.platform];
      session.mode = entry && MODES.includes(entry.start) ? entry.start : "ask";
      session.exclude = config?.exclude ?? [];
      session.configKnown = true;
      session.why = !config?.paired ? "unpaired" : !entry?.enabled ? "disabled" : this.excludedNow(session) ? "excluded" : void 0;
      return session.why === void 0;
    }
    /** The page may record; audio and events wait in the buffer for at most 10 minutes, counted from
     *  the call's start. `ext_version` is stamped here: the page has no extension API. */
    startBuffering(session, event) {
      this.toPage({ cmd: "allow", session: session.id, allow: true });
      this.bufferEvent(session, { ...event, ext_version: this.runtime.version });
      const waited = Math.max(0, Date.now() - event.started_at);
      session.timers.push(setTimeout(() => this.onDeadline(session), Math.max(0, MAX_BUFFER_MS - waited)));
    }
    /** The gate opens when the title is known, or `TITLE_WAIT_MS` after the start without it. */
    armTitleWait(session) {
      if (session.titleKnown) return this.openGate(session);
      const left = TITLE_WAIT_MS - (Date.now() - session.gateSince);
      if (left <= 0) return this.openGate(session);
      session.timers.push(setTimeout(() => this.openGate(session), left));
    }
    retryConfig(session, delay) {
      session.timers.push(
        setTimeout(() => {
          void this.fetchConfig().then((config) => {
            if (this.session !== session || session.phase !== "gate" || this.dead) return;
            if (config === "unknown") return this.retryConfig(session, Math.min(CONFIG_RETRY_MAX_MS, delay * 2));
            if (this.applyConfig(session, config)) return this.armTitleWait(session);
            this.close(session, session.why ?? "unpaired", true);
          });
        }, delay)
      );
    }
    onEvent(event) {
      const session = this.session;
      if (!session || session.phase === "closed" || session.phase === "stopping") return;
      if (event.type === "title" && typeof event.title === "string") {
        session.title = event.title;
        session.titleKnown ||= event.title.trim() !== "";
        if (!session.code && typeof event.meeting_code === "string") session.code = event.meeting_code;
        if (this.excludedNow(session)) return this.exclude(session);
      }
      if (event.type === "session_end") return this.onSessionEnd(session, event);
      if (session.phase === "live") this.forwardEvent(session, event);
      else this.bufferEvent(session, event);
      if (event.type === "title" && session.titleKnown && session.phase === "gate") this.openGate(session);
    }
    bufferEvent(session, event) {
      session.buffer.push({ kind: "event", event });
      session.bufferedBytes += JSON.stringify(event).length;
      if (++session.bufferedEvents > MAX_BUFFER_EVENTS || session.bufferedBytes > MAX_BUFFER_BYTES) {
        this.close(session, "overflow", true);
      }
    }
    onChunk(message) {
      const session = this.session;
      if (!session || session.id !== message.session) return;
      const chunk = { kind: "chunk", ...message };
      if (session.phase === "live" || session.phase === "stopping") {
        this.send(chunk);
      } else if (session.phase === "gate" || session.phase === "pending") {
        session.buffer.push({ kind: "chunk", message: chunk });
        session.bufferedBytes += message.data.length;
        if (message.t - session.bufferedFrom > MAX_BUFFER_MS || session.bufferedBytes > MAX_BUFFER_BYTES) {
          this.close(session, "overflow", true);
        }
      }
    }
    onSessionEnd(session, event) {
      if (session.phase === "gate") {
        if (session.mode !== "always" && !session.consented) return this.close(session, "ended", false);
        this.openGate(session);
      }
      if (session.phase === "live") {
        this.forwardEvent(session, event);
        this.close(session, "ended", false);
      } else if (session.phase !== "closed") {
        this.close(session, "ended", false);
      }
    }
    // ---- the gate and the consent -------------------------------------------------------
    excludedNow(session) {
      return isExcluded(session.exclude, session.title, session.code);
    }
    /** The title is known (or 10 s passed, or the call ended): the exclude check decides, then the mode. */
    openGate(session) {
      if (session.phase !== "gate" || !session.configKnown) return;
      if (this.excludedNow(session)) return this.exclude(session);
      if (session.mode === "always" || session.consented) return this.goLive(session);
      session.phase = "pending";
      if (session.mode === "ask") {
        this.setTabState("consent");
        this.showAskBanner(session);
      }
    }
    showAskBanner(session) {
      try {
        session.banner = this.showBanner({
          doc: this.win.document,
          language: this.win.navigator.language,
          platform: session.platform,
          onDecision: ({ decision, always }) => {
            session.banner = null;
            if (session.phase !== "pending") return;
            if (decision !== "yes") return this.close(session, "declined", true);
            this.goLive(session);
            if (always) this.send({ kind: "set_platform_start", platform: session.platform, start: "always" });
          }
        });
      } catch (error) {
        this.log("consent banner failed", error);
        this.close(session, "declined", true);
      }
    }
    onDeadline(session) {
      if (session.phase === "gate" || session.phase === "pending") this.close(session, "timeout", true);
    }
    goLive(session) {
      this.clearTimers(session);
      session.banner?.close();
      session.banner = null;
      const buffered = session.buffer;
      session.buffer = [];
      session.phase = "live";
      this.setTabState("recording");
      const events = buffered.flatMap((item) => item.kind === "event" ? [item.event] : []);
      for (const batch of splitBySize(events, FLUSH_BATCH_CHARS)) this.send({ kind: "events", session: session.id, events: batch });
      for (const item of buffered) if (item.kind === "chunk") this.send(item.message);
      if (session.mode !== "always") {
        const consent = {
          type: "consent",
          t: Date.now(),
          mode: session.mode,
          decision: "yes",
          buffered_from: session.bufferedFrom
        };
        this.forwardEvent(session, consent);
      }
    }
    // ---- ending -------------------------------------------------------------------------
    /** A live recording is stopped on the user's word (or by a late exclude match): the page
     *  finishes its recorders, their last chunks still go out, then `session_end user_stop`. */
    stopLive(session) {
      session.phase = "stopping";
      this.toPage({ cmd: "stop", session: session.id });
      session.timers.push(setTimeout(() => this.finishStop(session), STOP_ACK_TIMEOUT_MS));
    }
    finishStop(session) {
      if (session.phase !== "stopping") return;
      this.forwardEvent(session, { type: "session_end", t: Date.now(), reason: "user_stop" });
      this.close(session, "stopped", false);
    }
    /** The meeting matches the exclude list. Before the first forward nothing ever leaves. A live
     *  recording ends at once as `user_stop`: the page is told to stop, no further chunk is
     *  forwarded (the recorders' last chunks cover the time around the match), and the rest is
     *  dropped. What was forwarded before the match stays in the daemon: it cannot be recalled. */
    exclude(session) {
      if (session.phase === "live") {
        this.forwardEvent(session, { type: "session_end", t: Date.now(), reason: "user_stop" });
        this.close(session, "stopped", true);
      } else {
        this.close(session, "excluded", true);
      }
    }
    deny(session, why) {
      this.toPage({ cmd: "allow", session: session.id, allow: false });
      this.close(session, why, false);
    }
    /** Nothing more is forwarded. `stopPage`: the page's recorders stop and the buffer is dropped. */
    close(session, why, stopPage) {
      this.clearTimers(session);
      session.banner?.close();
      session.banner = null;
      session.buffer = [];
      session.phase = "closed";
      session.why = why;
      if (stopPage) this.toPage({ cmd: "stop", session: session.id });
      if (why !== "ended") this.clearNoSound();
      this.setTabState(null);
    }
    clearTimers(session) {
      for (const timer of session.timers) clearTimeout(timer);
      session.timers = [];
    }
    onPageHide() {
      this.clearNoSound();
      const session = this.session;
      if (!session) return;
      if (session.phase === "live" || session.phase === "stopping") {
        this.forwardEvent(session, { type: "session_end", t: Date.now(), reason: "page_closed" });
      }
      if (session.phase !== "closed") this.close(session, "ended", false);
    }
    // ---- talking out --------------------------------------------------------------------
    forwardEvent(session, event) {
      this.send({ kind: "events", session: session.id, events: [event] });
    }
    setTabState(call) {
      this.callState = call;
      const state = this.noSound ? "blocked" : call;
      if (this.tabState === state) return;
      this.tabState = state;
      this.send({ kind: "tab_state", state });
    }
    /** Hands a message to the background. Messages go out at once and in order; one the background
     *  did not take (its service worker is restarting) is retried with backoff, and while a retry is
     *  pending later messages wait behind it, so a stream's chunks keep their order and no chunk is lost
     *  to a passing hiccup. Only an orphaned content script (the extension was reloaded) stops it all. */
    send(message) {
      if (this.dead) return;
      if (this.runtime.isAlive && !this.runtime.isAlive()) return this.die("the extension was reloaded or removed");
      let size;
      if (message.kind === "chunk") {
        if (this.lostStreams.get(message.session)?.has(message.stream)) return;
        size = message.data.length;
        if (this.outboxChars + size > SEND_QUEUE_MAX_CHARS) return this.refuseStream(message);
      } else {
        size = JSON.stringify(message).length;
      }
      this.outbox.push({ n: this.sentCount++, message, size });
      this.outboxChars += size;
      this.pump();
    }
    /** The send queue is full: this stream loses its audio from here on, and the daemon is told. */
    refuseStream(chunk) {
      const lost = this.lostStreams.get(chunk.session) ?? /* @__PURE__ */ new Set();
      this.lostStreams.set(chunk.session, lost);
      lost.add(chunk.stream);
      this.log(`send queue full: audio of stream ${chunk.stream} is lost from chunk ${chunk.seq} on`);
      const marker = {
        type: "raw",
        t: Date.now(),
        kind: "lost_audio",
        data: { reason: "relay_queue_full", stream: chunk.stream, first_seq: chunk.seq }
      };
      this.send({ kind: "events", session: chunk.session, events: [marker] });
    }
    pump() {
      while (!this.dead && this.retryTimer === null && this.outbox.length > 0) this.dispatch(this.outbox.shift());
    }
    dispatch(item) {
      let delivery;
      try {
        delivery = this.runtime.sendMessage(item.message);
      } catch (error) {
        return this.die(error);
      }
      delivery.then(
        () => {
          this.outboxChars -= item.size;
          this.retryMs = 0;
        },
        (error) => {
          if (this.dead) return;
          if (isOrphaned(error) || this.runtime.isAlive?.() === false) return this.die(error);
          this.retrying.push(item);
          if (this.retryTimer !== null) return;
          if (this.retryMs === 0) this.log("background unreachable, retrying", error);
          this.retryMs = Math.min(SEND_RETRY_MAX_MS, this.retryMs ? this.retryMs * 2 : SEND_RETRY_START_MS);
          this.retryTimer = setTimeout(() => {
            this.retryTimer = null;
            const again = this.retrying.splice(0).sort((a, b) => a.n - b.n);
            this.outbox.unshift(...again);
            this.pump();
          }, this.retryMs);
        }
      );
    }
    /** The extension was reloaded under this page. Nothing can reach the background any more:
     *  tell the page to stop its recorders (they would encode into nothing), stop everything here,
     *  and go silent. Logged once. A reload of the page brings the new content scripts. */
    die(reason) {
      if (this.dead) return;
      this.dead = true;
      this.outbox.length = 0;
      this.retrying.length = 0;
      this.outboxChars = 0;
      if (this.retryTimer !== null) clearTimeout(this.retryTimer);
      this.retryTimer = null;
      this.log("pleed: the extension was reloaded; recording of this page stopped. Reload the page.", reason);
      this.alert?.close();
      this.alert = null;
      const session = this.session;
      if (session && session.phase !== "closed") {
        this.clearTimers(session);
        session.banner?.close();
        session.banner = null;
        session.buffer = [];
        session.phase = "closed";
        session.why = "ended";
        this.toPage({ cmd: "stop", session: session.id });
      }
    }
    toPage(message) {
      this.win.postMessage(toPage(message), "*");
    }
    /** The platform settings. `"unknown"` when the background did not answer (in time, or sensibly):
     *  ask again later. `null` only when this content script is orphaned. */
    async fetchConfig() {
      if (this.dead) return null;
      let timer;
      try {
        const reply = await Promise.race([
          this.runtime.sendMessage({ kind: "get_config" }),
          new Promise((resolve) => timer = setTimeout(() => resolve(null), CONFIG_TIMEOUT_MS))
        ]);
        return isConfigReply(reply) ? reply : "unknown";
      } catch (error) {
        if (isOrphaned(error) || this.runtime.isAlive?.() === false) {
          this.die(error);
          return null;
        }
        this.log("no config from the background yet", error);
        return "unknown";
      } finally {
        clearTimeout(timer);
      }
    }
  };
  function isOrphaned(error) {
    return /context invalidated/i.test(error instanceof Error ? error.message : String(error));
  }
  function isConfigReply(value) {
    if (typeof value !== "object" || value === null) return false;
    const reply = value;
    return typeof reply.paired === "boolean" && typeof reply.platforms === "object" && reply.platforms !== null && Array.isArray(reply.exclude);
  }
  if (typeof chrome !== "undefined" && chrome.runtime?.id) {
    startJoinOff(window);
    new Relay({
      win: window,
      runtime: {
        id: chrome.runtime.id,
        origin: chrome.runtime.getURL(""),
        version: chrome.runtime.getManifest().version,
        isAlive: () => {
          try {
            return Boolean(chrome.runtime?.id);
          } catch {
            return false;
          }
        },
        sendMessage: (message) => chrome.runtime.sendMessage(message),
        onMessage: chrome.runtime.onMessage
      }
    }).start();
  }
})();
