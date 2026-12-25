/**
 * Turns the camera and / or the microphone off when a Google Meet or Telemost call is joined, if the
 * user asked for it (`shared/join-off.ts`). It presses the page's own button, so the page stays in
 * charge of the device and of what it shows; it has nothing to do with recording.
 *
 * Speed: a MutationObserver from `document_start`, so the button is pressed in the same task that
 * put it on the page (no polling), before the join button can be used.
 *
 * Once per join: each device is «armed» until the page shows it off inside the call, or the user
 * touches it. Until then an «on» that the page itself brings back is switched off again (Meet turns
 * both devices on when the browser's permission prompt is answered). After that nothing is pressed
 * until the next join.
 *
 * Buttons and their state are read from attributes, never from labels: the UI language does not matter.
 */

import { DEVICES, JOIN_OFF_DEFAULT, JOIN_OFF_KEYS, loadJoinOff, type Device, type JoinOff } from "../shared/join-off";
import { meetingCode } from "../page/adapters/meet/dom";

/** How long an «off» must last inside the call: Meet may drop the lobby's mute while it lets a guest in. */
export const SETTLE_MS = 3000;
/** An «on» this soon after a key press is the user's own (a shortcut, push-to-talk). */
export const KEY_MS = 1000;
/** A device still on after this much pressing is left alone: the page does not listen. */
export const GIVE_UP_MS = 15_000;
/** Presses per device and join: a page that keeps undoing them is left alone after that. */
export const MAX_PRESSES = 12;

export interface Control {
  el: HTMLElement;
  off: boolean;
  /** False: pressing now would not toggle the device (still loading, or the browser has not allowed it). */
  ready: boolean;
}

export interface CallPage {
  control(device: Device): Control | null;
  /** The call itself is shown, not the screen before it or the waiting room. */
  inCall(): boolean;
  /** Told on every page change; true when a new join has begun in the same document. */
  newJoin(): boolean;
  /** Press again when the device is still on after this long; doubled after every press. */
  retryMs: number;
}

type Doc = Pick<Document, "querySelector" | "querySelectorAll">;

const MEET_BUTTONS = 'button[data-is-muted], [role="button"][data-is-muted]';
const MEET_JSNAME: Record<Device, string> = { mic: "hw0c9", camera: "psRWwc" };
/** The icon font's ligature is the button's text: `mic` / `mic_off`, `videocam` / `videocam_off`. */
const MEET_ICON: Record<Device, RegExp> = { mic: /^mic(_|$)/, camera: /^videocam(_|$)/ };

export function meetPage(doc: Doc, path: () => string): CallPage {
  let code = meetingCode(path());
  return {
    // Loaded, Meet answers in about 20 ms. While it loads it may act on a press up to 0.3 s later, or lose it.
    retryMs: 500,
    control(device) {
      const all = [...doc.querySelectorAll<HTMLElement>(MEET_BUTTONS)];
      const el = all.find((e) => e.getAttribute("jsname") === MEET_JSNAME[device]) ?? all.find((e) => MEET_ICON[device].test((e.textContent ?? "").trim()));
      if (!el) return null;
      // Without the browser's permission the button carries a warning badge (its only svg) and opens a dialog.
      return { el, off: el.getAttribute("data-is-muted") === "true", ready: el.querySelector("svg") === null };
    },
    // Tiles are there only once we are in; the hang-up button alone also exists in the waiting room.
    inCall: () => doc.querySelector("[data-participant-id]") !== null,
    newJoin() {
      const now = meetingCode(path());
      const left = code !== "" && now !== code; // `/new` turning into the code is the same join
      code = now;
      return left;
    },
  };
}

const testId = (id: string) => `[data-testid="${id}"]`;

export function telemostPage(doc: Doc): CallPage {
  const inCall = () => doc.querySelector(testId("join-call-screen")) === null && doc.querySelector(testId("call-toolbar")) !== null;
  let wasIn = false;
  return {
    // The camera button changes only after the devices were reopened (0.6 s with a fast one): a press before that would undo the first.
    retryMs: 5000,
    control(device) {
      const name = device === "mic" ? "mic" : "camera";
      const on = doc.querySelector<HTMLElement>(testId(`turn-off-${name}-button`));
      const el = on ?? doc.querySelector<HTMLElement>(testId(`turn-on-${name}-button`));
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
    },
  };
}

interface DeviceState {
  armed: boolean;
  presses: number;
  /** The first press since the device was last seen off. */
  pressingSince: number | null;
  /** When the last press happened, until the page shows its result; and the wait before the next one. */
  pressedAt: number | null;
  waitMs: number;
  /** After that wait: has the page drawn a frame, so that its button can be believed? A page in a background
   *  tab or a covered window draws nothing and its button keeps the old state: a press by it would switch
   *  the device back on. */
  frame: "none" | "asked" | "drawn";
  /** Since when the device has been off inside the call. */
  offSince: number | null;
  wasOff: boolean;
}

const fresh = (): DeviceState => ({ armed: true, presses: 0, pressingSince: null, pressedAt: null, waitMs: 0, frame: "none", offSince: null, wasOff: false });

export interface JoinOffDeps {
  doc: Document;
  page: CallPage;
  /** The browser lets this page use the device (`false`: not yet, a press would only open a dialog;
   *  `undefined`: the browser has not answered). */
  allowed?: (device: Device) => boolean | undefined;
  now?: () => number;
  /** Calls back when the page is about to draw its next frame. */
  nextFrame?: (callback: () => void) => void;
}

export class JoinOffGuard {
  private settings: JoinOff = { ...JOIN_OFF_DEFAULT };
  private state: Record<Device, DeviceState> = { camera: fresh(), mic: fresh() };
  private observer: MutationObserver | null = null;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private keyAt = -Infinity;
  private readonly now: () => number;
  private readonly nextFrame: (callback: () => void) => void;

  constructor(private readonly deps: JoinOffDeps) {
    this.now = deps.now ?? (() => performance.now());
    this.nextFrame = deps.nextFrame ?? ((callback) => void requestAnimationFrame(callback));
  }

  /** The stored switches; called again when the user changes them. A page with both off is not watched. */
  configure(settings: JoinOff, late = false): void {
    this.followJoin(); // joins made while both switches were off
    // Switched on in the middle of a call: from the next join on.
    if (late && this.deps.page.inCall()) for (const d of DEVICES) if (settings[d] && !this.settings[d]) this.state[d].armed = false;
    this.settings = settings;
    if (settings.camera || settings.mic) this.watch();
    else this.unwatch();
  }

  private watch(): void {
    if (!this.observer) {
      this.observer = new MutationObserver(() => this.check());
      this.observer.observe(this.deps.doc, { subtree: true, childList: true, attributes: true, attributeFilter: ["data-is-muted", "data-testid", "disabled", "aria-disabled"] });
      this.deps.doc.addEventListener("click", this.onClick, true);
      this.deps.doc.addEventListener("keydown", this.onKey, true);
    }
    this.check();
  }

  private unwatch(): void {
    this.observer?.disconnect();
    this.observer = null;
    this.deps.doc.removeEventListener("click", this.onClick, true);
    this.deps.doc.removeEventListener("keydown", this.onKey, true);
    if (this.timer !== null) clearTimeout(this.timer);
    this.timer = null;
  }

  /** The user's own press on a device that is off: it is theirs from now on. */
  private readonly onClick = (event: Event): void => {
    if (!event.isTrusted) return;
    for (const device of DEVICES) {
      const control = this.deps.page.control(device);
      if (control?.off && event.composedPath().includes(control.el)) this.state[device].armed = false;
    }
  };

  private readonly onKey = (event: KeyboardEvent): void => {
    if (!event.isTrusted || event.key === "Enter") return;
    const target = event.target as HTMLElement | null;
    const typing = target?.isContentEditable === true || /^(INPUT|TEXTAREA)$/.test(target?.tagName ?? "");
    if (!typing || event.ctrlKey || event.metaKey) this.keyAt = this.now();
  };

  private followJoin(): void {
    if (this.deps.page.newJoin()) this.state = { camera: fresh(), mic: fresh() };
  }

  /** Is there a device on the page that still has to be switched off? */
  get waiting(): boolean {
    return DEVICES.some((d) => this.settings[d] && this.state[d].armed && this.deps.page.control(d)?.off === false);
  }

  /** Looks at the page and presses what has to be pressed. Cheap: it runs on every page change. */
  check(): void {
    this.followJoin();
    let next = Infinity;
    for (const device of DEVICES) if (this.settings[device] && this.state[device].armed) next = Math.min(next, this.checkDevice(device, this.state[device]));
    if (this.timer !== null) clearTimeout(this.timer);
    this.timer = Number.isFinite(next) ? setTimeout(() => this.check(), next) : null;
  }

  /** Returns in how many ms to look again even if the page does not change. */
  private checkDevice(device: Device, state: DeviceState): number {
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
    if (!control.off && control.ready && access === undefined) {
      state.offSince = null;
      return Infinity; // looked at again when the browser answers
    }
    // Not allowed by the browser is off too: a device allowed later in the call is the user's own choice.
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
      if (state.frame !== "drawn") return Infinity; // the frame callback looks again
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
  private askFrame(state: DeviceState): void {
    state.frame = "asked";
    const press = state.pressedAt;
    this.nextFrame(() =>
      this.nextFrame(() => {
        if (state.pressedAt !== press) return; // about an earlier press
        state.frame = "drawn";
        this.check();
      }),
    );
  }
}

/** The call page this document is, or null (Discord, Zoom, Telemost's outer page). */
export function callPageOf(win: Window): CallPage | null {
  const { hostname, pathname } = win.location;
  if (hostname === "meet.google.com") return meetPage(win.document, () => win.location.pathname);
  if (/^telemost\.(360\.)?yandex\.ru$/.test(hostname) && pathname.startsWith("/private-join/")) return telemostPage(win.document);
  return null;
}

interface Access {
  allowed(device: Device): boolean | undefined;
  start(guard: JoinOffGuard): void;
}

/** Chrome: the site's permission. */
function permittedDevices(win: Window): Access {
  const granted: Record<Device, boolean> = { camera: false, mic: false };
  return {
    allowed: (device) => granted[device],
    start(guard) {
      for (const device of DEVICES) {
        const name = (device === "mic" ? "microphone" : "camera") as PermissionName;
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
            granted[device] = true; // the browser cannot tell: go by the page alone
            guard.check();
          },
        );
      }
    },
  };
}

/** How often Firefox is asked whether the page has got its devices, while one waits to be switched off. */
export const ASK_MS = 100;
const KIND: Record<Device, MediaDeviceKind> = { camera: "videoinput", mic: "audioinput" };

/**
 * Firefox: has the page itself been given the device? Its permission state does not tell: after a one-time
 * yes it says `granted`, and yet the next page load asks again. A press while that question is open makes Meet
 * ask a second time; one answer then closes only one of Meet's two «Click Allow» screens, and the other
 * covers the page for good. The names of the devices are the sure sign: Firefox shows them to a page only
 * after it has opened a device of that kind.
 */
export function openedDevices(win: Pick<Window, "navigator">): Access {
  let opened: Record<Device, boolean | undefined> = { camera: undefined, mic: undefined };
  return {
    allowed: (device) => opened[device],
    start(guard) {
      const ask = async () => {
        if (guard.waiting && DEVICES.some((d) => !opened[d])) {
          try {
            // In a window without focus this waits until it has the focus again: one question at a time.
            const devices = await win.navigator.mediaDevices.enumerateDevices();
            const named = (device: Device) => devices.some((d) => d.kind === KIND[device] && d.label !== "");
            opened = { camera: named("camera"), mic: named("mic") };
          } catch {
            opened = { camera: false, mic: false };
          }
          guard.check();
        }
        if (DEVICES.some((d) => !opened[d])) setTimeout(() => void ask(), ASK_MS);
      };
      void ask();
    },
  };
}

/** Entry, called by relay.js at `document_start`. */
export function startJoinOff(win: Window): void {
  const page = callPageOf(win);
  if (!page) return;
  const access = /Firefox\//.test(win.navigator.userAgent) ? openedDevices(win) : permittedDevices(win);
  const guard: JoinOffGuard = new JoinOffGuard({ doc: win.document, page, allowed: access.allowed });
  access.start(guard);
  const store = chrome.storage.local;
  const read = (late: boolean) =>
    loadJoinOff(store).then(
      (settings) => guard.configure(settings, late),
      (error: unknown) => console.warn("[pleed] could not read the camera and microphone switches", error),
    );
  // Firefox puts a new version's scripts into pages that are open already: a call that is on by then was
  // joined long ago, and its microphone must not go off in mid-sentence.
  void read(win.document.readyState !== "loading");
  chrome.storage.onChanged.addListener((changes, area) => {
    if (area === "local" && Object.values(JOIN_OFF_KEYS).some((key) => key in changes)) void read(true);
  });
}
