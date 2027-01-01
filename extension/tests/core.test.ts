import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { BRIDGE_TAG, parsePageMessage, toPage, toRelay } from "../src/shared/bridge";
import { SESSION_ID_RE, isValidEvent, validateEvent } from "../src/shared/protocol";
import { Core, browserOf, type CoreWindow } from "../src/page/core";
import { Relay } from "../src/content/relay";
import { FakeRTC, FakeRecorders, FakeRuntime, FakeWindow, makeRig, testAdapter, track } from "./page-helpers";

beforeEach(() => {
  vi.useFakeTimers({ now: 1_796_292_930_000 });
  FakeRTC.constructed = 0;
});
afterEach(() => vi.useRealTimers());

const sessionStart = (win: FakeWindow) => win.fromPage("event").map((m) => m.event as Record<string, unknown>).find((e) => e.type === "session_start")!;

describe("RTCPeerConnection hook", () => {
  it("subclasses once and calls every adapter callback for each new peer connection", () => {
    const win = new FakeWindow();
    const a = testAdapter();
    const log = vi.fn();
    new Core({ win, adapters: [a.adapter], recorders: () => new FakeRecorders(), log }).start();
    const second = new Core({ win, adapters: [testAdapter().adapter], recorders: () => new FakeRecorders(), log });
    second.start();

    const Hooked = win.RTCPeerConnection;
    expect(Hooked).not.toBe(FakeRTC);
    expect(Object.getPrototypeOf(Hooked)).toBe(FakeRTC); // one subclass of the native one, not a chain
    expect(win.webkitRTCPeerConnection).toBe(Hooked);

    const pc = new Hooked({ iceServers: [] });
    expect(pc).toBeInstanceOf(FakeRTC);
    expect(FakeRTC.constructed).toBe(1);
    expect(a.state.pcs).toEqual([pc]);
    expect((Hooked as unknown as typeof FakeRTC).generateCertificate()).toBe("cert");
  });

  it("adapter error does not break page: a throwing attach leaves the original behaviour", () => {
    const win = new FakeWindow();
    const log = vi.fn();
    const adapter = testAdapter({
      attach(ctx) {
        ctx.onPeerConnection(() => {
          throw new Error("callback bug");
        });
        throw new Error("attach bug");
      },
    }).adapter;
    expect(() => new Core({ win, adapters: [adapter], recorders: () => new FakeRecorders(), log }).start()).not.toThrow();

    const pc = new win.RTCPeerConnection({ iceServers: [] });
    expect(pc).toBeInstanceOf(FakeRTC);
    expect(FakeRTC.constructed).toBe(1);
    expect(log).toHaveBeenCalledWith(expect.stringContaining("failed to attach"), expect.any(Error));
    expect(log).toHaveBeenCalledWith("peer connection callback failed", expect.any(Error));
  });

  it("installs the encoded-frame tap only for an adapter that asks for it", () => {
    const marker = () => ({ readable: new ReadableStream(), writable: new WritableStream() });
    const encodedWindow = () => {
      class Receiver {}
      (Receiver.prototype as unknown as Record<string, unknown>).createEncodedStreams = marker;
      const win: CoreWindow = Object.assign(new FakeWindow(), {
        RTCRtpReceiver: Receiver,
        AudioDecoder: class {} as unknown as typeof AudioDecoder,
        EncodedAudioChunk: class {} as unknown as typeof EncodedAudioChunk,
        MediaStreamTrackGenerator: class {} as unknown as CoreWindow["MediaStreamTrackGenerator"],
        TransformStream,
      });
      return { win, proto: Receiver.prototype as unknown as { createEncodedStreams: unknown } };
    };

    const quiet = encodedWindow();
    const without = testAdapter();
    new Core({ win: quiet.win, adapters: [without.adapter], recorders: () => new FakeRecorders() }).start();
    expect(quiet.proto.createEncodedStreams).toBe(marker); // the page's own streams are left alone
    expect(without.ctx().audioTap).toBeNull();

    const tapped = encodedWindow();
    const wants = testAdapter({ encodedTap: true });
    new Core({ win: tapped.win, adapters: [wants.adapter], recorders: () => new FakeRecorders() }).start();
    expect(tapped.proto.createEncodedStreams).not.toBe(marker);
    expect(wants.ctx().audioTap).toBeTruthy();
  });

  it("installs the encoded-frame tap with the hook, before the page script runs, and hands it to the adapter", () => {
    class Receiver {
      createEncodedStreams() {
        return { readable: new ReadableStream(), writable: new WritableStream() };
      }
    }
    const native = Receiver.prototype.createEncodedStreams;
    const win: CoreWindow = Object.assign(new FakeWindow(), {
      RTCRtpReceiver: Receiver,
      AudioDecoder: class {} as unknown as typeof AudioDecoder,
      EncodedAudioChunk: class {} as unknown as typeof EncodedAudioChunk,
      MediaStreamTrackGenerator: class {} as unknown as CoreWindow["MediaStreamTrackGenerator"],
      TransformStream,
    });
    const a = testAdapter({ encodedTap: true });
    new Core({ win, adapters: [a.adapter], recorders: () => new FakeRecorders() }).start();
    expect(Receiver.prototype.createEncodedStreams).not.toBe(native);
    expect(a.ctx().audioTap).toBeTruthy();
    expect(typeof a.ctx().audioTap!.whenTapped).toBe("function");

    const plain = testAdapter({ encodedTap: true });
    new Core({ win: new FakeWindow(), adapters: [plain.adapter], recorders: () => new FakeRecorders() }).start();
    expect(plain.ctx().audioTap).toBeNull(); // no encoded streams here: lanes stay on the track path
  });

  it("does not touch a page no adapter matches", () => {
    const win = new FakeWindow();
    const adapter = testAdapter({ matches: () => false }).adapter;
    new Core({ win, adapters: [adapter], recorders: () => new FakeRecorders() }).start();
    expect(win.RTCPeerConnection).toBe(FakeRTC);
    expect(win.fromPage("hello")).toEqual([]);
  });

  it("announces the platform, and again when the relay probes", () => {
    const rig = makeRig();
    expect(rig.win.fromPage("hello").map((m) => m.platform)).toEqual(["meet"]);
    rig.win.postMessage(toPage({ cmd: "probe" }));
    expect(rig.win.fromPage("hello")).toHaveLength(2);
  });
});

describe("session", () => {
  it("notifies audio probes only after the relay allows capture, and releases them on stop or end", async () => {
    const win = new FakeWindow();
    const recorders = new FakeRecorders();
    const recordingStateChanged = vi.fn();
    const page = testAdapter({ recordingStateChanged });
    new Core({ win, adapters: [page.adapter], recorders: () => recorders }).start();
    const begin = () => {
      const session = page.ctx().startSession({ meeting_code: "abc-defg-hij" });
      page.ctx().recordTrack("lane0", "lane", track());
      return session;
    };
    const denied = begin();
    expect(recordingStateChanged).not.toHaveBeenCalled();
    win.postMessage(toPage({ cmd: "allow", session: denied, allow: false }));
    expect(recordingStateChanged).not.toHaveBeenCalled();
    expect(recorders.started).toHaveLength(0);
    page.ctx().endSession("left");
    await vi.advanceTimersByTimeAsync(0);

    const stopped = begin();
    win.postMessage(toPage({ cmd: "allow", session: stopped, allow: true }));
    expect(recordingStateChanged.mock.calls).toEqual([[true]]);
    win.postMessage(toPage({ cmd: "stop", session: stopped }));
    expect(recordingStateChanged.mock.calls).toEqual([[true], [false]]);
    await vi.advanceTimersByTimeAsync(0);
    page.ctx().endSession("left");
    await vi.advanceTimersByTimeAsync(0);

    const ended = begin();
    win.postMessage(toPage({ cmd: "allow", session: ended, allow: true }));
    page.ctx().endSession("left");
    expect(recordingStateChanged.mock.calls).toEqual([[true], [false], [true], [false]]);
  });

  it("starts with a protocol-valid id and a valid session_start", () => {
    const rig = makeRig();
    const id = rig.page.ctx().startSession({ meeting_code: "abc-defg-hij", title: "Weekly" });
    expect(id).toMatch(SESSION_ID_RE);
    expect(id.startsWith("meet-20261203T")).toBe(true);
    expect(rig.page.ctx().sessionId()).toBe(id);
    const start = sessionStart(rig.win);
    expect(start).toMatchObject({
      type: "session_start",
      protocol: 1,
      session: id,
      platform: "meet",
      meeting_code: "abc-defg-hij",
      title: "Weekly",
      url: "https://meet.example/abc-defg-hij",
      started_at: 1_796_292_930_000,
      browser: "chrome/120",
    });
    expect(validateEvent(start)).toBeNull();
  });

  it("a second startSession returns the running session instead of starting another", () => {
    const rig = makeRig();
    const first = rig.page.ctx().startSession({ meeting_code: "a" });
    expect(rig.page.ctx().startSession({ meeting_code: "a" })).toBe(first);
    expect(rig.win.fromPage("event")).toHaveLength(1);
  });

  it("two tabs two sessions: two cores get different ids, each posts only its own", () => {
    let seed = 0;
    const a = makeRig({ random: () => (seed += 0.137) % 1 });
    const b = makeRig({ random: () => (seed += 0.291) % 1 });
    const idA = a.page.ctx().startSession({ meeting_code: "aaa" });
    const idB = b.page.ctx().startSession({ meeting_code: "bbb" });
    expect(idA).not.toBe(idB);
    expect(sessionStart(a.win).session).toBe(idA);
    expect(sessionStart(b.win).session).toBe(idB);
    expect(a.win.fromPage("event")).toHaveLength(1);
  });

  it("drops events without a session", () => {
    const rig = makeRig();
    rig.page.ctx().emit({ type: "title", t: 1, title: "x" });
    expect(rig.win.fromPage("event")).toEqual([]);
  });

  it("ignores messages that do not come from its own window", async () => {
    const rig = makeRig({ enabled: false });
    const id = await rig.join();
    rig.win.deliver(toPage({ cmd: "allow", session: id, allow: true }), { other: "frame" });
    await rig.addStream();
    expect(rig.recorders.started).toHaveLength(0);
  });

  it("browserOf reads the engine and its major version", () => {
    expect(browserOf("Mozilla/5.0 (X11; Linux) Gecko/20100101 Firefox/128.0")).toBe("firefox/128");
    expect(browserOf("Mozilla/5.0 AppleWebKit Chrome/120.0.0.0 Safari/537.36 Edg/120.0")).toBe("edge/120");
    expect(browserOf("curl/8")).toBe("unknown");
  });
});

describe("recording gate", () => {
  it("never starts a recorder before the relay allows, then starts the waiting tracks", async () => {
    const rig = makeRig({ mode: "always" });
    rig.page.ctx().startSession({ meeting_code: "a" });
    rig.page.ctx().recordTrack("s0", "participant", track("s0"), "p-s0");
    expect(rig.recorders.started).toHaveLength(0); // the relay has not answered yet
    await rig.flush();
    expect(rig.recorders.started).toHaveLength(1);
    const added = rig.win.fromPage("event").map((m) => m.event as Record<string, unknown>).find((e) => e.type === "stream_added")!;
    expect(added).toMatchObject({ stream: "s0", kind: "participant", participant: "p-s0", recorder_start: 1_796_292_930_000 });
    expect(validateEvent(added)).toBeNull();
  });

  it("recordTrack with a mixed spec announces it in stream_added", async () => {
    const rig = makeRig({ mode: "always" });
    const mixed = { signal: "multi" as const, on_lag_ms: 350, off_lag_ms: 1200 };
    rig.page.ctx().startSession({ meeting_code: "a" });
    rig.page.ctx().recordTrack("mix", "lane", track("mix"), undefined, mixed);
    rig.page.ctx().recordTrack("s1", "lane", track("s1"));
    await rig.flush();
    const added = rig.win.fromPage("event").map((m) => m.event as Record<string, unknown>).filter((e) => e.type === "stream_added");
    expect(added.find((e) => e.stream === "mix")).toMatchObject({ kind: "lane", mixed });
    expect(added.find((e) => e.stream === "s1")).not.toHaveProperty("mixed");
    expect(validateEvent(added[0])).toBeNull();
  });

  it.each([
    ["the platform is switched off", { enabled: false }],
    ["the extension is not paired", { paired: false }],
  ])("never records when %s", async (_name, options) => {
    const rig = makeRig(options);
    await rig.join();
    await rig.addStream("s0");
    await rig.flush();
    expect(rig.recorders.started).toHaveLength(0);
    expect(rig.win.fromRelay("allow")[0]).toMatchObject({ allow: false });
    expect(rig.runtime.forwarded).toEqual([]);
  });

  it("posts chunks with their seq and time, in order", async () => {
    const rig = makeRig({ mode: "always" });
    const id = await rig.join("Weekly");
    await rig.addStream("s0");
    rig.recorders.chunk(0, "AAAA");
    vi.setSystemTime(1_796_292_932_000);
    rig.recorders.chunk(0, "BBBB");
    const chunks = rig.win.fromPage("chunk");
    expect(chunks).toMatchObject([
      { session: id, stream: "s0", seq: 0, t: 1_796_292_930_000, data: "AAAA" },
      { session: id, stream: "s0", seq: 1, t: 1_796_292_932_000, data: "BBBB" },
    ]);
    expect(parsePageMessage(chunks[0])).not.toBeNull();
  });

  it("a recorder that cannot start does not break the call: no stream_added, logged", async () => {
    const rig = makeRig({ mode: "always" });
    await rig.join("Weekly");
    rig.recorders.failNext = true;
    await rig.addStream("s0");
    await rig.addStream("s1");
    expect(rig.recorders.started).toHaveLength(1);
    expect(rig.win.fromPage("event").filter((m) => (m.event as { type: string }).type === "stream_added")).toHaveLength(1);
    expect(rig.logs.some((l) => String(l[0]).includes("cannot record s0"))).toBe(true);
  });

  it("stopTrack sends the last chunk, then stream_removed", async () => {
    const rig = makeRig({ mode: "always" });
    await rig.join("Weekly");
    await rig.addStream("s0");
    rig.page.ctx().stopTrack("s0");
    await rig.flush();
    const order = rig.win.posted.filter((m) => m.from === "page" && (m.type === "chunk" || (m.event as { type?: string } | undefined)?.type === "stream_removed"));
    expect(order.map((m) => (m.type === "chunk" ? `chunk:${m.data}` : "stream_removed"))).toEqual(["chunk:final", "stream_removed"]);
  });

  it("endSession finishes the recorders first, then sends session_end", async () => {
    const rig = makeRig({ mode: "always" });
    await rig.join("Weekly");
    await rig.addStream("s0");
    rig.page.ctx().endSession("left");
    await rig.flush();
    const tail = rig.win.posted.filter((m) => m.from === "page").slice(-2);
    expect(tail.map((m) => m.type)).toEqual(["chunk", "event"]);
    expect(tail[1]!.event).toMatchObject({ type: "session_end", reason: "left" });
    expect(rig.page.ctx().sessionId()).toBeNull();
  });

  it("a stop command ends the recorders, posts their last chunk, answers stopped, then drops everything", async () => {
    const rig = makeRig({ mode: "always" });
    const id = await rig.join("Weekly");
    await rig.addStream("s0");
    const before = rig.win.posted.length;
    rig.win.postMessage(toPage({ cmd: "stop", session: id }));
    await rig.flush();
    const after = rig.win.posted.slice(before).filter((m) => m.from === "page");
    expect(after.map((m) => m.type)).toEqual(["chunk", "stopped"]);
    // nothing more leaves the page for this session, but the id stays so the adapter does not restart it
    const mark = rig.win.posted.length;
    await rig.addStream("s1");
    rig.page.ctx().emit({ type: "title", t: 1, title: "x" });
    expect(rig.recorders.started).toHaveLength(1);
    expect(rig.win.posted.slice(mark)).toEqual([]);
    expect(rig.page.ctx().sessionId()).toBe(id);
    rig.page.ctx().endSession("left"); // the call is really over: a new session may start
    expect(rig.page.ctx().sessionId()).toBeNull();
  });
});

describe("streams", () => {
  const types = (rig: ReturnType<typeof makeRig>) => rig.win.fromPage("event").map((m) => (m.event as { type: string }).type);

  it("a stream name is used once per session: reusing it after stopTrack is refused and logged", async () => {
    const rig = makeRig({ mode: "always" });
    await rig.join("Weekly");
    await rig.addStream("lane0");
    rig.page.ctx().stopTrack("lane0");
    await rig.flush();
    await rig.addStream("lane0"); // a new recorder would restart at seq 0 and the daemon would call it a duplicate
    expect(rig.recorders.started).toHaveLength(1);
    expect(types(rig).filter((t) => t === "stream_added")).toHaveLength(1);
    expect(rig.logs.some((l) => String(l[0]).includes("lane0") && String(l[0]).includes("already used"))).toBe(true);
  });

  it("a name that never started (the recorder failed) may be tried again", async () => {
    const rig = makeRig({ mode: "always" });
    await rig.join("Weekly");
    rig.recorders.failNext = true;
    await rig.addStream("s0");
    await rig.addStream("s0");
    expect(rig.recorders.started).toHaveLength(1);
  });

  it("announces a stream when its recorder really started, with that time; chunks wait for the announcement", async () => {
    const rig = makeRig({ mode: "always" });
    await rig.join("Weekly");
    rig.recorders.holdStart = true;
    await rig.addStream("s0");
    rig.recorders.chunk(0, "EARLY");
    await rig.flush();
    expect(types(rig)).toEqual(["session_start"]);
    expect(rig.win.fromPage("chunk")).toEqual([]);

    rig.recorders.announce(0, { at: 1_796_292_931_500, running: true });
    await rig.flush();
    const added = rig.win.fromPage("event").map((m) => m.event as Record<string, unknown>).find((e) => e.type === "stream_added")!;
    expect(added.recorder_start).toBe(1_796_292_931_500);
    expect(rig.win.fromPage("chunk").map((m) => m.data)).toEqual(["EARLY"]);
    const order = rig.win.posted.filter((m) => m.from === "page" && (m.type === "chunk" || m.type === "event")).map((m) => (m.type === "chunk" ? "chunk" : (m.event as { type: string }).type));
    expect(order).toEqual(["session_start", "stream_added", "chunk"]);
  });

  it("says so (raw diagnostic) when the audio context was still suspended at the start", async () => {
    const rig = makeRig({ mode: "always" });
    await rig.join("Weekly");
    rig.recorders.holdStart = true;
    await rig.addStream("s0");
    rig.recorders.announce(0, { at: 1_796_292_932_000, running: false });
    await rig.flush();
    expect(types(rig)).toEqual(["session_start", "stream_added", "raw"]);
    const raw = rig.win.fromPage("event")[2]!.event as Record<string, unknown>;
    expect(raw).toMatchObject({ kind: "audio_context_suspended", data: { stream: "s0" } });
    expect(validateEvent(raw)).toBeNull();
  });

  it("a track stopped before its recorder started leaves no trace", async () => {
    const rig = makeRig({ mode: "always" });
    await rig.join("Weekly");
    rig.recorders.holdStart = true;
    await rig.addStream("s0");
    rig.recorders.chunk(0, "EARLY");
    rig.page.ctx().stopTrack("s0");
    await rig.flush();
    expect(types(rig)).toEqual(["session_start"]);
    expect(rig.win.fromPage("chunk")).toEqual([]);
  });

  it("a recording that ends by itself (recorder error, track ended) is stopped and announced as removed", async () => {
    const rig = makeRig({ mode: "always" });
    await rig.join("Weekly");
    await rig.addStream("s0");
    rig.recorders.end(0, "track_ended");
    await rig.flush();
    expect(rig.recorders.started[0]!.stopped).toBe(true);
    expect(types(rig)).toEqual(["session_start", "stream_added", "stream_removed"]);
    rig.recorders.end(0, "error"); // a second report changes nothing
    await rig.flush();
    expect(types(rig)).toHaveLength(3);
  });
});

describe("a failing postMessage", () => {
  it("never throws into adapter code", async () => {
    const rig = makeRig({ mode: "always" });
    await rig.join("Weekly");
    rig.win.throwOnPost = new Error("DataCloneError");
    expect(() => rig.page.ctx().emit({ type: "title", t: 1, title: "x" })).not.toThrow();
    expect(rig.logs.some((l) => String(l[0]).includes("could not post"))).toBe(true);
    const fresh = makeRig({ mode: "always" });
    fresh.win.throwOnPost = new Error("DataCloneError");
    expect(() => fresh.page.ctx().startSession({ meeting_code: "a" })).not.toThrow();
  });
});

describe("page bridge", () => {
  it("accepts only well-formed tagged messages from the page", () => {
    const good = toRelay({ type: "event", event: { type: "title", t: 1, title: "x" } });
    expect(parsePageMessage(good)).not.toBeNull();
    expect(parsePageMessage({ ...(good as object), __ct: "other" })).toBeNull();
    expect(parsePageMessage({ __ct: BRIDGE_TAG, from: "relay", type: "hello", platform: "meet" })).toBeNull();
    expect(parsePageMessage(toRelay({ type: "event", event: { type: "title", title: "no t" } as never }))).toBeNull();
    expect(parsePageMessage({ __ct: BRIDGE_TAG, from: "page", type: "get_config" })).toBeNull();
    // the user's decision is the relay's alone
    expect(parsePageMessage(toRelay({ type: "event", event: { type: "consent", t: 1, mode: "ask", decision: "yes", buffered_from: 1 } }))).toBeNull();
    expect(parsePageMessage({ __ct: BRIDGE_TAG, from: "page", type: "chunk", session: "x", stream: "s0", seq: 0, t: 1, data: "AA" })).toBeNull();
  });
});

describe("page notices", () => {
  it("ctx.notice posts a notice message even without a session", () => {
    const win = new FakeWindow();
    const a = testAdapter();
    new Core({ win, adapters: [a.adapter], recorders: () => new FakeRecorders() }).start();
    a.ctx().notice("zoom_blocked");
    a.ctx().notice("discord_dropped", 4006);
    expect(win.fromPage("event")).toEqual([]); // no session was started
    expect(win.fromPage("notice").map(({ type, kind, code }) => ({ type, kind, code }))).toEqual([
      { type: "notice", kind: "zoom_blocked", code: undefined },
      { type: "notice", kind: "discord_dropped", code: 4006 },
    ]);
    expect(win.fromPage("notice").every((m) => parsePageMessage(m) !== null)).toBe(true);
  });
});

describe("sound missing", () => {
  it("ctx.soundMissing posts a message even without a session", () => {
    const win = new FakeWindow();
    const a = testAdapter();
    new Core({ win, adapters: [a.adapter], recorders: () => new FakeRecorders() }).start();
    a.ctx().soundMissing(true, "123");
    a.ctx().soundMissing(false);
    expect(win.fromPage("sound").map((m) => parsePageMessage(m))).toEqual([
      { type: "sound", missing: true, meeting_code: "123" },
      { type: "sound", missing: false, meeting_code: "" },
    ]);
  });
});

describe("the extension is reloaded mid-call", () => {
  /** A second relay in the same page, as Firefox injects one: the first is gone without a word. */
  const reload = (rig: ReturnType<typeof makeRig>, config = rig.runtime.config) => {
    const old = rig.win.listeners.message!.splice(0, 1); // the relay registered first, then the core
    expect(old).toHaveLength(1);
    const runtime = new FakeRuntime();
    runtime.config = config;
    const banners: unknown[] = [];
    const relay = new Relay({
      win: rig.win,
      runtime,
      log: () => undefined,
      showBanner: (options) => (banners.push(options), { host: {} as HTMLElement, root: {} as ShadowRoot, close: () => undefined }),
    });
    relay.start();
    return { runtime, relay, banners };
  };

  it("records the same tracks on, as a new session that continues the old one", async () => {
    const rig = makeRig();
    const first = await rig.join("Weekly", "abc-defg-hij");
    await rig.addStream("s0");
    const ctx = rig.page.ctx();
    ctx.emit({ type: "title", t: 1, title: "Weekly sync" });
    ctx.emit({ type: "directory", t: 1, entries: [{ participant: "p1", name: "Ann", sources: ["7"] }] });
    ctx.emit({ type: "directory", t: 2, entries: [{ participant: "p1", sources: ["8"] }] });
    ctx.emit({ type: "activity", t: 2, changes: [{ stream: "s0", sources: ["8"] }] });
    rig.recorders.chunk(0);
    await rig.flush();

    const { runtime } = reload(rig);
    await rig.flush();
    const events = runtime.forwarded.flatMap((m) => (m.kind === "events" ? m.events : [])) as Record<string, unknown>[];
    const start = events[0]!;
    expect(start).toMatchObject({ type: "session_start", continues: first, title: "Weekly sync", meeting_code: "abc-defg-hij" });
    expect(start.session).not.toBe(first);
    expect(events.map((e) => e.type)).toEqual(["session_start", "directory", "activity", "stream_added"]);
    expect(events[1]!.entries).toEqual([{ participant: "p1", name: "Ann", sources: ["7", "8"] }]);
    expect(events[2]!.changes).toEqual([{ stream: "s0", sources: ["8"] }]);
    for (const event of events) expect(isValidEvent(event)).toBe(true);

    expect(rig.recorders.started.map((r) => r.stopped)).toEqual([true, false]); // one recorder, a new header
    rig.recorders.chunk(1);
    await rig.flush();
    const chunks = runtime.forwarded.filter((m) => m.kind === "chunk");
    expect(chunks).toHaveLength(1);
    expect(chunks[0]).toMatchObject({ session: start.session, stream: "s0", seq: 0 });

    ctx.endSession("left"); // the adapter knows nothing of the change
    await rig.flush();
    expect(runtime.eventTypes.at(-1)).toBe("session_end");
  });

  it("asks again where the user is asked, and records nothing where the call is excluded", async () => {
    const asked = makeRig({ mode: "ask" });
    await asked.join("Weekly");
    await asked.addStream("s0");
    asked.relay.recordStart();
    const second = reload(asked);
    await asked.flush();
    expect(second.banners).toHaveLength(1);
    expect(second.runtime.eventTypes).toEqual([]);

    const rig = makeRig();
    await rig.join("Weekly");
    await rig.addStream("s0");
    const excluded = reload(rig, { paired: true, platforms: { meet: { enabled: true, start: "always" } }, exclude: ["weekly"] });
    await rig.flush();
    expect(excluded.runtime.forwarded).toEqual([]);
    expect(rig.recorders.started.every((r) => r.stopped)).toBe(true);
  });

  it("a call the user stopped or declined stays stopped", async () => {
    const rig = makeRig();
    await rig.join("Weekly");
    await rig.addStream("s0");
    rig.relay.recordStop();
    await rig.flush();
    const { runtime } = reload(rig);
    await rig.flush();
    expect(runtime.forwarded).toEqual([]);
    expect(rig.win.fromRelay("restart")).toEqual([]);
  });

  it("the relay that knows the session never restarts it", async () => {
    const rig = makeRig();
    await rig.join("Weekly");
    await rig.addStream("s0");
    rig.win.postMessage(toPage({ cmd: "probe" }));
    await rig.flush();
    expect(rig.win.fromRelay("restart")).toEqual([]);
    expect(rig.recorders.started).toHaveLength(1);
  });
});
