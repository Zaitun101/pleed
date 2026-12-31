import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DaemonError, type DaemonClient } from "../src/background/api";
import type { Badge } from "../src/background/badge";
import { Controller, TAB_SETTLE_MS } from "../src/background/controller";
import { Outbox } from "../src/background/outbox";
import { saveToken } from "../src/background/settings";
import { bytesToBase64 } from "../src/shared/messages";
import { watchPermissions } from "../src/shared/permissions";
import { fakePermissions, memoryStore } from "./helpers";

const SID = "meet-20261203T101530-k3x7";
const start = {
  type: "session_start",
  protocol: 1,
  session: SID,
  platform: "meet",
  meeting_code: "abc-defg-hij",
  title: "x",
  url: "https://meet.google.com/abc-defg-hij",
  started_at: 1000,
  ext_version: "0.1.0",
  browser: "chrome/120",
};

let dbCounter = 0;

/** A daemon that can be told how to behave. */
class FakeDaemon {
  postFailure: DaemonError | null = null;
  healthFailure: DaemonError | null = null;
  health = { ok: true, version: "0.1.0", protocol: 1 };
  config = { protocol: 1, platforms: { meet: { enabled: true, start: "ask" } }, exclude: ["secret"] };
  received: string[] = [];
  /** Every event posted, whole. */
  events: unknown[] = [];
  configCalls = 0;
  /** The daemon's settings file as `GET /v1/settings` shows it. */
  settingsFile: Record<string, unknown> = {
    platforms: { meet: { enabled: true, start: "ask" } },
    recording: { exclude: ["secret"] },
    hooks: { run: "echo hi" },
  };
  puts: Record<string, unknown>[] = [];
  putFailure: DaemonError | null = null;
  settingsFailure: DaemonError | null = null;

  client(): DaemonClient {
    return {
      health: async () => {
        if (this.healthFailure) throw this.healthFailure;
        return this.health;
      },
      extensionConfig: async () => {
        this.configCalls++;
        if (this.postFailure?.kind === "unauthorized") throw this.postFailure;
        return this.config;
      },
      settings: async () => {
        if (this.settingsFailure) throw this.settingsFailure;
        return { settings: structuredClone(this.settingsFile), readonly: ["hooks"] };
      },
      putSettings: async (body: Record<string, unknown>) => {
        if (this.putFailure) throw this.putFailure;
        this.puts.push(body);
        // the daemon applies it: the extension config follows the platforms table
        this.config = { ...this.config, platforms: body.platforms as typeof this.config.platforms };
        return body;
      },
      postEvents: async (_sid: string, events: { type: string }[]) => {
        if (this.postFailure) throw this.postFailure;
        this.received.push(...events.map((e) => e.type));
        this.events.push(...events);
        return "stored";
      },
      putChunk: async (_sid: string, stream: string, seq: number) => {
        if (this.postFailure) throw this.postFailure;
        this.received.push(`chunk ${stream}#${seq}`);
        return "stored";
      },
    } as unknown as DaemonClient;
  }
}

interface Rig {
  controller: Controller;
  daemon: FakeDaemon;
  badges: Badge[];
  local: ReturnType<typeof memoryStore>;
  session: ReturnType<typeof memoryStore>;
  clock: { now: number };
  timers: { ms: number; run: () => void }[];
  outbox: Outbox;
  dbName: string;
}

async function rig(
  options: { paired?: boolean; capBytes?: number; askTab?: (tabId: number, frameId: number) => Promise<unknown>; missingOrigins?: () => Promise<string[]>; applyUpdate?: () => void } = {},
  shared?: Partial<Rig>,
): Promise<Rig> {
  const daemon = shared?.daemon ?? new FakeDaemon();
  const local = shared?.local ?? memoryStore();
  const session = shared?.session ?? memoryStore();
  if (options.paired !== false && !shared) await saveToken(local, "tok");
  const badges: Badge[] = [];
  const clock = { now: 1_000_000 };
  const timers: Rig["timers"] = [];
  const dbName = shared?.dbName ?? `pleed-ctl-${++dbCounter}`;
  const outbox = await Outbox.open({ name: dbName, capBytes: options.capBytes });
  const controller = await Controller.create({
    local,
    session,
    outbox,
    makeClient: () => daemon.client(),
    render: (badge) => void badges.push(badge),
    lang: "en",
    now: () => clock.now,
    schedule: (run, ms) => void timers.push({ ms, run }),
    askTab: options.askTab,
    missingOrigins: options.missingOrigins,
    applyUpdate: options.applyUpdate,
  });
  return { controller, daemon, badges, local, session, clock, timers, outbox, dbName };
}

const lastBadge = (r: Rig) => r.badges.at(-1)!;
/** A recording whose audio the daemon has: the session's start, a chunk, the relay's `recording`. */
async function recordingWithAudio(r: Rig, tab = 7): Promise<void> {
  await r.controller.handle({ kind: "events", session: SID, events: [start] as never }, tab);
  await r.controller.handle({ kind: "chunk", session: SID, stream: "s0", seq: 0, t: 2000, data: bytesToBase64(new Uint8Array([1])) }, tab);
  await r.controller.kick();
  await r.controller.handle({ kind: "tab_state", state: "recording" }, tab);
}

describe("pairing state", () => {
  it("starts unpaired without a token: badge ! with a pairing hint", async () => {
    const r = await rig({ paired: false });
    expect(r.controller.daemon).toEqual({ kind: "unpaired" });
    expect(lastBadge(r).text).toBe("!");
    expect(lastBadge(r).title).toMatch(/pair/i);
  });

  it("after pairing (auth_changed) it checks the daemon and goes idle", async () => {
    const r = await rig({ paired: false });
    await saveToken(r.local, "fresh");
    await r.controller.handle({ kind: "auth_changed" });
    expect(r.controller.daemon).toEqual({ kind: "ok", version: "0.1.0" });
    expect(lastBadge(r).text).toBe("");
  });

  it("a 401 while uploading sets unpaired and keeps the data", async () => {
    const r = await rig();
    r.daemon.postFailure = new DaemonError("unauthorized", "no", 401);
    await r.controller.handle({ kind: "events", session: SID, events: [start] });
    await r.controller.kick();
    expect(r.controller.daemon).toEqual({ kind: "unpaired" });
    expect(lastBadge(r).text).toBe("!");
    expect(r.outbox.pendingCount()).toBe(1);
  });
});

describe("protocol mismatch shows update hint", () => {
  it("a 426 while uploading: badge ! and the title names the side to update", async () => {
    const r = await rig();
    r.daemon.postFailure = new DaemonError("protocol", "protocol", 426, { update: "extension", daemonProtocol: 2 });
    await r.controller.handle({ kind: "events", session: SID, events: [start] });
    await r.controller.kick();
    expect(r.controller.daemon).toEqual({ kind: "protocol", update: "extension", daemon: 2 });
    expect(lastBadge(r).text).toBe("!");
    expect(lastBadge(r).title).toMatch(/update the extension/i);
  });

  it("a daemon whose health reports another protocol is caught before any upload", async () => {
    const r = await rig();
    r.daemon.health = { ok: true, version: "0.0.1", protocol: 0 };
    await r.controller.checkDaemon();
    expect(r.controller.daemon).toMatchObject({ kind: "protocol", update: "daemon" });
    expect(lastBadge(r).title).toMatch(/update the daemon/i);
  });
});

describe("daemon down, then back", () => {
  it("backs off between attempts and delivers everything once it is back", async () => {
    const r = await rig();
    r.daemon.postFailure = new DaemonError("unreachable", "down");
    r.daemon.healthFailure = new DaemonError("unreachable", "down");
    await r.controller.handle({ kind: "events", session: SID, events: [start] });
    await r.controller.handle({ kind: "chunk", session: SID, stream: "s0", seq: 0, t: 2000, data: bytesToBase64(new Uint8Array([1, 2, 3])) });
    await r.controller.kick();
    expect(r.controller.daemon).toEqual({ kind: "unreachable" });
    expect(lastBadge(r).text).toBe("!");
    expect(r.timers.map((t) => t.ms)).toEqual([1000]);

    // More data arrives during the backoff: no new attempt, no second timer.
    r.daemon.received.length = 0;
    await r.controller.handle({ kind: "chunk", session: SID, stream: "s0", seq: 1, t: 4000, data: bytesToBase64(new Uint8Array([4])) });
    await r.controller.kick();
    expect(r.timers).toHaveLength(1);

    // The daemon returns; the backoff timer fires after the delay.
    r.daemon.postFailure = null;
    r.daemon.healthFailure = null;
    r.clock.now += 1000;
    r.timers[0]!.run();
    await vi.waitFor(() => expect(r.daemon.received).toEqual(["session_start", "chunk s0#0", "chunk s0#1"]));
    await vi.waitFor(() => expect(r.controller.daemon.kind).toBe("ok"));
    expect(lastBadge(r).text).toBe("");
  });

  it("the minute tick retries even when the backoff timer never fired", async () => {
    const r = await rig();
    r.daemon.postFailure = new DaemonError("unreachable", "down");
    await r.controller.handle({ kind: "events", session: SID, events: [start] });
    await r.controller.kick();
    r.daemon.postFailure = null;
    await r.controller.tick();
    expect(r.daemon.received).toEqual(["session_start"]);
    expect(r.controller.daemon.kind).toBe("ok");
  });
});

describe("badge", () => {
  it("shows REC while a tab records and ? while one waits for consent", async () => {
    const r = await rig();
    await r.controller.checkDaemon();
    await r.controller.handle({ kind: "tab_state", state: "consent" }, 7);
    expect(lastBadge(r).text).toBe("?");
    await recordingWithAudio(r);
    expect(lastBadge(r).text).toBe("REC");
    await r.controller.handle({ kind: "tab_state", state: null }, 7);
    expect(lastBadge(r).text).toBe("");
  });

  it("REC only once the daemon has audio of the session: a start and events alone are not a recording", async () => {
    const r = await rig();
    await r.controller.checkDaemon();
    await r.controller.handle({ kind: "tab_state", state: "recording" }, 7); // the relay's order: the state, then the events
    await r.controller.handle({ kind: "events", session: SID, events: [start] as never }, 7);
    await r.controller.kick();
    expect(r.daemon.received).toEqual(["session_start"]);
    expect(lastBadge(r)).toMatchObject({ text: "…", title: expect.stringMatching(/waiting for the call's sound/) });
    expect(r.controller.status()).toMatchObject({ recording: false, audioSessions: [] });
    await r.controller.handle({ kind: "chunk", session: SID, stream: "mix", seq: 0, t: 2000, data: bytesToBase64(new Uint8Array([1])) }, 7);
    await r.controller.kick();
    await vi.waitFor(() => expect(lastBadge(r).text).toBe("REC"));
    expect(r.controller.status()).toMatchObject({ recording: true, audioSessions: [SID] });
  });

  it("a chunk the daemon did not take (it is down) does not light REC; the backlog going through does", async () => {
    const r = await rig();
    await r.controller.checkDaemon();
    r.daemon.postFailure = new DaemonError("unreachable", "down");
    r.daemon.healthFailure = r.daemon.postFailure;
    await recordingWithAudio(r);
    expect(lastBadge(r).text).toBe("!");
    expect(r.controller.status().recording).toBe(false);
    r.daemon.postFailure = r.daemon.healthFailure = null;
    await r.controller.tick();
    await vi.waitFor(() => expect(lastBadge(r).text).toBe("REC"));
  });

  it("another call's audio does not light REC for this one", async () => {
    const r = await rig();
    await r.controller.checkDaemon();
    await recordingWithAudio(r, 7);
    await r.controller.handle({ kind: "tab_state", state: null }, 7);
    await r.controller.handle({ kind: "events", session: "meet-20261203T111530-zz9q", events: [{ ...start, session: "meet-20261203T111530-zz9q" }] as never }, 8);
    await r.controller.handle({ kind: "tab_state", state: "recording" }, 8);
    expect(lastBadge(r).text).toBe("…");
  });

  it("a call whose sound cannot be reached shows ! over a recording, and does not hold back an update", async () => {
    const applyUpdate = vi.fn();
    const r = await rig({ applyUpdate });
    await r.controller.checkDaemon();
    await recordingWithAudio(r, 7);
    await r.controller.handle({ kind: "tab_state", state: "blocked" }, 8);
    expect(lastBadge(r)).toMatchObject({ text: "!", title: expect.stringMatching(/cannot record/) });
    await r.controller.updateAvailable();
    expect(applyUpdate).not.toHaveBeenCalled(); // the other tab records
    await r.controller.forgetTab(7);
    await r.controller.tick();
    expect(applyUpdate).toHaveBeenCalledTimes(1);
  });

  it("remembers tab states across a service-worker restart and forgets closed tabs", async () => {
    const r = await rig();
    await r.controller.checkDaemon();
    await recordingWithAudio(r);
    const restarted = await rig({}, r);
    expect(restarted.badges.at(-1)!.text).toBe("REC"); // from storage, before any check
    await restarted.controller.checkDaemon();
    expect(restarted.badges.at(-1)!.text).toBe("REC");
    await restarted.controller.forgetTab(7);
    expect(restarted.badges.at(-1)!.text).toBe("");
  });

  it("shows ! when the outbox cap refuses audio", async () => {
    const r = await rig({ capBytes: 4 });
    await r.controller.checkDaemon();
    const reply = await r.controller.handle({
      kind: "chunk",
      session: SID,
      stream: "s0",
      seq: 0,
      t: 2000,
      data: bytesToBase64(new Uint8Array(10)),
    });
    expect(reply).toEqual({ ok: false, refused: true });
    expect(lastBadge(r).text).toBe("!");
    expect(lastBadge(r).title).toMatch(/audio was lost/i);
  });
});

describe("config for the page", () => {
  it("get_config gives the daemon's exclude list and platforms, and says whether we are paired", async () => {
    const r = await rig();
    const reply = await r.controller.handle({ kind: "get_config" });
    expect(reply).toEqual({
      paired: true,
      platforms: { meet: { enabled: true, start: "ask" } },
      exclude: ["secret"],
    });
  });

  it("falls back to the cached config when the daemon is down", async () => {
    const r = await rig();
    await r.controller.handle({ kind: "get_config" });
    r.daemon.postFailure = new DaemonError("unauthorized", "x", 401); // makes extensionConfig throw
    const reply = (await r.controller.handle({ kind: "get_config" })) as { exclude: string[] };
    expect(reply.exclude).toEqual(["secret"]);
  });

  it("all platforms off shows the dash", async () => {
    const r = await rig();
    r.daemon.config = { protocol: 1, platforms: { meet: { enabled: false, start: "ask" } }, exclude: [] };
    await r.controller.checkDaemon();
    expect(lastBadge(r).text).toBe("—");
  });
});

describe("set_platform_start (the banner's «always record»)", () => {
  const ask = { kind: "set_platform_start", platform: "meet", start: "always" } as const;
  const MEET = "https://meet.google.com/abc-defg-hij";
  const send = (r: Rig, message: Parameters<Controller["handle"]>[0] = ask, ...url: [string?]) =>
    r.controller.handle(message, 5, 0, url.length ? url[0] : MEET);
  let warn: ReturnType<typeof vi.spyOn>;
  beforeEach(() => {
    warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
  });
  afterEach(() => warn.mockRestore());

  it("reads fresh settings, puts them with only the start changed, and refreshes the cached config", async () => {
    const r = await rig();
    r.daemon.settingsFile = { ...r.daemon.settingsFile, recording: { exclude: ["changed meanwhile"] } };
    expect(await send(r)).toEqual({ ok: true });
    expect(r.daemon.puts).toEqual([
      { platforms: { meet: { enabled: true, start: "always" } }, recording: { exclude: ["changed meanwhile"] } },
    ]);
    // the cached config the pages read already says always
    const reply = (await r.controller.handle({ kind: "get_config" })) as { platforms: Record<string, { start: string }> };
    expect(reply.platforms.meet!.start).toBe("always");
    expect(warn).not.toHaveBeenCalled();
  });

  it("survives a daemon that rejects the put: logs once, nothing thrown, config untouched", async () => {
    const r = await rig();
    r.daemon.putFailure = new DaemonError("rejected", "bad settings", 422);
    await expect(send(r)).resolves.toEqual({ ok: false });
    expect(warn).toHaveBeenCalledTimes(1);
    expect(r.daemon.puts).toEqual([]);
  });

  it("survives a daemon that is down when the settings are read", async () => {
    const r = await rig();
    r.daemon.settingsFailure = new DaemonError("unreachable", "down");
    await expect(send(r)).resolves.toEqual({ ok: false });
    expect(warn).toHaveBeenCalledTimes(1);
  });

  it("does nothing when the extension is not paired", async () => {
    const r = await rig({ paired: false });
    await expect(send(r)).resolves.toEqual({ ok: false });
    expect(r.daemon.puts).toEqual([]);
  });

  it("accepts only the platform of the sender's own page", async () => {
    const r = await rig();
    // a Zoom page (or a page we cannot place) asking for meet is ignored and logged once
    await expect(send(r, ask, "https://app.zoom.us/wc/123/join")).resolves.toEqual({ ok: false });
    await expect(send(r, ask, "https://evil.example/meet.google.com")).resolves.toEqual({ ok: false });
    await expect(send(r, ask, undefined)).resolves.toEqual({ ok: false });
    await expect(send(r, ask, "not a url")).resolves.toEqual({ ok: false });
    expect(r.daemon.puts).toEqual([]);
    expect(warn).toHaveBeenCalledTimes(4);
    expect(warn.mock.calls[0]![0]).toContain("ignored set_platform_start");
  });

  it.each([
    ["meet", "https://meet.google.com/abc-defg-hij"],
    ["telemost", "https://telemost.yandex.ru/j/123"],
    ["telemost", "https://telemost.360.yandex.ru/j/123"],
    ["discord", "https://discord.com/channels/1/2"],
    ["discord", "https://ptb.discord.com/channels/1/2"],
    ["discord", "https://canary.discord.com/channels/1/2"],
    ["zoom", "https://app.zoom.us/wc/123/join"],
    ["zoom", "https://zoom.us/wc/home"],
  ])("%s is matched from %s", async (platform, url) => {
    const r = await rig();
    r.daemon.settingsFile = { platforms: { [platform]: { enabled: true, start: "ask" } } };
    await expect(send(r, { ...ask, platform }, url)).resolves.toEqual({ ok: true });
    expect(r.daemon.puts).toEqual([{ platforms: { [platform]: { enabled: true, start: "always" } } }]);
  });

  it("refuses an unknown platform or a start mode that is not one", async () => {
    const r = await rig();
    await expect(send(r, { ...ask, platform: "skype" }, "https://skype.com/x")).resolves.toEqual({ ok: false });
    await expect(send(r, { ...ask, start: "sometimes" } as never)).resolves.toEqual({ ok: false });
    expect(r.daemon.puts).toEqual([]);
  });
});

describe("status for the popup", () => {
  it("reports the queue", async () => {
    const r = await rig();
    r.daemon.postFailure = new DaemonError("unreachable", "down");
    await r.controller.handle({ kind: "events", session: SID, events: [start] });
    await r.controller.kick();
    const status = r.controller.status();
    expect(status).toMatchObject({ paired: true, lostAudio: false, pendingItems: 1 });
    expect(status.pendingBytes).toBeGreaterThan(0);
    expect(status.daemon).toEqual({ kind: "unreachable" });
  });

  it("says whether any tab is recording (the onboarding page's test-call check)", async () => {
    const r = await rig();
    expect(r.controller.status().recording).toBe(false);
    await r.controller.setTabState(3, "consent");
    expect(r.controller.status().recording).toBe(false);
    await recordingWithAudio(r, 4);
    expect(r.controller.status().recording).toBe(true);
    await r.controller.forgetTab(4);
    expect(r.controller.status().recording).toBe(false);
  });
});

describe("service-worker restart", () => {
  it("renders the last known daemon state at once: no flash of the wrong badge", async () => {
    const r = await rig();
    r.daemon.healthFailure = new DaemonError("unreachable", "down");
    await r.controller.checkDaemon();
    expect(lastBadge(r).text).toBe("!");
    const restarted = await rig({}, r);
    expect(restarted.badges).toHaveLength(1);
    expect(restarted.badges[0]!.text).toBe("!"); // still down, shown before the first check

    const ok = await rig();
    await ok.controller.checkDaemon();
    const okRestarted = await rig({}, ok);
    expect(okRestarted.badges[0]!.text).toBe(""); // fine stays fine
  });

  it("with nothing known yet (browser just started) a paired extension starts out idle, not alarming", async () => {
    const r = await rig();
    expect(r.badges[0]!.text).toBe("");
  });

  it("lost audio survives a restart of both the outbox and the controller", async () => {
    const r = await rig({ capBytes: 4 });
    await r.controller.checkDaemon();
    await r.controller.handle({ kind: "chunk", session: SID, stream: "s0", seq: 0, t: 2000, data: bytesToBase64(new Uint8Array(10)) });
    expect(lastBadge(r).text).toBe("!");

    const restarted = await rig({ capBytes: 4 }, r); // same IndexedDB, same storage
    expect(restarted.badges[0]!.text).toBe("!");
    expect(restarted.controller.status().lostAudio).toBe(true);
    const reply = await restarted.controller.handle({ kind: "chunk", session: SID, stream: "s0", seq: 1, t: 4000, data: bytesToBase64(new Uint8Array(1)) });
    expect(reply).toEqual({ ok: false, refused: true }); // the sticky set survived too, though 1 byte would fit
  });
});

describe("status counters", () => {
  it("shows what the outbox dropped or the daemon did not know", async () => {
    const r = await rig();
    expect(r.controller.status()).toMatchObject({ droppedItems: 0, unknownSessionItems: 0 });
  });
});

describe("a closed tab ends its sessions", () => {
  const events = (r: Rig, list: unknown[], tab = 7) =>
    r.controller.handle({ kind: "events", session: SID, events: list as never }, tab);

  it("a tab closed without the page's session_end gets session_end page_closed from the background", async () => {
    const r = await rig();
    await r.controller.checkDaemon();
    await events(r, [start]);
    await events(r, [{ type: "activity", t: 2000, changes: [] }]);
    r.clock.now = 5_000_000;
    await r.controller.forgetTab(7); // tabs.onRemoved, or a loading tab whose relay is gone
    await r.controller.kick();
    expect(r.daemon.received).toEqual(["session_start", "activity", "session_end"]);
    await r.controller.forgetTab(7); // only once
    await r.controller.kick();
    expect(r.daemon.received.filter((t) => t === "session_end")).toHaveLength(1);
  });

  it("the synthetic end carries the background's clock and reason page_closed", async () => {
    const r = await rig();
    await r.controller.checkDaemon();
    await events(r, [start]);
    r.clock.now = 5_000_000;
    await r.controller.forgetTab(7);
    await r.controller.kick();
    expect(r.daemon.events.at(-1)).toEqual({ type: "session_end", t: 5_000_000, reason: "page_closed" });
  });

  it("a session that already sent its session_end is left alone", async () => {
    const r = await rig();
    await r.controller.checkDaemon();
    await events(r, [start]);
    await events(r, [{ type: "session_end", t: 3000, reason: "left" }]);
    await r.controller.forgetTab(7);
    await r.controller.kick();
    expect(r.daemon.received).toEqual(["session_start", "session_end"]);
  });

  it("events that arrive after the session_end (a relay retry) do not re-open the session", async () => {
    const r = await rig();
    await r.controller.checkDaemon();
    await events(r, [start]);
    await events(r, [{ type: "session_end", t: 3000, reason: "left" }]);
    await events(r, [{ type: "activity", t: 2500, changes: [] }]); // delivered late
    await r.controller.forgetTab(7);
    await r.controller.kick();
    expect(r.daemon.received.filter((t) => t === "session_end")).toHaveLength(1);
  });

  it("a session_end that comes before any tracked event is remembered too", async () => {
    const r = await rig();
    await r.controller.checkDaemon();
    await events(r, [{ type: "session_end", t: 3000, reason: "left" }]);
    await events(r, [{ type: "activity", t: 2500, changes: [] }]);
    await r.controller.forgetTab(7);
    await r.controller.kick();
    expect(r.daemon.received.filter((t) => t === "session_end")).toHaveLength(1);
  });

  it("the ended sessions survive a service-worker restart, and are bounded", async () => {
    const r = await rig();
    await r.controller.checkDaemon();
    await events(r, [start]);
    await events(r, [{ type: "session_end", t: 3000, reason: "left" }]);
    const restarted = await rig({}, r);
    await restarted.controller.checkDaemon();
    await restarted.controller.handle({ kind: "events", session: SID, events: [{ type: "activity", t: 2600, changes: [] }] as never }, 7);
    await restarted.controller.forgetTab(7);
    await restarted.controller.kick();
    expect(r.daemon.received.filter((t) => t === "session_end")).toHaveLength(1);

    for (let i = 0; i < 80; i++) {
      const sid = `meet-20261203T101530-${String(i).padStart(4, "a")}`.slice(0, 25);
      await restarted.controller.handle({ kind: "events", session: sid, events: [{ type: "session_end", t: 4000 + i, reason: "left" }] as never }, 7);
    }
    const stored = (await restarted.session.get(["endedSessions"])).endedSessions as string[];
    expect(stored.length).toBeLessThanOrEqual(50);
    expect(stored.at(-1)).toContain("meet-");
  });

  it("other tabs are not touched", async () => {
    const r = await rig();
    await r.controller.checkDaemon();
    await events(r, [start], 8);
    await r.controller.forgetTab(7);
    await r.controller.kick();
    expect(r.daemon.received).toEqual(["session_start"]);
  });

  it("the open sessions survive a service-worker restart", async () => {
    const r = await rig();
    await r.controller.checkDaemon();
    await events(r, [start]);
    const restarted = await rig({}, r);
    await restarted.controller.checkDaemon();
    await restarted.controller.forgetTab(7);
    await restarted.controller.kick();
    expect(r.daemon.received).toEqual(["session_start", "session_end"]);
  });
});

describe("a tab that loads something mid-call (tabs.onUpdated status loading)", () => {
  const events = (r: Rig, list: unknown[], sid = SID, tab = 7) =>
    r.controller.handle({ kind: "events", session: sid, events: list as never }, tab);
  const runTimers = async (r: Rig) => {
    for (const timer of r.timers.splice(0)) timer.run();
    await new Promise((resolve) => setTimeout(resolve, 0));
  };

  it("Meet's same-document navigation while admitting guests: the call keeps its session and REC badge", async () => {
    // The live sequence (Chrome 158): recording, then Meet rewrites its URL / loads a frame as the
    // host admits someone: onUpdated {status: loading} then {status: complete}; the relay is the same.
    const asked: number[] = [];
    const r = await rig({
      askTab: async (tabId) => {
        asked.push(tabId);
        return { session: SID, tabState: "recording" };
      },
    });
    await r.controller.checkDaemon();
    await recordingWithAudio(r);
    r.controller.tabLoading(7);
    expect(lastBadge(r).text).toBe("REC"); // nothing changes on `loading` itself
    await r.controller.tabComplete(7);
    await runTimers(r); // the settle timer is moot after `complete`
    await events(r, [{ type: "activity", t: 2000, changes: [] }]);
    await r.controller.kick();
    expect(asked).toEqual([7]);
    expect(r.daemon.received).toEqual(["session_start", "chunk s0#0", "activity"]); // no spurious session_end
    expect(lastBadge(r).text).toBe("REC");
    expect(r.controller.status().recording).toBe(true);
    await r.controller.forgetTab(7); // the tab is closed later: now it ends
    await r.controller.kick();
    expect(r.daemon.received).toEqual(["session_start", "chunk s0#0", "activity", "session_end"]);
  });

  it("a real reload: the new document owns no session, so the old one ends page_closed and the badge goes", async () => {
    const r = await rig({ askTab: async () => ({ session: null, tabState: null }) });
    await r.controller.checkDaemon();
    await events(r, [start]);
    await r.controller.handle({ kind: "tab_state", state: "recording" }, 7);
    r.controller.tabLoading(7);
    await r.controller.tabComplete(7);
    await r.controller.kick();
    expect(r.daemon.events.at(-1)).toMatchObject({ type: "session_end", reason: "page_closed" });
    expect(lastBadge(r).text).toBe("");
    expect(r.controller.status().recording).toBe(false);
  });

  it("the tab left the call page (no relay answers): every open session ends", async () => {
    const r = await rig({ askTab: async () => Promise.reject(new Error("Could not establish connection. Receiving end does not exist.")) });
    await r.controller.checkDaemon();
    await events(r, [start]);
    await r.controller.handle({ kind: "tab_state", state: "recording" }, 7);
    r.controller.tabLoading(7);
    await r.controller.tabComplete(7);
    await r.controller.kick();
    expect(r.daemon.received).toEqual(["session_start", "session_end"]);
    expect(lastBadge(r).text).toBe("");
  });

  it("without a `complete` the relay is asked after the settle time; an older timer does not ask early", async () => {
    const asked: number[] = [];
    const r = await rig({
      askTab: async (tabId) => {
        asked.push(tabId);
        return { session: SID, tabState: "recording" };
      },
    });
    await r.controller.checkDaemon();
    await events(r, [start]);
    r.controller.tabLoading(7);
    r.controller.tabLoading(7); // a second `loading` supersedes the first
    expect(r.timers.map((t) => t.ms)).toEqual([TAB_SETTLE_MS, TAB_SETTLE_MS]);
    await runTimers(r);
    expect(asked).toEqual([7]);
    await r.controller.kick();
    expect(r.daemon.received).toEqual(["session_start"]);
  });

  it("the relay's answer heals a badge state that drifted", async () => {
    const r = await rig({ askTab: async () => ({ session: SID, tabState: "recording" }) });
    await r.controller.checkDaemon();
    await recordingWithAudio(r);
    await r.controller.handle({ kind: "tab_state", state: "consent" }, 7);
    r.controller.tabLoading(7);
    await r.controller.tabComplete(7);
    expect(lastBadge(r).text).toBe("REC");
  });

  it("a tab with nothing open is not asked", async () => {
    const asked: number[] = [];
    const r = await rig({ askTab: async (tabId) => void asked.push(tabId) });
    r.controller.tabLoading(9);
    await r.controller.tabComplete(9);
    await runTimers(r);
    expect(asked).toEqual([]);
  });

  it("a new session in the same tab ends the tab's older open session once", async () => {
    const r = await rig();
    await r.controller.checkDaemon();
    await events(r, [start]);
    const other = "meet-20261203T111530-zz9q";
    await events(r, [{ ...start, session: other }], other);
    await r.controller.kick();
    const ends = r.daemon.events.filter((e) => (e as { type: string }).type === "session_end");
    expect(ends).toEqual([{ type: "session_end", t: r.clock.now, reason: "page_closed" }]);
    await events(r, [{ type: "activity", t: 2500, changes: [] }]); // a late retry of the old session
    await r.controller.forgetTab(7);
    await r.controller.kick();
    expect(r.daemon.events.filter((e) => (e as { type: string }).type === "session_end")).toHaveLength(2); // old + new, once each
  });

  describe("sessions in a subframe (Telemost /private-join/, Zoom iframe#webclient)", () => {
    const fromFrame = (r: Rig, list: unknown[], frame: number, tab = 7) =>
      r.controller.handle({ kind: "events", session: SID, events: list as never }, tab, frame);

    it("a session reported from a subframe is checked in that frame", async () => {
      const asked: [number, number][] = [];
      const r = await rig({
        askTab: async (tabId, frameId) => {
          asked.push([tabId, frameId]);
          return { session: SID, tabState: "recording" };
        },
      });
      await r.controller.checkDaemon();
      await fromFrame(r, [start], 3);
      r.controller.tabLoading(7);
      await r.controller.tabComplete(7);
      await r.controller.kick();
      expect(asked).toEqual([[7, 3]]);
      expect(r.daemon.received).toEqual(["session_start"]); // the frame still owns it: no session_end
    });

    it("a top-frame session is still checked in frame 0", async () => {
      const asked: [number, number][] = [];
      const r = await rig({
        askTab: async (tabId, frameId) => {
          asked.push([tabId, frameId]);
          return { session: SID, tabState: "recording" };
        },
      });
      await fromFrame(r, [start], 0);
      r.controller.tabLoading(7);
      await r.controller.tabComplete(7);
      expect(asked).toEqual([[7, 0]]);
    });

    it("a tab with no recorded frame is checked in frame 0", async () => {
      const asked: [number, number][] = [];
      const r = await rig({
        askTab: async (tabId, frameId) => {
          asked.push([tabId, frameId]);
          return { session: SID, tabState: "recording" };
        },
      });
      await events(r, [start]); // no frame id (an older caller)
      r.controller.tabLoading(7);
      await r.controller.tabComplete(7);
      expect(asked).toEqual([[7, 0]]);
    });

    const OTHER = "meet-20261203T111530-zz9q";
    const askFrames = (asked: number[], owns: Record<number, string | null>) => async (_tabId: number, frameId: number) => {
      asked.push(frameId);
      return { session: owns[frameId] ?? null, tabState: owns[frameId] ? ("recording" as const) : null };
    };

    it("a late session_end or chunk from an old frame does not redirect the check", async () => {
      const asked: number[] = [];
      const r = await rig({ askTab: askFrames(asked, { 3: SID }) });
      await r.controller.checkDaemon();
      await fromFrame(r, [start], 3);
      // a frame being torn down (a re-created iframe has a new frame id) flushes late messages
      await r.controller.handle({ kind: "events", session: OTHER, events: [{ type: "session_end", t: 5, reason: "page_closed" }] as never }, 7, 5);
      await r.controller.handle({ kind: "chunk", session: SID, stream: "s0", seq: 0, t: 1, data: bytesToBase64(new Uint8Array([1])) }, 7, 5);
      r.controller.tabLoading(7);
      await r.controller.tabComplete(7);
      await r.controller.kick();
      expect(asked).toEqual([3]);
      expect(r.daemon.received.filter((t) => t === "session_end")).toHaveLength(1); // only the late one's own end
      expect((r.session.data.openSessions as Record<string, string[]>)["7"]).toEqual([SID]); // the sub-frame session lives
    });

    it("a top-frame tab_state or get_config does not redirect a sub-frame session", async () => {
      const asked: number[] = [];
      const r = await rig({ askTab: askFrames(asked, { 3: SID }) });
      await r.controller.checkDaemon();
      await fromFrame(r, [start], 3);
      await r.controller.handle({ kind: "tab_state", state: null }, 7, 0);
      await r.controller.handle({ kind: "get_config" }, 7, 0);
      r.controller.tabLoading(7);
      await r.controller.tabComplete(7);
      await r.controller.kick();
      expect(asked).toEqual([3]);
      expect(r.daemon.received).toEqual(["session_start"]);
    });

    it("two sessions in two frames are each checked in their own frame", async () => {
      const asked: number[] = [];
      const r = await rig({ askTab: askFrames(asked, { 3: SID, 4: null }) });
      await r.controller.checkDaemon();
      await fromFrame(r, [start], 3);
      await r.controller.handle({ kind: "events", session: OTHER, events: [{ ...start, session: OTHER }] as never }, 7, 4);
      expect((r.session.data.openSessions as Record<string, string[]>)["7"]).toEqual([SID, OTHER]); // frame 4's start does not end frame 3's session
      r.controller.tabLoading(7);
      await r.controller.tabComplete(7);
      await r.controller.kick();
      expect([...asked].sort()).toEqual([3, 4]);
      // frame 3 still owns SID, frame 4 no longer owns OTHER: only OTHER ends
      expect((r.session.data.openSessions as Record<string, string[]>)["7"]).toEqual([SID]);
      expect(r.daemon.received.filter((t) => t === "session_end")).toHaveLength(1);
      expect(r.daemon.events.filter((e) => (e as { type: string }).type === "session_end")).toHaveLength(1);
    });

    it("a new session in a frame ends only that frame's older session", async () => {
      const r = await rig();
      await r.controller.checkDaemon();
      await fromFrame(r, [start], 3);
      await r.controller.handle({ kind: "events", session: OTHER, events: [{ ...start, session: OTHER }] as never }, 7, 3);
      await r.controller.kick();
      expect((r.session.data.openSessions as Record<string, string[]>)["7"]).toEqual([OTHER]);
      expect(r.daemon.received.filter((t) => t === "session_end")).toHaveLength(1);
    });

    it("the tab frame survives a service-worker restart", async () => {
      const asked: number[] = [];
      const askTab = async (_tabId: number, frameId: number) => {
        asked.push(frameId);
        return { session: SID, tabState: "recording" };
      };
      const first = await rig({ askTab });
      await fromFrame(first, [start], 3);
      const second = await rig({ askTab }, { ...first }); // a new controller over the same stores
      second.controller.tabLoading(7);
      await second.controller.tabComplete(7);
      expect(asked).toEqual([3]);
    });

    it("a subframe whose relay is gone ends the session and its frame is forgotten", async () => {
      const r = await rig({ askTab: async () => Promise.reject(new Error("Receiving end does not exist.")) });
      await r.controller.checkDaemon();
      await fromFrame(r, [start], 3);
      r.controller.tabLoading(7);
      await r.controller.tabComplete(7);
      await r.controller.kick();
      expect(r.daemon.received).toEqual(["session_start", "session_end"]);
      expect(r.session.data.sessionFrames).toEqual({});
    });
  });
});

describe("missing host permissions", () => {
  const A = "https://telemost.yandex.ru/*";
  const B = "http://127.0.0.1:47811/*";
  const granted = (perms: ReturnType<typeof fakePermissions>) => async () => {
    const out: string[] = [];
    for (const o of [A, B]) if (!(await perms.contains({ origins: [o] }))) out.push(o);
    return out;
  };

  it("computed at startup: badge ! and the popup's status lists them", async () => {
    const perms = fakePermissions([B]);
    const r = await rig({ missingOrigins: granted(perms) });
    expect(lastBadge(r).text).toBe("!");
    expect(lastBadge(r).title).toMatch(/Allow/);
    expect(await r.controller.handle({ kind: "get_status" })).toMatchObject({ missingOrigins: [A] });
  });

  it("nothing missing: no badge, an empty list; without a checker nothing is ever missing", async () => {
    const r = await rig({ missingOrigins: async () => [] });
    expect(lastBadge(r).text).toBe("");
    expect(r.controller.status().missingOrigins).toEqual([]);
    expect((await rig()).controller.status().missingOrigins).toEqual([]);
  });

  it("permissions.onAdded clears it, onRemoved brings it back", async () => {
    const perms = fakePermissions([B]);
    const r = await rig({ missingOrigins: granted(perms) });
    watchPermissions(perms, () => void r.controller.refreshPermissions());
    perms.grant(A);
    await vi.waitFor(() => expect(lastBadge(r).text).toBe(""));
    expect(r.controller.status().missingOrigins).toEqual([]);
    perms.revoke(A);
    await vi.waitFor(() => expect(lastBadge(r).text).toBe("!"));
    expect(r.controller.status().missingOrigins).toEqual([A]);
  });

  it("get_status recomputes: a grant the background was not told about shows up", async () => {
    const perms = fakePermissions([B]);
    const r = await rig({ missingOrigins: granted(perms) });
    perms.grant(A); // no listener wired
    expect(await r.controller.handle({ kind: "get_status" })).toMatchObject({ missingOrigins: [] });
    expect(lastBadge(r).text).toBe("");
  });

  it("the badge shows ! only while idle: recording and consent keep their own", async () => {
    const r = await rig({ missingOrigins: async () => [A] });
    await r.controller.setTabState(5, "consent");
    expect(lastBadge(r).text).toBe("?");
    await recordingWithAudio(r, 5);
    expect(lastBadge(r).text).toBe("REC");
    await r.controller.setTabState(5, null);
    expect(lastBadge(r).text).toBe("!");
  });

  it("a grant that arrives while no popup is open is kept for the next popup, and dismissing clears it", async () => {
    const perms = fakePermissions([B]);
    const r = await rig({ missingOrigins: granted(perms) });
    watchPermissions(perms, () => void r.controller.refreshPermissions());
    perms.grant(A); // the prompt closed the popup: only the background hears it
    await vi.waitFor(() => expect(lastBadge(r).text).toBe(""));
    expect(r.controller.status().reloadOrigins).toEqual([A]);
    expect(await r.controller.handle({ kind: "get_status" })).toMatchObject({ missingOrigins: [], reloadOrigins: [A] }); // the next popup
    await r.controller.handle({ kind: "dismiss_reload" });
    expect(r.controller.status().reloadOrigins).toEqual([]);
  });

  it("the hint survives a background restart (session storage) and the grant is noticed after one", async () => {
    const perms = fakePermissions([B]);
    const first = await rig({ missingOrigins: granted(perms) });
    perms.grant(A);
    // the event page was asleep: a new controller starts from the stored state and finds the grant
    const second = await rig({ missingOrigins: granted(perms) }, { daemon: first.daemon, local: first.local, session: first.session, dbName: first.dbName });
    expect(second.controller.status()).toMatchObject({ missingOrigins: [], reloadOrigins: [A] });
    const third = await rig({ missingOrigins: granted(perms) }, { daemon: first.daemon, local: first.local, session: first.session, dbName: first.dbName });
    expect(third.controller.status().reloadOrigins).toEqual([A]); // still there for the next popup
  });

  it("a page of the granted site reporting in clears the hint; a page of another site does not", async () => {
    const perms = fakePermissions([B]);
    const r = await rig({ missingOrigins: granted(perms) });
    perms.grant(A);
    await r.controller.refreshPermissions();
    await r.controller.handle({ kind: "tab_state", state: null }, 3, 0, "https://meet.google.com/abc-defg-hij");
    expect(r.controller.status().reloadOrigins).toEqual([A]);
    await r.controller.handle({ kind: "tab_state", state: "consent" }, 4, 0, "https://telemost.yandex.ru/private-join/x");
    expect(r.controller.status().reloadOrigins).toEqual([]);
  });

  it("a call page loading (get_config) clears the hint too, before any call starts", async () => {
    const perms = fakePermissions([B]);
    const r = await rig({ missingOrigins: granted(perms) });
    perms.grant(A);
    await r.controller.refreshPermissions();
    await r.controller.handle({ kind: "get_config" }, 3, 0, "https://meet.google.com/abc-defg-hij");
    expect(r.controller.status().reloadOrigins).toEqual([A]);
    await r.controller.handle({ kind: "get_config" }, 4, 0, "https://telemost.yandex.ru/private-join/x");
    expect(r.controller.status().reloadOrigins).toEqual([]);
  });

  it("the daemon's origin never goes into the reload list", async () => {
    const perms = fakePermissions([]);
    const r = await rig({ missingOrigins: granted(perms) });
    expect(r.controller.status().missingOrigins).toEqual([A, B]);
    perms.grant(A, B);
    await r.controller.refreshPermissions();
    expect(r.controller.status()).toMatchObject({ missingOrigins: [], reloadOrigins: [A] });
  });

  it("an origin that is revoked again leaves the hint", async () => {
    const perms = fakePermissions([B]);
    const r = await rig({ missingOrigins: granted(perms) });
    perms.grant(A);
    await r.controller.refreshPermissions();
    perms.revoke(A);
    await r.controller.refreshPermissions();
    expect(r.controller.status()).toMatchObject({ missingOrigins: [A], reloadOrigins: [] });
  });

  it("a stale check that finishes last does not overwrite a newer one", async () => {
    let calls = 0;
    const gates: (() => void)[] = [];
    const r = await rig({
      missingOrigins: () => {
        const n = ++calls;
        if (n === 1) return Promise.resolve([A]); // startup
        return new Promise<string[]>((resolve) => gates.push(() => resolve(n === 2 ? [A] : [])));
      },
    });
    const slow = r.controller.refreshPermissions(); // started first, sees the old state
    const fast = r.controller.refreshPermissions(); // started later, sees the grant
    gates[1]!();
    await fast;
    gates[0]!();
    await slow;
    expect(r.controller.status().missingOrigins).toEqual([]);
    expect(lastBadge(r).text).toBe("");
  });

  it("a checker that throws is ignored", async () => {
    const r = await rig({ missingOrigins: async () => Promise.reject(new Error("boom")) });
    expect(lastBadge(r).text).toBe("");
    expect(r.controller.status().missingOrigins).toEqual([]);
  });
});

describe("a newer version of the extension is ready", () => {
  it("is installed at once when nothing is being recorded", async () => {
    const applyUpdate = vi.fn();
    const r = await rig({ applyUpdate });
    await r.controller.updateAvailable();
    expect(applyUpdate).toHaveBeenCalledTimes(1);
  });

  it("waits for the call to end, also across a background restart", async () => {
    const applyUpdate = vi.fn();
    const first = await rig({ applyUpdate });
    await first.controller.handle({ kind: "events", session: SID, events: [start] }, 7, 0);
    await first.controller.handle({ kind: "tab_state", state: "recording" }, 7, 0);
    await first.controller.updateAvailable();
    await first.controller.tick();
    expect(applyUpdate).not.toHaveBeenCalled();

    const r = await rig({ applyUpdate }, first); // the event page was put to sleep and woke up
    await r.controller.tick();
    expect(applyUpdate).not.toHaveBeenCalled();
    await r.controller.handle({ kind: "events", session: SID, events: [{ type: "session_end", t: 2000, reason: "left" }] }, 7, 0);
    await r.controller.handle({ kind: "tab_state", state: null }, 7, 0);
    await r.controller.tick();
    expect(applyUpdate).toHaveBeenCalledTimes(1);
  });
});
