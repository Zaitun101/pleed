import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { BRIDGE_TAG, toRelay } from "../src/shared/bridge";
import type { ConfigReply } from "../src/shared/messages";
import {
  MAX_BUFFER_BYTES,
  MAX_BUFFER_EVENTS,
  Relay,
  CONFIG_RETRY_MAX_MS,
  SEND_QUEUE_MAX_CHARS,
  SEND_RETRY_MAX_MS,
  SEND_RETRY_START_MS,
  NOTICE_TTL_MS,
  STOP_ACK_TIMEOUT_MS,
  TITLE_WAIT_MS,
  isExcluded,
} from "../src/content/relay";
import { STOP_TIMEOUT_MS } from "../src/page/recorder";
import { FakeRuntime, FakeWindow, ME, ORIGIN, makeRig } from "./page-helpers";

/** A relay with nobody on the page side: the test plays the page core. */
function bareRelay(mode = "always", platform = "meet") {
  const win = new FakeWindow();
  const runtime = new FakeRuntime();
  runtime.config = { paired: true, platforms: { [platform]: { enabled: true, start: mode } }, exclude: [] };
  const logs: unknown[][] = [];
  let banners = 0;
  const relay = new Relay({
    win,
    runtime,
    log: (...args) => void logs.push(args),
    showBanner: () => {
      banners++;
      return { host: {} as HTMLElement, root: {} as ShadowRoot, close: () => undefined };
    },
  });
  relay.start();
  const start = async (session: string, title = "Weekly", code = "abc-defg-hij") => {
    win.postMessage(
      toRelay({
        type: "event",
        event: {
          type: "session_start", protocol: 1, session, platform, meeting_code: code, title,
          url: "https://meet.example/x", started_at: Date.now(), ext_version: "", browser: "chrome/120",
        },
      }),
    );
    await vi.advanceTimersByTimeAsync(0);
  };
  return { win, runtime, relay, logs, start, banners: () => banners };
}

beforeEach(() => {
  vi.useFakeTimers({ now: 1_796_292_930_000 });
});
afterEach(() => vi.useRealTimers());

describe("exclude list", () => {
  it("matches any non-empty pattern as a case-insensitive substring", () => {
    expect(isExcluded(["secret"], "My SECRET plan", "abc")).toBe(true);
    expect(isExcluded(["xyz"], "plan", "abc-xyz-q")).toBe(true);
    expect(isExcluded(["", "  "], "plan", "abc")).toBe(false);
    expect(isExcluded([], "plan")).toBe(false);
  });

  it.each(["always", "ask", "manual"])("excluded by code (%s): nothing reaches the background, no banner, no recorder", async (mode) => {
    const rig = makeRig({ mode, exclude: ["ABC-defg"] });
    await rig.join("Weekly sync", "abc-defg-hij");
    await rig.addStream("s0");
    await rig.flush();
    expect(rig.runtime.forwarded).toEqual([]); // not even a badge
    expect(rig.banners).toHaveLength(0);
    expect(rig.recorders.started).toHaveLength(0); // the recorders never started
    expect(rig.relay.status()).toEqual({ platform: "meet", state: "excluded" });
  });

  it("excluded by title, known from the start", async () => {
    const rig = makeRig({ mode: "always", exclude: ["therapy"] });
    await rig.join("Family Therapy Tuesday");
    expect(rig.runtime.forwarded).toEqual([]);
    expect(rig.relay.status()!.state).toBe("excluded");
  });

  it("excluded by title that arrives after the start, before anything is forwarded", async () => {
    const rig = makeRig({ mode: "always", exclude: ["therapy"] });
    await rig.join(""); // the title is not known yet
    await rig.addStream("s0");
    rig.recorders.chunk(0);
    await rig.flush();
    expect(rig.runtime.forwarded).toEqual([]); // held back until the title is known
    rig.page.ctx().emit({ type: "title", t: Date.now(), title: "Therapy" });
    await rig.flush();
    expect(rig.runtime.forwarded).toEqual([]);
    expect(rig.recorders.started[0]!.stopped).toBe(true);
    expect(rig.relay.status()!.state).toBe("excluded");
  });

  it("excluded by a meeting code that arrives after the start (a call begun on the new-meeting page)", async () => {
    const t = bareRelay();
    (t.runtime.config as ConfigReply).exclude = ["abc-defg"];
    const send = (event: Record<string, unknown>) => t.win.postMessage(toRelay({ type: "event", event: event as never }));
    send({
      type: "session_start", protocol: 1, session: "meet-20261203T101530-aaaa", platform: "meet", meeting_code: "", title: "Weekly",
      url: "https://meet.example/new", started_at: Date.now(), ext_version: "", browser: "chrome/120",
    });
    await vi.advanceTimersByTimeAsync(0);
    expect(t.runtime.eventTypes).toEqual(["session_start"]);
    send({ type: "title", t: Date.now(), title: "Weekly", meeting_code: "abc-defg-hij" });
    await vi.advanceTimersByTimeAsync(0);
    // the call was already live (the title was known): it ends at once and the matching title is not forwarded
    expect(t.runtime.eventTypes).toEqual(["session_start", "session_end"]);
    expect(t.win.fromRelay("stop")).toHaveLength(1);
  });

  it("holds everything back until the title is known, then forwards it all", async () => {
    const rig = makeRig({ mode: "always", exclude: ["therapy"] });
    await rig.join("");
    await rig.addStream("s0");
    await rig.flush();
    expect(rig.runtime.forwarded).toEqual([]);
    rig.page.ctx().emit({ type: "title", t: Date.now(), title: "Weekly sync" });
    await rig.flush();
    expect(rig.runtime.eventTypes).toEqual(["session_start", "stream_added", "title"]);
  });

  it("goes on without a title after 10 s", async () => {
    const rig = makeRig({ mode: "always", exclude: ["therapy"] });
    await rig.join("");
    await rig.addStream("s0");
    await vi.advanceTimersByTimeAsync(TITLE_WAIT_MS - 1);
    expect(rig.runtime.forwarded).toEqual([]);
    await vi.advanceTimersByTimeAsync(1);
    expect(rig.runtime.eventTypes).toEqual(["session_start", "stream_added"]);
    expect(rig.relay.status()!.state).toBe("recording");
  });

  it.each([
    ["telemost", "telemost-20261204T101530-aaaa"],
    ["zoom", "zoom-20261204T101530-aaaa"],
  ])("a platform without titles (%s) does not wait for one: always mode forwards at once", async (platform, session) => {
    const t = bareRelay("always", platform);
    await t.start(session, "", "12345678901");
    expect(t.runtime.eventTypes).toEqual(["session_start"]);
    expect(t.relay.status()!.state).toBe("recording");
  });

  it("a platform without titles (Telemost) shows the consent banner at once in ask mode", async () => {
    const t = bareRelay("ask", "telemost");
    await t.start("telemost-20261204T101530-aaaa", "", "12345678901234");
    expect(t.banners()).toBe(1);
    expect(t.runtime.eventTypes).toEqual([]);
  });

  it("a platform without titles is still excluded by its code", async () => {
    const t = bareRelay("always", "zoom");
    (t.runtime.config as ConfigReply).exclude = ["12345678901"];
    await t.start("zoom-20261204T101530-aaaa", "", "12345678901");
    expect(t.runtime.eventTypes).toEqual([]);
    expect(t.relay.status()!.state).toBe("excluded");
  });

  it("in ask mode the prompt waits for the exclude check", async () => {
    const rig = makeRig({ mode: "ask", exclude: ["therapy"] });
    await rig.join("");
    expect(rig.banners).toHaveLength(0);
    rig.page.ctx().emit({ type: "title", t: Date.now(), title: "Weekly sync" });
    await rig.flush();
    expect(rig.banners).toHaveLength(1);
  });

  it("late title change that matches: recording stops at once, session_end user_stop, no chunk from after the match, the matching title is not sent", async () => {
    const rig = makeRig({ mode: "always", exclude: ["therapy"] });
    const id = await rig.join("Weekly sync");
    await rig.addStream("s0");
    rig.recorders.chunk(0, "BEFORE");
    await rig.flush();
    expect(rig.relay.status()!.state).toBe("recording");

    rig.page.ctx().emit({ type: "title", t: Date.now(), title: "Therapy" });
    rig.recorders.chunk(0, "ACROSS"); // recorded around the title change
    await rig.flush();
    // the page's recorders still emit their last chunk when told to stop
    expect(rig.win.fromRelay("stop")).toMatchObject([{ session: id }]);
    expect(rig.recorders.started[0]!.stopped).toBe(true);

    const sent = rig.runtime.forwarded;
    const datas = sent.flatMap((m) => (m.kind === "chunk" ? [m.data] : []));
    expect(datas).toEqual(["BEFORE"]); // nothing from after the match reaches the background
    expect(sent.at(-2)).toMatchObject({ kind: "events", events: [{ type: "session_end", reason: "user_stop" }] });
    expect(sent.at(-1)).toEqual({ kind: "tab_state", state: null });
    expect(JSON.stringify(sent)).not.toContain("Therapy");
    expect(rig.relay.status()!.state).toBe("idle");
  });

  it("an answer in the config that lists nothing excludes nothing", async () => {
    const rig = makeRig({ mode: "always", exclude: [] });
    await rig.join("Anything");
    expect(rig.relay.status()!.state).toBe("recording");
  });
});

describe("status for the popup", () => {
  it("a recording reports the meeting title and when it started (the popup's timer)", async () => {
    const rig = makeRig({ mode: "always" });
    const startedAt = Date.now();
    const session = await rig.join("Design review");
    await vi.advanceTimersByTimeAsync(5000);
    expect(rig.relay.status()).toEqual({ platform: "meet", state: "recording", session, title: "Design review", startedAt });
  });

  it("an excluded meeting does not report its title", async () => {
    const rig = makeRig({ mode: "always", exclude: ["therapy"] });
    await rig.join("Family Therapy");
    expect(rig.relay.status()).toEqual({ platform: "meet", state: "excluded" });
  });
});

describe("platform settings", () => {
  it.each([
    ["switched off", { enabled: false }, "disabled"],
    ["not paired", { paired: false }, "idle"],
  ])("when the platform is %s nothing is buffered or forwarded and the badge stays idle", async (_n, options, state) => {
    const rig = makeRig(options);
    await rig.join("Weekly");
    await rig.addStream("s0");
    await rig.flush();
    expect(rig.recorders.started).toHaveLength(0);
    expect(rig.runtime.forwarded).toEqual([]);
    expect(rig.relay.status()).toEqual({ platform: "meet", state });
    expect(rig.relay.recordStart()).toBe(false);
  });

  it.each(["fail", "hang"] as const)(
    "a background that does not answer (%s) is not a no: the call is buffered and the config asked again",
    async (config) => {
      const rig = makeRig({ config });
      const id = await rig.join("Weekly");
      await rig.addStream("s0");
      await vi.advanceTimersByTimeAsync(6000);
      expect(rig.win.fromRelay("allow")).toMatchObject([{ session: id, allow: true }]); // recording into the buffer
      rig.recorders.chunk(0);
      await vi.advanceTimersByTimeAsync(30_000);
      expect(rig.runtime.forwarded).toEqual([]); // nothing leaves before the answer
      expect(rig.relay.status()!.state).toBe("buffering");
      const asked = rig.runtime.sent.filter((m) => m.kind === "get_config").length;
      expect(asked).toBeGreaterThan(2); // asked again, with backoff

      rig.runtime.config = { paired: true, platforms: { meet: { enabled: true, start: "always" } }, exclude: [] };
      await vi.advanceTimersByTimeAsync(CONFIG_RETRY_MAX_MS + 6000);
      expect(rig.relay.status()!.state).toBe("recording");
      expect(rig.runtime.eventTypes.slice(0, 2)).toEqual(["session_start", "stream_added"]);
      expect(rig.runtime.forwarded.some((m) => m.kind === "chunk")).toBe(true);
    },
  );

  it("a late answer that says unpaired, disabled or excluded drops the buffer and stops the page", async () => {
    const answers: ConfigReply[] = [
      { paired: false, platforms: { meet: { enabled: true, start: "always" } }, exclude: [] },
      { paired: true, platforms: { meet: { enabled: false, start: "always" } }, exclude: [] },
      { paired: true, platforms: { meet: { enabled: true, start: "always" } }, exclude: ["weekly"] },
    ];
    for (const answer of answers) {
      const rig = makeRig({ config: "hang" });
      const id = await rig.join("Weekly");
      await rig.addStream("s0");
      await vi.advanceTimersByTimeAsync(6000);
      rig.recorders.chunk(0);
      rig.runtime.config = answer;
      await vi.advanceTimersByTimeAsync(CONFIG_RETRY_MAX_MS + 6000);
      expect(rig.runtime.forwarded).toEqual([]);
      expect(rig.win.fromRelay("stop")).toMatchObject([{ session: id }]);
      expect(rig.recorders.started[0]!.stopped).toBe(true);
    }
  });

  it("no answer for 10 minutes: the buffer is dropped like any undecided call", async () => {
    const rig = makeRig({ config: "hang" });
    const id = await rig.join("Weekly");
    await vi.advanceTimersByTimeAsync(10 * 60 * 1000 + 1000);
    expect(rig.runtime.forwarded).toEqual([]);
    expect(rig.win.fromRelay("stop")).toMatchObject([{ session: id }]);
    expect(rig.relay.status()!.state).toBe("idle");
  });
});

describe("commands", () => {
  it("answers page_status for the popup, before any call too", async () => {
    const rig = makeRig({ mode: "ask" });
    await rig.flush();
    expect(rig.runtime.command({ kind: "page_status" })).toEqual({ platform: "meet", state: "idle" });
    await rig.join("Weekly");
    expect(rig.runtime.command({ kind: "page_status" })).toEqual({ platform: "meet", state: "consent" });
  });

  it("answers page_session for the background: the session this document owns and its badge state", async () => {
    const rig = makeRig({ mode: "always" });
    await rig.flush();
    const background = { id: ME, url: `${ORIGIN}background.js` };
    expect(rig.runtime.command({ kind: "page_session" }, background)).toEqual({ session: null, tabState: null });
    const id = await rig.join("Weekly");
    await rig.flush();
    expect(rig.runtime.command({ kind: "page_session" }, background)).toEqual({ session: id, tabState: "recording" });
    const fromTab = { id: ME, tab: { id: 1 }, url: "https://meet.google.com/abc-defg-hij" };
    expect(rig.runtime.command({ kind: "page_session" }, fromTab)).toBeUndefined();
  });

  it("obeys record_start / record_stop / page_status only from the extension itself", async () => {
    const rig = makeRig({ mode: "manual" });
    await rig.join("Weekly");
    const fromTab = { id: ME, tab: { id: 1 }, url: "https://meet.google.com/abc-defg-hij" }; // another content script
    const fromOtherExtension = { id: "someone-else", url: "chrome-extension://someone-else/popup.html" };
    expect(rig.runtime.command({ kind: "record_start" }, fromTab)).toBeUndefined();
    expect(rig.runtime.command({ kind: "record_start" }, fromOtherExtension)).toBeUndefined();
    expect(rig.runtime.command({ kind: "page_status" }, fromTab)).toBeUndefined();
    expect(rig.relay.status()!.state).toBe("buffering");
    expect(rig.runtime.command({ kind: "record_start" }, { id: ME, tab: { id: 2 }, url: `${ORIGIN}onboarding.html` })).toEqual({ ok: true }); // our own page in a tab
    expect(rig.relay.status()!.state).toBe("recording");
  });

  it("ignores unknown commands", async () => {
    const rig = makeRig({ mode: "manual" });
    await rig.join("Weekly");
    expect(rig.runtime.command({ kind: "get_status" })).toBeUndefined();
    expect(rig.runtime.command(null)).toBeUndefined();
    expect(rig.relay.status()!.state).toBe("buffering");
  });

  it("record_stop ends a live recording: last chunks, session_end user_stop, idle badge", async () => {
    const rig = makeRig({ mode: "always" });
    await rig.join("Weekly");
    await rig.addStream("s0");
    await rig.flush();
    expect(rig.runtime.command({ kind: "record_stop" })).toEqual({ ok: true });
    await rig.flush();
    const sent = rig.runtime.forwarded;
    expect(sent.at(-3)).toMatchObject({ kind: "chunk", data: "final" });
    expect(sent.at(-2)).toMatchObject({ events: [{ type: "session_end", reason: "user_stop" }] });
    expect(sent.at(-1)).toEqual({ kind: "tab_state", state: null });
    expect(rig.relay.status()!.state).toBe("idle");
    // the adapter ends the call later: nothing more goes out
    const count = sent.length;
    rig.page.ctx().endSession("left");
    await rig.flush();
    expect(rig.runtime.forwarded).toHaveLength(count);
  });

  it("record_stop while waiting for consent declines it", async () => {
    const rig = makeRig({ mode: "ask" });
    await rig.join("Weekly");
    rig.runtime.command({ kind: "record_stop" });
    expect(rig.banners[0]!.closed).toBe(true);
    expect(rig.runtime.eventTypes).toEqual([]);
  });

  it("a Record pressed before the title is known is honoured once the exclude check passed", async () => {
    const rig = makeRig({ mode: "manual", exclude: ["therapy"] });
    await rig.join("");
    rig.runtime.command({ kind: "record_start" });
    expect(rig.runtime.forwarded).toEqual([]);
    rig.page.ctx().emit({ type: "title", t: Date.now(), title: "Weekly" });
    await rig.flush();
    expect(rig.relay.status()!.state).toBe("recording");
    expect(rig.runtime.eventTypes).toContain("consent");
  });
});

describe("what a page script can do", () => {
  const post = (rig: ReturnType<typeof makeRig>, body: Record<string, unknown>) => rig.win.postMessage({ __ct: BRIDGE_TAG, from: "page", ...body });

  it("cannot make the relay send anything but events, chunks and tab_state / get_config", async () => {
    const rig = makeRig({ mode: "always" });
    await rig.join("Weekly");
    const baseline = rig.runtime.sent.length;
    for (const kind of ["auth_changed", "get_status", "get_config", "tab_state", "events", "chunk"]) post(rig, { type: kind, kind, state: "recording" });
    post(rig, { type: "message", message: { kind: "auth_changed" } });
    rig.win.postMessage({ __ct: BRIDGE_TAG, from: "page", kind: "auth_changed" });
    rig.win.postMessage({ kind: "auth_changed" });
    rig.win.postMessage("auth_changed");
    await rig.flush();
    expect(rig.runtime.sent).toHaveLength(baseline);
  });

  it("cannot forge the user's consent, a session end of another session, or malformed events", async () => {
    const rig = makeRig({ mode: "ask" });
    await rig.join("Weekly");
    rig.win.postMessage(toRelay({ type: "event", event: { type: "consent", t: 1, mode: "ask", decision: "yes", buffered_from: 1 } }));
    rig.win.postMessage(toRelay({ type: "event", event: { type: "stream_added", stream: "../x" } as never }));
    await rig.flush();
    expect(rig.relay.status()!.state).toBe("consent");
    expect(rig.runtime.forwarded).toEqual([{ kind: "tab_state", state: "consent" }]);
  });

  it("drops chunks of another session id", async () => {
    const rig = makeRig({ mode: "always" });
    await rig.join("Weekly");
    const before = rig.runtime.forwarded.length;
    rig.win.postMessage(toRelay({ type: "chunk", session: "meet-20200101T000000-aaaa", stream: "s0", seq: 0, t: 1, data: "AA" }));
    await rig.flush();
    expect(rig.runtime.forwarded).toHaveLength(before);
  });

  it("ignores page messages from another window (an iframe)", async () => {
    const rig = makeRig({ mode: "always" });
    rig.page.ctx().startSession({ meeting_code: "a", title: "x" });
    await rig.flush();
    const before = rig.runtime.forwarded.length;
    rig.win.deliver(toRelay({ type: "event", event: { type: "title", t: 1, title: "from an iframe" } }), { frame: true });
    await rig.flush();
    expect(rig.runtime.forwarded).toHaveLength(before);
  });

  it("a second session_start while one is live is ignored", async () => {
    const rig = makeRig({ mode: "always" });
    await rig.join("Weekly");
    rig.win.postMessage(
      toRelay({
        type: "event",
        event: {
          type: "session_start", protocol: 1, session: "meet-20261203T101530-zzzz", platform: "meet", meeting_code: "x",
          title: "evil", url: "https://x", started_at: 1, ext_version: "9", browser: "chrome/1",
        },
      }),
    );
    await rig.flush();
    expect(JSON.stringify(rig.runtime.forwarded)).not.toContain("zzzz");
  });
});

describe("page lifecycle and tabs", () => {
  it("closing the page ends a live session as page_closed", async () => {
    const rig = makeRig({ mode: "always" });
    await rig.join("Weekly");
    rig.win.fire("pagehide");
    expect(rig.runtime.forwarded.at(-2)).toMatchObject({ events: [{ type: "session_end", reason: "page_closed" }] });
    expect(rig.runtime.forwarded.at(-1)).toEqual({ kind: "tab_state", state: null });
  });

  it("closing the page while waiting for consent sends nothing", async () => {
    const rig = makeRig({ mode: "ask" });
    await rig.join("Weekly");
    rig.win.fire("pagehide");
    expect(rig.banners[0]!.closed).toBe(true);
    expect(rig.runtime.eventTypes).toEqual([]);
  });

  it("two tabs: each relay speaks for its own page, with its own session", async () => {
    const a = makeRig({ mode: "always" });
    const b = makeRig({ mode: "always" });
    const idA = await a.join("Tab A");
    const idB = await b.join("Tab B");
    expect(idA).not.toBe(idB);
    expect(a.runtime.forwarded.every((m) => m.kind === "tab_state" || ("session" in m && m.session === idA))).toBe(true);
    expect(b.runtime.forwarded.every((m) => m.kind === "tab_state" || ("session" in m && m.session === idB))).toBe(true);
    // The background tells tabs apart by `sender.tab` of each runtime message; a relay never
    // names a tab itself.
    expect(JSON.stringify(a.runtime.forwarded)).not.toMatch(/tab":|tabId/);
  });

  it("a new call in the same tab after the first ended starts a fresh session", async () => {
    const rig = makeRig({ mode: "always" });
    const first = await rig.join("One");
    rig.page.ctx().endSession("left");
    await rig.flush();
    const second = await rig.join("Two", "xyz-abcd-efg");
    expect(second).not.toBe(first);
    expect(rig.runtime.forwarded.filter((m) => "session" in m && m.session === second)).not.toHaveLength(0);
  });
});

describe("stopping and sessions", () => {
  it("a new session_start while the previous one is still stopping ends the old one and starts the new", async () => {
    const t = bareRelay();
    await t.start("meet-20261203T101530-aaaa");
    expect(t.relay.recordStop()).toBe(true); // the page core has not answered `stopped`
    expect(t.relay.status()!.state).toBe("recording");
    await t.start("meet-20261203T101600-bbbb", "Next");
    expect(t.runtime.forwarded.some((m) => m.kind === "events" && m.session.endsWith("aaaa") && m.events.some((e) => e.type === "session_end"))).toBe(true);
    expect(t.win.fromRelay("allow").map((m) => [m.session, m.allow])).toEqual([
      ["meet-20261203T101530-aaaa", true],
      ["meet-20261203T101600-bbbb", true],
    ]);
    expect(t.runtime.forwarded.some((m) => m.kind === "events" && m.session.endsWith("bbbb"))).toBe(true);
  });

  it("a session_start of the same session while it is live is still ignored", async () => {
    const t = bareRelay();
    await t.start("meet-20261203T101530-aaaa");
    await t.start("meet-20261203T101530-aaaa");
    expect(t.win.fromRelay("allow")).toHaveLength(1);
  });

  it("waits for the recorders longer than they wait for the browser", async () => {
    expect(STOP_ACK_TIMEOUT_MS).toBeGreaterThanOrEqual(STOP_TIMEOUT_MS + 2000);
    const t = bareRelay();
    await t.start("meet-20261203T101530-aaaa");
    t.relay.recordStop();
    await vi.advanceTimersByTimeAsync(STOP_TIMEOUT_MS + 1000);
    expect(t.runtime.eventTypes).not.toContain("session_end"); // the recorder may still be encoding
    await vi.advanceTimersByTimeAsync(STOP_ACK_TIMEOUT_MS);
    expect(t.runtime.eventTypes).toContain("session_end");
  });
});

describe("buffer caps", () => {
  const chunk = (rig: ReturnType<typeof makeRig>, id: string, seq: number, size: number) =>
    rig.win.postMessage(toRelay({ type: "chunk", session: id, stream: "s0", seq, t: Date.now(), data: "A".repeat(size) }));

  it("stops and drops the buffer past 64 MB of chunk data", async () => {
    expect(MAX_BUFFER_BYTES).toBe(64 * 1024 * 1024);
    const rig = makeRig({ mode: "manual" });
    const id = await rig.join("Weekly");
    const size = 1024 * 1024;
    for (let i = 0; i < 63; i++) chunk(rig, id, i, size);
    await rig.flush();
    expect(rig.relay.status()!.state).toBe("buffering"); // under the cap (the buffered events count too)
    chunk(rig, id, 63, size);
    await rig.flush();
    expect(rig.relay.status()!.state).toBe("idle");
    expect(rig.win.fromRelay("stop")).toMatchObject([{ session: id }]);
    expect(rig.relay.recordStart()).toBe(false);
    expect(rig.runtime.forwarded).toEqual([]);
  });

  it("event bytes count toward the buffer cap too (large raw payloads before consent)", async () => {
    const rig = makeRig({ mode: "manual" });
    await rig.join("Weekly");
    const big = "x".repeat(1024 * 1024);
    for (let i = 0; i < 63; i++) rig.page.ctx().emit({ type: "raw", t: Date.now(), kind: "meet.sync", data: { text: big } });
    await rig.flush();
    expect(rig.relay.status()!.state).toBe("buffering");
    for (let i = 0; i < 2; i++) rig.page.ctx().emit({ type: "raw", t: Date.now(), kind: "meet.sync", data: { text: big } });
    await rig.flush();
    expect(rig.relay.status()!.state).toBe("idle"); // past 64 MiB: stopped, buffer dropped
    expect(rig.runtime.forwarded).toEqual([]);
  });

  it("the flush on consent goes out in messages of bounded size", async () => {
    const rig = makeRig({ mode: "manual" });
    await rig.join("Weekly");
    const big = "x".repeat(400_000);
    for (let i = 0; i < 10; i++) rig.page.ctx().emit({ type: "raw", t: Date.now(), kind: "meet.sync", data: { text: big } });
    await rig.flush();
    expect(rig.relay.recordStart()).toBe(true);
    await rig.flush();
    const batches = rig.runtime.forwarded.filter((m) => m.kind === "events");
    expect(batches.length).toBeGreaterThan(3);
    for (const b of batches) expect(JSON.stringify(b).length).toBeLessThan(1.1 * 1024 * 1024);
    expect(rig.runtime.eventTypes.filter((t) => t === "raw")).toHaveLength(10);
    expect(rig.runtime.eventTypes[0]).toBe("session_start");
  });

  it("stops and drops the buffer past the event-count cap", async () => {
    const rig = makeRig({ mode: "ask" });
    await rig.join("Weekly");
    for (let i = 0; i < MAX_BUFFER_EVENTS; i++) rig.page.ctx().emit({ type: "activity", t: Date.now(), changes: [] });
    await rig.flush();
    expect(rig.relay.status()!.state).toBe("idle");
    expect(rig.banners[0]!.closed).toBe(true);
    expect(rig.win.fromRelay("stop")).toHaveLength(1);
    expect(rig.runtime.eventTypes).toEqual([]);
  });
});

describe("extension reloaded mid-call", () => {
  const orphan = () => new Error("Extension context invalidated.");

  it("a sendMessage that throws at once kills the relay quietly: page told to stop, nothing more sent or logged", async () => {
    const rig = makeRig({ mode: "always" });
    const id = await rig.join("Weekly");
    await rig.addStream("s0");
    rig.runtime.throwSync = orphan();
    expect(() => rig.recorders.chunk(0, "ONE")).not.toThrow();
    await rig.flush();

    expect(rig.win.fromRelay("stop")).toMatchObject([{ session: id }]);
    expect(rig.recorders.started[0]!.stopped).toBe(true);
    expect(rig.relay.status()!.state).toBe("idle");
    const sentBefore = rig.runtime.sent.length;
    const logsBefore = rig.logs.length;
    expect(logsBefore).toBeGreaterThan(0);
    for (let i = 0; i < 5; i++) rig.recorders.chunk(0, `MORE${i}`);
    rig.page.ctx().emit({ type: "title", t: 1, title: "later" });
    rig.runtime.throwSync = null; // even if it worked again: the relay is dead for this page
    rig.page.ctx().emit({ type: "title", t: 2, title: "later still" });
    await rig.flush();
    expect(rig.runtime.sent).toHaveLength(sentBefore);
    expect(rig.logs).toHaveLength(logsBefore);
  });

  it("a timer or banner callback on an orphaned relay does not throw", async () => {
    const rig = makeRig({ mode: "ask" });
    const id = await rig.join("Weekly");
    rig.runtime.throwSync = orphan();
    expect(() => rig.banners[0]!.options.onDecision({ decision: "yes", always: false })).not.toThrow();
    expect(rig.win.fromRelay("stop")).toMatchObject([{ session: id }]);
    await expect(vi.advanceTimersByTimeAsync(11 * 60 * 1000)).resolves.not.toThrow();
  });

  it("an orphaned runtime (chrome.runtime.id is gone) is detected without waiting for an error", async () => {
    const rig = makeRig({ mode: "always" });
    const id = await rig.join("Weekly");
    rig.runtime.alive = false;
    const sentBefore = rig.runtime.sent.length;
    rig.page.ctx().emit({ type: "title", t: 1, title: "x" });
    await rig.flush();
    expect(rig.runtime.sent).toHaveLength(sentBefore);
    expect(rig.win.fromRelay("stop")).toMatchObject([{ session: id }]);
  });

  it("a rejected sendMessage saying the context is invalidated also kills it; other rejections do not", async () => {
    const rig = makeRig({ mode: "always" });
    await rig.join("Weekly");
    const real = rig.runtime.sendMessage.bind(rig.runtime);
    rig.runtime.sendMessage = (m) => (m.kind === "events" ? Promise.reject(new Error("Could not establish connection")) : real(m));
    rig.page.ctx().emit({ type: "title", t: 1, title: "x" });
    await rig.flush();
    expect(rig.win.fromRelay("stop")).toEqual([]); // the background is just busy: keep going
    rig.runtime.sendMessage = (m) => (m.kind === "events" ? Promise.reject(orphan()) : real(m));
    rig.page.ctx().emit({ type: "title", t: 2, title: "y" });
    await vi.advanceTimersByTimeAsync(SEND_RETRY_START_MS); // the retry of "x" learns the truth
    expect(rig.win.fromRelay("stop")).toHaveLength(1);
  });

  it("a config request that throws at once does not start a recording", async () => {
    const rig = makeRig({ mode: "always" });
    rig.runtime.throwSync = orphan();
    const id = await rig.join("Weekly");
    expect(rig.win.fromRelay("allow").map((m) => [m.session, m.allow])).toEqual([[id, false]]);
  });
});

describe("the background restarts mid-call", () => {
  const restarting = () => new Error("Could not establish connection. Receiving end does not exist.");
  const chunkSeqs = (rig: ReturnType<typeof makeRig>) =>
    rig.runtime.forwarded.flatMap((m) => (m.kind === "chunk" ? [`${m.stream}#${m.seq}`] : []));

  it("a message the background did not take is retried, in order, and recording goes on", async () => {
    const rig = makeRig({ mode: "always" });
    await rig.join("Weekly");
    await rig.addStream("s0");
    const real = rig.runtime.sendMessage.bind(rig.runtime);
    let down = true;
    rig.runtime.sendMessage = (m) => (down && m.kind !== "get_config" ? Promise.reject(restarting()) : real(m));
    rig.recorders.chunk(0, "ONE");
    rig.recorders.chunk(0, "TWO");
    await rig.flush();
    rig.recorders.chunk(0, "THREE"); // waits behind the retry
    await rig.flush();
    expect(chunkSeqs(rig)).toEqual([]);
    expect(rig.win.fromRelay("stop")).toEqual([]); // not mistaken for an extension reload
    down = false;
    await vi.advanceTimersByTimeAsync(SEND_RETRY_START_MS);
    expect(chunkSeqs(rig)).toEqual(["s0#0", "s0#1", "s0#2"]);
    rig.recorders.chunk(0, "FOUR");
    await rig.flush();
    expect(chunkSeqs(rig)).toEqual(["s0#0", "s0#1", "s0#2", "s0#3"]);
    expect(rig.relay.status()!.state).toBe("recording");
  });

  it("backs off 250 ms, doubling, up to 5 s, and logs the outage once", async () => {
    const rig = makeRig({ mode: "always" });
    await rig.join("Weekly");
    const real = rig.runtime.sendMessage.bind(rig.runtime);
    const attempts: number[] = [];
    rig.runtime.sendMessage = (m) => {
      if (m.kind === "get_config") return real(m);
      attempts.push(Date.now());
      return Promise.reject(restarting());
    };
    const logsBefore = rig.logs.length;
    rig.page.ctx().emit({ type: "title", t: 1, title: "x" });
    await vi.advanceTimersByTimeAsync(60_000);
    const gaps = attempts.slice(1).map((t, i) => t - attempts[i]!);
    expect(gaps.slice(0, 6)).toEqual([250, 500, 1000, 2000, 4000, SEND_RETRY_MAX_MS]);
    expect(Math.max(...gaps)).toBe(SEND_RETRY_MAX_MS);
    expect(rig.logs.length - logsBefore).toBe(1);
  });

  it("past the send-queue cap a stream is refused for good and the daemon is told (lost_audio)", async () => {
    const rig = makeRig({ mode: "always" });
    const id = await rig.join("Weekly");
    await rig.addStream("s0");
    await rig.addStream("s1");
    const real = rig.runtime.sendMessage.bind(rig.runtime);
    let down = true;
    rig.runtime.sendMessage = (m) => (down && m.kind !== "get_config" ? Promise.reject(restarting()) : real(m));
    const size = 2 * 1024 * 1024; // the largest chunk the page bridge lets through
    const n = Math.floor(SEND_QUEUE_MAX_CHARS / size);
    for (let i = 0; i < n - 1; i++) rig.recorders.chunk(0, "A".repeat(size));
    rig.recorders.chunk(0, "A".repeat(size - 512 * 1024)); // half a megabyte below the cap
    await rig.flush();
    rig.recorders.chunk(0, "B".repeat(size)); // over the cap
    rig.recorders.chunk(0, "C"); // small, but the stream already has a gap
    rig.recorders.chunk(1, "D"); // another stream still fits
    await rig.flush();
    down = false;
    await vi.advanceTimersByTimeAsync(SEND_RETRY_MAX_MS * 4);
    const seqs = chunkSeqs(rig);
    expect(seqs.filter((x) => x.startsWith("s0#"))).toHaveLength(n);
    expect(seqs).toContain("s1#0");
    const markers = rig.runtime.forwarded.flatMap((m) => (m.kind === "events" ? m.events : [])).filter((e) => e.type === "raw");
    expect(markers).toEqual([
      { type: "raw", t: expect.any(Number), kind: "lost_audio", data: { reason: "relay_queue_full", stream: "s0", first_seq: n } },
    ]);
    expect(rig.runtime.forwarded.some((m) => m.kind === "events" && m.session === id)).toBe(true);
  });
});

describe("page notices", () => {
  const post = async (t: ReturnType<typeof bareRelay>, fields: Record<string, unknown>) => {
    t.win.postMessage(toRelay({ type: "notice", ...fields } as never));
    await vi.advanceTimersByTimeAsync(0);
  };

  it("status carries the last notice", async () => {
    const t = bareRelay();
    t.win.postMessage(toRelay({ type: "hello", platform: "meet" }));
    await vi.advanceTimersByTimeAsync(0);
    await post(t, { kind: "discord_dropped", code: 4006 });
    expect(t.relay.status()).toEqual({ platform: "meet", state: "idle", notice: { kind: "discord_dropped", code: 4006, at: Date.now() } });
    await post(t, { kind: "zoom_blocked" });
    expect(t.relay.status()!.notice).toEqual({ kind: "zoom_blocked", at: Date.now() });
    expect(t.runtime.forwarded).toEqual([]); // for the popup only, nothing goes to the background
  });

  it("a new session_start clears the notice", async () => {
    const t = bareRelay();
    t.win.postMessage(toRelay({ type: "hello", platform: "meet" }));
    await post(t, { kind: "discord_dropped", code: 4006 });
    await t.start("meet-20261203T101530-aaaa");
    expect(t.relay.status()!.notice).toBeUndefined();
    await post(t, { kind: "zoom_blocked" }); // a notice during a session stays until the next start
    expect(t.relay.status()!.notice).toMatchObject({ kind: "zoom_blocked" });
    await t.start("meet-20261203T101530-aaaa"); // the same session again is ignored, so is its clearing
    expect(t.relay.status()!.notice).toMatchObject({ kind: "zoom_blocked" });
  });

  it("a notice older than 30 minutes is not shown", async () => {
    const t = bareRelay();
    t.win.postMessage(toRelay({ type: "hello", platform: "meet" }));
    await post(t, { kind: "zoom_blocked" });
    await vi.advanceTimersByTimeAsync(NOTICE_TTL_MS - 1);
    expect(t.relay.status()!.notice).toBeDefined();
    await vi.advanceTimersByTimeAsync(1);
    expect(t.relay.status()!.notice).toBeUndefined();
    expect(NOTICE_TTL_MS).toBe(30 * 60_000);
  });
});

describe("popup commands in a frame with nothing to say", () => {
  it("a relay with no platform stays silent for page_status, record_start and record_stop", () => {
    const t = bareRelay();
    expect(t.runtime.command({ kind: "page_status" })).toBeUndefined();
    expect(t.runtime.command({ kind: "record_start" })).toBeUndefined();
    expect(t.runtime.command({ kind: "record_stop" })).toBeUndefined();
  });

  it("a frame with a platform but no session answers page_status only; a frame with a session answers the commands", async () => {
    const t = bareRelay("ask");
    t.win.postMessage(toRelay({ type: "hello", platform: "meet" }));
    await vi.advanceTimersByTimeAsync(0);
    expect(t.runtime.command({ kind: "page_status" })).toEqual({ platform: "meet", state: "idle" });
    expect(t.runtime.command({ kind: "record_start" })).toBeUndefined();
    expect(t.runtime.command({ kind: "record_stop" })).toBeUndefined();
    await t.start("meet-20261203T101530-aaaa");
    expect(t.runtime.command({ kind: "record_start" })).toEqual({ ok: true });
    expect(t.runtime.command({ kind: "record_stop" })).toEqual({ ok: true });
  });

  it("status() while recording carries the notice too", async () => {
    const t = bareRelay("always");
    await t.start("meet-20261203T101530-aaaa");
    t.win.postMessage(toRelay({ type: "notice", kind: "discord_dropped", code: 4006 }));
    await vi.advanceTimersByTimeAsync(0);
    const status = t.relay.status()!;
    expect(status).toMatchObject({ platform: "meet", state: "recording", title: "Weekly", notice: { kind: "discord_dropped", code: 4006 } });
  });
});

describe("a call whose sound cannot be reached", () => {
  const states = (rig: ReturnType<typeof makeRig>) => rig.runtime.forwarded.flatMap((m) => (m.kind === "tab_state" ? [m.state] : []));
  const missing = async (rig: ReturnType<typeof makeRig>, value = true, code = "abc-defg-hij") => {
    rig.page.ctx().soundMissing(value, code);
    await rig.flush();
  };
  const open = (rig: ReturnType<typeof makeRig>) => rig.alerts.filter((a) => !a.closed).length;

  it.each(["always", "ask"])("%s: said on the page, in the badge and in the popup, with no session at all", async (mode) => {
    const rig = makeRig({ mode });
    await missing(rig);
    expect(rig.alerts).toMatchObject([{ options: { platform: "meet" }, closed: false }]);
    expect(states(rig)).toEqual(["blocked"]);
    expect(rig.relay.status()).toEqual({ platform: "meet", state: "idle", noSound: true });
    expect(rig.runtime.command({ kind: "record_start" })).toEqual({ ok: false, reason: "no_sound" });
  });

  it("goes away when the sound is found; the recording's own state comes back", async () => {
    const rig = makeRig();
    await rig.join("Weekly");
    await missing(rig);
    expect(states(rig)).toEqual(["recording", "blocked"]);
    await missing(rig, false);
    expect(open(rig)).toBe(0);
    expect(states(rig)).toEqual(["recording", "blocked", "recording"]);
    expect(rig.relay.status()).not.toHaveProperty("noSound");
  });

  it("the consent prompt that appears meanwhile stays under blocked, and is there when the sound is back", async () => {
    const rig = makeRig({ mode: "ask" });
    await missing(rig);
    await rig.join("Weekly");
    expect(rig.banners).toHaveLength(1);
    expect(states(rig)).toEqual(["blocked"]);
    await missing(rig, false);
    expect(states(rig)).toEqual(["blocked", "consent"]);
  });

  it("found again while the background was being asked: no warning stays", async () => {
    const rig = makeRig();
    const config = rig.runtime.config;
    let answer: (value: unknown) => void = () => undefined;
    rig.runtime.sendMessage = () => new Promise((resolve) => (answer = resolve));
    await missing(rig);
    await missing(rig, false);
    answer(config);
    await rig.flush();
    expect(open(rig)).toBe(0);
    expect(rig.relay.status()).not.toHaveProperty("noSound");
  });

  it("manual: nobody expects a recording, so only the popup knows; recording by hand shows it", async () => {
    const rig = makeRig({ mode: "manual" });
    await missing(rig);
    expect(rig.alerts).toHaveLength(0);
    expect(states(rig)).toEqual([]);
    expect(rig.relay.status()).toMatchObject({ noSound: true });
    await rig.join("Weekly");
    expect(rig.runtime.command({ kind: "record_start" })).toEqual({ ok: true });
    expect(states(rig)).toEqual(["blocked"]);
  });

  it.each([
    ["not paired", { paired: false }],
    ["the platform is off", { enabled: false }],
    ["excluded by its code", { exclude: ["abc-defg"] }],
  ])("quiet when the call would not be recorded anyway: %s", async (_name, options) => {
    const rig = makeRig(options);
    await missing(rig);
    expect(rig.alerts).toHaveLength(0);
    expect(states(rig)).toEqual([]);
    expect(rig.relay.status()).not.toHaveProperty("noSound");
  });

  it("quiet after the user said no or stopped it, and it takes a shown warning away", async () => {
    const declined = makeRig({ mode: "ask" });
    await declined.join("Weekly");
    declined.banners[0]!.options.onDecision({ decision: "no", always: false });
    await declined.flush();
    await missing(declined);
    expect(declined.alerts).toHaveLength(0);
    expect(declined.runtime.command({ kind: "record_start" })).toEqual({ ok: false, reason: "closed" });

    const stopped = makeRig();
    await stopped.join("Weekly");
    await missing(stopped);
    expect(open(stopped)).toBe(1);
    stopped.runtime.command({ kind: "record_stop" });
    await vi.advanceTimersByTimeAsync(STOP_ACK_TIMEOUT_MS);
    expect(open(stopped)).toBe(0);
    expect(states(stopped).at(-1)).toBeNull();
  });

  it("no answer from the background is not a no: the warning is shown", async () => {
    const rig = makeRig({ config: "fail" });
    await missing(rig);
    await vi.advanceTimersByTimeAsync(60_000);
    expect(open(rig)).toBe(1);
  });

  it("the page going away takes it with it", async () => {
    const rig = makeRig();
    await missing(rig);
    rig.win.fire("pagehide");
    expect(open(rig)).toBe(0);
    expect(states(rig).at(-1)).toBeNull();
  });

  it("a page that cannot build the banner still tells the badge and the popup", async () => {
    const t = bareRelay("always", "meet");
    const relay = new Relay({ win: t.win, runtime: t.runtime, log: () => undefined, showAlert: () => { throw new Error("no body"); } });
    relay.start();
    t.win.postMessage(toRelay({ type: "hello", platform: "meet" } as never));
    t.win.postMessage(toRelay({ type: "sound", missing: true, meeting_code: "" }));
    await vi.advanceTimersByTimeAsync(0);
    expect(t.runtime.forwarded).toContainEqual({ kind: "tab_state", state: "blocked" });
  });
});
