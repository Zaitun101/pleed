// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ASK_MS, GIVE_UP_MS, JoinOffGuard, SETTLE_MS, meetPage, startJoinOff, telemostPage, callPageOf, type CallPage } from "../src/content/join-off";
import { loadJoinOff, saveJoinOff, type Device } from "../src/shared/join-off";

const BOTH = { camera: true, mic: true };
let guard: JoinOffGuard | null = null;
let path = "/abc-defg-hij";
let frames: (() => void)[] = [];

beforeEach(() => {
  vi.useFakeTimers();
  document.body.replaceChildren();
  path = "/abc-defg-hij";
  frames = [];
});
afterEach(() => {
  guard?.configure({ camera: false, mic: false });
  guard = null;
  vi.useRealTimers();
});

/** Mutation observers run as microtasks. */
const flush = () => vi.advanceTimersByTimeAsync(0);
async function draw(): Promise<void> {
  for (let i = 0; i < 2; i++) for (const frame of frames.splice(0)) frame();
  await flush();
}

function start(page: CallPage, settings = BOTH, allowed?: (d: Device) => boolean | undefined): JoinOffGuard {
  guard = new JoinOffGuard({ doc: document, page, now: () => Date.now(), nextFrame: (cb) => frames.push(cb), ...(allowed ? { allowed } : {}) });
  guard.configure(settings);
  return guard;
}

/** The user's own events: jsdom's are always untrusted, so the listeners get what they read, directly. */
const listeners = () => guard as unknown as { onClick(e: unknown): void; onKey(e: unknown): void };
function userClick(el: HTMLElement): void {
  listeners().onClick({ isTrusted: true, composedPath: () => [el, document.body, document] });
  el.click();
}
const userKey = (target: HTMLElement, key: string, metaKey = false) => listeners().onKey({ isTrusted: true, target, key, metaKey, ctrlKey: false });

// ---- Meet ------------------------------------------------------------------------------------------

const JSNAME: Record<Device, string> = { mic: "hw0c9", camera: "psRWwc" };
const ICON: Record<Device, string> = { mic: "mic", camera: "videocam" };

function meetButton(device: Device, muted = false, opts: { listens?: boolean; jsname?: string } = {}): HTMLButtonElement & { presses: number } {
  const el = document.createElement("button") as HTMLButtonElement & { presses: number };
  el.presses = 0;
  el.setAttribute("jsname", opts.jsname ?? JSNAME[device]);
  const show = (off: boolean) => {
    el.dataset.isMuted = String(off);
    el.textContent = off ? `${ICON[device]}_off` : ICON[device];
  };
  show(muted);
  el.addEventListener("click", () => {
    el.presses++;
    if (opts.listens !== false) show(el.dataset.isMuted !== "true");
  });
  return el;
}
const setMuted = (el: HTMLElement, off: boolean) => (el.dataset.isMuted = String(off));
const tile = () => {
  const el = document.createElement("div");
  el.setAttribute("data-participant-id", "x");
  return el;
};
const meet = () => meetPage(document, () => path);

describe("Google Meet", () => {
  it("switches both off as soon as the buttons appear, without waiting for a timer", async () => {
    start(meet());
    const mic = meetButton("mic");
    const camera = meetButton("camera");
    document.body.append(mic, camera);
    await flush();
    expect([mic.dataset.isMuted, camera.dataset.isMuted]).toEqual(["true", "true"]);
    expect([mic.presses, camera.presses]).toEqual([1, 1]);
  });

  it("touches only the device that was asked for", async () => {
    start(meet(), { camera: true, mic: false });
    const mic = meetButton("mic");
    const camera = meetButton("camera");
    document.body.append(mic, camera);
    await flush();
    expect([mic.presses, camera.presses]).toEqual([0, 1]);
  });

  it("does nothing with both switches off", async () => {
    start(meet(), { camera: false, mic: false });
    const camera = meetButton("camera");
    document.body.append(camera);
    await flush();
    expect(camera.presses).toBe(0);
  });

  it("never switches on what is already off", async () => {
    start(meet());
    const camera = meetButton("camera", true);
    document.body.append(camera);
    await vi.advanceTimersByTimeAsync(20_000);
    expect(camera.presses).toBe(0);
  });

  it("finds the buttons by their icon when the jsname changes", async () => {
    start(meet());
    const mic = meetButton("mic", false, { jsname: "zzz" });
    const camera = meetButton("camera", false, { jsname: "yyy" });
    document.body.append(mic, camera);
    await flush();
    expect([mic.presses, camera.presses]).toEqual([1, 1]);
  });

  it("does not press a button that would only open the permission dialog", async () => {
    let allowed = false;
    const g = start(meet(), BOTH, () => allowed);
    const camera = meetButton("camera");
    document.body.append(camera);
    await flush();
    expect(camera.presses).toBe(0);
    allowed = true;
    camera.append(document.createElementNS("http://www.w3.org/2000/svg", "svg")); // the warning badge
    g.check();
    await flush();
    expect(camera.presses).toBe(0);
    camera.querySelector("svg")!.remove();
    await flush();
    expect(camera.dataset.isMuted).toBe("true");
  });

  it("switches off again what the page itself turns on in the lobby (the permission was just given)", async () => {
    start(meet());
    const camera = meetButton("camera");
    document.body.append(camera);
    await flush();
    await vi.advanceTimersByTimeAsync(20_000);
    setMuted(camera, false);
    await flush();
    expect(camera.dataset.isMuted).toBe("true");
    expect(camera.presses).toBe(2);
  });

  it("presses again when the loading page lost the press, but only once it has drawn a frame", async () => {
    start(meet());
    const camera = meetButton("camera", false, { listens: false });
    document.body.append(camera);
    await flush();
    await vi.advanceTimersByTimeAsync(10_000); // a background tab: nothing is drawn, the button cannot be believed
    expect(camera.presses).toBe(1);
    await draw();
    expect(camera.presses).toBe(2);
  });

  it("gives up on a page that does not listen", async () => {
    start(meet());
    const camera = meetButton("camera", false, { listens: false });
    document.body.append(camera);
    for (let i = 0; i < 100; i++) {
      await vi.advanceTimersByTimeAsync(GIVE_UP_MS / 50);
      await draw();
    }
    const { presses } = camera;
    expect(presses).toBeLessThan(8);
    await vi.advanceTimersByTimeAsync(60_000);
    await draw();
    expect(camera.presses).toBe(presses);
  });

  it("leaves a device the user switched on alone, in the lobby and in the call", async () => {
    start(meet());
    const camera = meetButton("camera");
    const mic = meetButton("mic");
    document.body.append(camera, mic);
    await flush();
    userClick(camera);
    await vi.advanceTimersByTimeAsync(5000);
    expect(camera.dataset.isMuted).toBe("false");
    expect(mic.dataset.isMuted).toBe("true");
    const inCall = meetButton("camera");
    camera.replaceWith(inCall, tile());
    await vi.advanceTimersByTimeAsync(5000);
    expect(inCall.presses).toBe(0);
  });

  it("a keyboard shortcut is the user's own too; typing a name is not", async () => {
    start(meet());
    const camera = meetButton("camera");
    const name = document.createElement("input");
    document.body.append(camera, name);
    await flush();
    userKey(name, "a");
    setMuted(camera, false);
    await flush();
    expect(camera.dataset.isMuted).toBe("true");
    userKey(document.body, "e", true);
    setMuted(camera, false);
    await flush();
    expect(camera.dataset.isMuted).toBe("false");
  });

  it("switches off in a call joined without a lobby, then stays out of it", async () => {
    start(meet());
    const camera = meetButton("camera");
    document.body.append(tile(), camera);
    await flush();
    expect(camera.dataset.isMuted).toBe("true");
    await vi.advanceTimersByTimeAsync(SETTLE_MS);
    setMuted(camera, false); // by a headset button, say
    await vi.advanceTimersByTimeAsync(5000);
    expect(camera.dataset.isMuted).toBe("false");
  });

  it("restores the mute that Meet drops while it lets a guest in", async () => {
    start(meet());
    const lobby = meetButton("mic");
    document.body.append(lobby);
    await flush();
    const mic = meetButton("mic");
    lobby.replaceWith(tile(), mic);
    await flush();
    expect(mic.dataset.isMuted).toBe("true");
  });

  it("another meeting in the same document is a new join; `/new` becoming a code is not", async () => {
    path = "/new";
    start(meet());
    const camera = meetButton("camera");
    document.body.append(camera);
    await flush();
    userClick(camera);
    path = "/abc-defg-hij";
    camera.dataset.testid = "x";
    await flush();
    expect(camera.dataset.isMuted).toBe("false");
    path = "/xyz-abcd-efg";
    camera.dataset.testid = "y";
    await flush();
    expect(camera.dataset.isMuted).toBe("true");
  });

  it("switched on in the middle of a call it waits for the next join; in the lobby it acts at once", async () => {
    const g = start(meet(), { camera: false, mic: false });
    const camera = meetButton("camera");
    const inCall = tile();
    document.body.append(camera, inCall);
    g.configure({ camera: true, mic: false }, true);
    await vi.advanceTimersByTimeAsync(5000);
    expect(camera.presses).toBe(0);
    g.configure({ camera: false, mic: false }, true);
    inCall.remove();
    const other = meetButton("mic");
    document.body.append(other);
    g.configure({ camera: false, mic: true }, true);
    await flush();
    expect(other.presses).toBe(1);
  });

  it("a device the browser allows only later in the call is the user's own choice", async () => {
    let allowed = false;
    const g = start(meet(), BOTH, () => allowed);
    const mic = meetButton("mic");
    document.body.append(tile(), mic);
    await vi.advanceTimersByTimeAsync(SETTLE_MS + 100);
    allowed = true;
    g.check();
    await vi.advanceTimersByTimeAsync(5000);
    expect(mic.presses).toBe(0);
  });

  it("switched on in another call than the page was opened with, it still waits for the next join", async () => {
    const g = start(meet(), { camera: false, mic: false });
    path = "/xyz-abcd-efg";
    const camera = meetButton("camera");
    document.body.append(tile(), camera);
    g.configure({ camera: true, mic: false }, true);
    await vi.advanceTimersByTimeAsync(5000);
    expect(camera.presses).toBe(0);
  });
});

// ---- Telemost --------------------------------------------------------------------------------------

type Mode = "initializing" | "on" | "off";
function telemostButton(device: Device, mode: Mode): HTMLButtonElement & { presses: number } {
  const el = document.createElement("button") as HTMLButtonElement & { presses: number };
  el.presses = 0;
  const show = (m: Mode) => {
    el.dataset.testid = m === "initializing" ? `initializing-${device}-button` : `turn-${m === "on" ? "off" : "on"}-${device}-button`;
    el.disabled = m === "initializing";
  };
  show(mode);
  el.addEventListener("click", () => {
    el.presses++;
    show(el.dataset.testid!.startsWith("turn-off") ? "off" : "on");
  });
  return el;
}
const byTestId = (id: string) => {
  const el = document.createElement("div");
  el.dataset.testid = id;
  return el;
};

describe("Telemost", () => {
  it("waits for the device buttons to initialise, then switches both off at once", async () => {
    start(telemostPage(document));
    const mic = telemostButton("mic", "initializing");
    const camera = telemostButton("camera", "initializing");
    document.body.append(byTestId("join-call-screen"), byTestId("call-toolbar"), mic, camera);
    await flush();
    expect(mic.presses + camera.presses).toBe(0);
    const [micOn, cameraOn] = [telemostButton("mic", "on"), telemostButton("camera", "on")];
    mic.replaceWith(micOn);
    camera.replaceWith(cameraOn);
    await flush();
    expect([micOn.dataset.testid, cameraOn.dataset.testid]).toEqual(["turn-on-mic-button", "turn-on-camera-button"]);
  });

  it("coming back to the join screen after a call is a new join", async () => {
    start(telemostPage(document));
    const screen = byTestId("join-call-screen");
    const camera = telemostButton("camera", "on");
    document.body.append(screen, byTestId("call-toolbar"), camera);
    await flush();
    screen.remove();
    await flush();
    userClick(camera); // on, by the user
    await vi.advanceTimersByTimeAsync(5000);
    expect(camera.dataset.testid).toBe("turn-off-camera-button");
    document.body.append(screen);
    await flush();
    expect(camera.dataset.testid).toBe("turn-on-camera-button");
  });
});

describe("where and what", () => {
  it("runs on Meet and on Telemost's call frame only", () => {
    const at = (url: string) => callPageOf({ location: new URL(url), document } as unknown as Window) !== null;
    expect(at("https://meet.google.com/abc-defg-hij")).toBe(true);
    expect(at("https://telemost.yandex.ru/private-join/123")).toBe(true);
    expect(at("https://telemost.360.yandex.ru/private-join/123")).toBe(true);
    expect(at("https://telemost.yandex.ru/j/123")).toBe(false);
    expect(at("https://discord.com/channels/1")).toBe(false);
    expect(at("https://app.zoom.us/wc/1")).toBe(false);
  });

  it("both switches are off until the user turns them on, and are stored apart", async () => {
    const data: Record<string, unknown> = {};
    const store = { get: async () => ({ ...data }), set: async (items: Record<string, unknown>) => void Object.assign(data, items) };
    expect(await loadJoinOff(store)).toEqual({ camera: false, mic: false });
    await Promise.all([saveJoinOff(store, "camera", true), saveJoinOff(store, "mic", true)]);
    await saveJoinOff(store, "mic", false);
    expect(await loadJoinOff(store)).toEqual({ camera: true, mic: false });
  });
});

describe("started by the browser (startJoinOff)", () => {
  let switches = { joinOffCamera: true, joinOffMic: true };
  let changed: (changes: object, area: string) => void = () => undefined;
  const stop = async () => {
    switches = { joinOffCamera: false, joinOffMic: false };
    changed(switches, "local");
    await flush();
    switches = { joinOffCamera: true, joinOffMic: true };
  };
  afterEach(async () => {
    await stop();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  /** Firefox names a device only to a page that has opened one of its kind. */
  const devices = (camera: boolean, mic: boolean) => [
    { kind: "videoinput", label: camera ? "Camera" : "" },
    { kind: "audioinput", label: mic ? "Microphone" : "" },
  ];
  let enumerateDevices = vi.fn(async () => devices(true, true));
  /** One-time access: Firefox says `granted` and still asks again, so nobody may go by this. */
  const query = vi.fn(async () => ({ state: "granted", addEventListener: () => undefined }));

  const inject = async (readyState: DocumentReadyState) => {
    vi.spyOn(document, "readyState", "get").mockReturnValue(readyState);
    const local = { get: async () => ({ ...switches }) };
    vi.stubGlobal("chrome", { storage: { local, onChanged: { addListener: (listener: typeof changed) => (changed = listener) } } });
    const location = { hostname: "meet.google.com", pathname: "/abc-defg-hij" };
    startJoinOff({ location, document, navigator: { userAgent: "Firefox/161", permissions: { query }, mediaDevices: { enumerateDevices } } } as unknown as Window);
    await flush();
  };

  it("into a call that is already on (the extension was updated): nothing is pressed", async () => {
    const mic = meetButton("mic");
    const camera = meetButton("camera");
    document.body.append(mic, camera, tile());
    await inject("complete");
    await vi.advanceTimersByTimeAsync(GIVE_UP_MS);
    expect([mic.presses, camera.presses]).toEqual([0, 0]);
  });

  it("into the screen before a call, or a page that is loading: both go off", async () => {
    for (const state of ["complete", "loading"] as const) {
      const mic = meetButton("mic");
      document.body.replaceChildren(mic);
      await inject(state);
      await vi.advanceTimersByTimeAsync(ASK_MS);
      expect(mic.dataset.isMuted).toBe("true");
      await stop();
    }
  });

  it("Firefox still asks about the devices: nothing is pressed until the page has got them", async () => {
    let answered = { camera: false, mic: false };
    enumerateDevices = vi.fn(async () => devices(answered.camera, answered.mic));
    const mic = meetButton("mic");
    const camera = meetButton("camera");
    document.body.replaceChildren(mic, camera); // no warning badge yet: Meet draws it later
    await inject("loading");
    await vi.advanceTimersByTimeAsync(GIVE_UP_MS * 2);
    expect([mic.presses, camera.presses]).toEqual([0, 0]);

    answered = { camera: false, mic: true }; // the microphone alone
    await vi.advanceTimersByTimeAsync(ASK_MS);
    expect([mic.presses, camera.presses]).toEqual([1, 0]);

    answered = { camera: true, mic: true };
    await vi.advanceTimersByTimeAsync(ASK_MS);
    expect([mic.presses, camera.presses]).toEqual([1, 1]);
    expect([mic.dataset.isMuted, camera.dataset.isMuted]).toEqual(["true", "true"]);

    const asked = enumerateDevices.mock.calls.length;
    await vi.advanceTimersByTimeAsync(ASK_MS * 50);
    expect(enumerateDevices.mock.calls.length).toBe(asked); // nothing left to ask about
  });

  it("Firefox does not answer while its window has no focus: asked once, pressed when it answers, even in the call", async () => {
    let answer: (list: ReturnType<typeof devices>) => void = () => undefined;
    enumerateDevices = vi.fn(() => new Promise<ReturnType<typeof devices>>((resolve) => (answer = resolve)));
    const camera = meetButton("camera");
    document.body.replaceChildren(camera, tile());
    await inject("loading");
    await vi.advanceTimersByTimeAsync(SETTLE_MS * 2);
    expect(enumerateDevices).toHaveBeenCalledTimes(1);
    expect(camera.presses).toBe(0);
    answer(devices(true, true));
    await flush();
    expect(camera.dataset.isMuted).toBe("true");
  });

  it("Firefox cannot name the devices: they are left alone", async () => {
    enumerateDevices = vi.fn(async () => Promise.reject(new Error("no")));
    const camera = meetButton("camera");
    document.body.replaceChildren(camera);
    await inject("loading");
    await vi.advanceTimersByTimeAsync(GIVE_UP_MS);
    expect(camera.presses).toBe(0);
  });
});
