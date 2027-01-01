import { readFileSync } from "node:fs";
import { describe, expect, it, vi } from "vitest";
import { DaemonError, stateFromError, type UploadOutcome } from "../src/background/api";
import { EVENTS_RECORD_MAX_BYTES, GIVE_UP_AFTER_MS, Outbox, type UploadApi } from "../src/background/outbox";

const SID = "meet-20261203T101530-k3x7";
const SID2 = "meet-20261203T101530-aaaa";

let dbCounter = 0;
const freshDb = () => `pleed-test-${++dbCounter}`;

const start = (sid: string, t: number) => ({
  type: "session_start",
  protocol: 1,
  session: sid,
  platform: "meet",
  meeting_code: "abc-defg-hij",
  title: "x",
  url: "https://meet.google.com/abc-defg-hij",
  started_at: t,
  ext_version: "0.1.0",
  browser: "chrome/120",
});
const activity = (t: number) => ({ type: "activity", t, changes: [] });
const bytesOf = (n: number, fill = 1) => new Uint8Array(n).fill(fill);

type Sent = { op: "events"; sid: string; events: { type: string; t?: number; started_at?: number; kind?: string }[] } | { op: "chunk"; sid: string; stream: string; seq: number; t: number; size: number };

/** Records what arrives. `failures` makes the first N calls fail like an unreachable daemon. */
class FakeApi implements UploadApi {
  sent: Sent[] = [];
  calls = 0;
  /** Sessions whose every upload fails with this error (a daemon bug limited to one session). */
  failSessions = new Map<string, DaemonError>();
  constructor(
    public failures = 0,
    public outcome: UploadOutcome = "stored",
    public failWith: () => DaemonError = () => new DaemonError("unreachable", "down"),
  ) {}
  private gate(sid: string) {
    this.calls++;
    const sessionFailure = this.failSessions.get(sid);
    if (sessionFailure) throw sessionFailure;
    if (this.failures > 0) {
      this.failures--;
      throw this.failWith();
    }
  }
  async postEvents(sid: string, events: unknown[], _batch?: string): Promise<UploadOutcome> {
    this.gate(sid);
    this.sent.push({ op: "events", sid, events: events as never });
    return this.outcome;
  }
  async putChunk(sid: string, stream: string, seq: number, t: number, bytes: Uint8Array): Promise<UploadOutcome> {
    this.gate(sid);
    this.sent.push({ op: "chunk", sid, stream, seq, t, size: bytes.byteLength });
    return this.outcome;
  }
}

const label = (s: Sent) => (s.op === "events" ? `e:${s.events.map((e) => e.type).join("+")}@${s.events[0]!.t ?? s.events[0]!.started_at}` : `c:${s.stream}#${s.seq}`);

describe("outbox replays after reconnect", () => {
  it("3 failed drains, then success: every item arrives once, in order", async () => {
    const outbox = await Outbox.open({ name: freshDb() });
    await outbox.enqueueEvents(SID, [start(SID, 1000)]);
    await outbox.enqueueChunk(SID, "s0", 0, 1000, bytesOf(10));
    await outbox.enqueueChunk(SID, "s0", 1, 3000, bytesOf(10));
    await outbox.enqueueEvents(SID, [activity(2000)]);
    await outbox.enqueueChunk(SID, "s0", 2, 5000, bytesOf(10));
    await outbox.enqueueEvents(SID, [{ type: "session_end", t: 6000, reason: "left" }]);

    const api = new FakeApi(3);
    const delays: number[] = [];
    for (let i = 0; i < 3; i++) {
      await expect(outbox.drain(api)).rejects.toMatchObject({ kind: "unreachable" });
      delays.push(outbox.retryDelayMs());
    }
    expect(delays).toEqual([1000, 2000, 4000]);
    expect(api.sent).toEqual([]);
    expect(outbox.bytes()).toBeGreaterThan(30);

    await outbox.drain(api);
    expect(api.sent.map(label)).toEqual([
      "e:session_start@1000",
      "c:s0#0",
      "e:activity@2000",
      "c:s0#1",
      "c:s0#2",
      "e:session_end@6000",
    ]);
    expect(outbox.bytes()).toBe(0);
    expect(outbox.retryDelayMs()).toBe(0);

    await outbox.drain(api); // nothing left: nothing is sent twice
    expect(api.sent).toHaveLength(6);
  });

  it("reports audio only once the daemon has taken a chunk: not events, not a failure, not an unknown session", async () => {
    const outbox = await Outbox.open({ name: freshDb() });
    const stored: string[] = [];
    outbox.onAudioStored = (sid) => void stored.push(sid);
    await outbox.enqueueEvents(SID, [start(SID, 1000)]);
    await outbox.drain(new FakeApi());
    expect(stored).toEqual([]);
    await outbox.enqueueChunk(SID, "s0", 0, 1000, bytesOf(10));
    await outbox.drain(new FakeApi(1)).catch(() => undefined);
    expect(stored).toEqual([]);
    await outbox.drain(new FakeApi());
    expect(stored).toEqual([SID]);
    await outbox.enqueueChunk(SID2, "s0", 0, 1000, bytesOf(10));
    await outbox.drain(new FakeApi(0, "unknown_session"));
    expect(stored).toEqual([SID]);
  });

  it("backoff doubles from 1 s up to 30 s", async () => {
    const outbox = await Outbox.open({ name: freshDb() });
    await outbox.enqueueEvents(SID, [start(SID, 1000)]);
    const api = new FakeApi(8);
    const delays: number[] = [];
    for (let i = 0; i < 8; i++) {
      await outbox.drain(api).catch(() => undefined);
      delays.push(outbox.retryDelayMs());
    }
    expect(delays).toEqual([1000, 2000, 4000, 8000, 16000, 30000, 30000, 30000]);
  });

  it("an item that went through before the failure is not sent again", async () => {
    const outbox = await Outbox.open({ name: freshDb() });
    await outbox.enqueueEvents(SID, [start(SID, 1000)]);
    await outbox.enqueueChunk(SID, "s0", 0, 1500, bytesOf(5));
    await outbox.enqueueChunk(SID, "s0", 1, 2500, bytesOf(5));
    let calls = 0;
    const flaky = new FakeApi();
    const original = flaky.putChunk.bind(flaky);
    flaky.putChunk = async (...args) => {
      if (++calls === 2) throw new DaemonError("unreachable", "down");
      return original(...args);
    };
    await expect(outbox.drain(flaky)).rejects.toMatchObject({ kind: "unreachable" });
    expect(flaky.sent.map(label)).toEqual(["e:session_start@1000", "c:s0#0"]);
    await outbox.drain(flaky);
    expect(flaky.sent.map(label)).toEqual(["e:session_start@1000", "c:s0#0", "c:s0#1"]);
  });
});

describe("ordering", () => {
  it("events go before chunks of the same time, whatever the enqueue order", async () => {
    const outbox = await Outbox.open({ name: freshDb() });
    await outbox.enqueueChunk(SID, "s0", 0, 1000, bytesOf(4));
    await outbox.enqueueEvents(SID, [start(SID, 1000)]);
    const api = new FakeApi();
    await outbox.drain(api);
    expect(api.sent.map(label)).toEqual(["e:session_start@1000", "c:s0#0"]);
  });

  it("keeps each session's order when sessions interleave", async () => {
    const outbox = await Outbox.open({ name: freshDb() });
    await outbox.enqueueEvents(SID, [start(SID, 1000)]);
    await outbox.enqueueEvents(SID2, [start(SID2, 1100)]);
    for (let seq = 0; seq < 3; seq++) {
      await outbox.enqueueChunk(SID2, "s0", seq, 2000 + seq * 2000, bytesOf(2));
      await outbox.enqueueChunk(SID, "s0", seq, 2100 + seq * 2000, bytesOf(2));
    }
    const api = new FakeApi();
    await outbox.drain(api);
    const seqs = (sid: string) => api.sent.filter((s) => s.sid === sid).map(label);
    expect(seqs(SID)).toEqual(["e:session_start@1000", "c:s0#0", "c:s0#1", "c:s0#2"]);
    expect(seqs(SID2)).toEqual(["e:session_start@1100", "c:s0#0", "c:s0#1", "c:s0#2"]);
  });

  it("items enqueued while a drain is running are sent too", async () => {
    const outbox = await Outbox.open({ name: freshDb() });
    await outbox.enqueueEvents(SID, [start(SID, 1000)]);
    const api = new FakeApi();
    const original = api.postEvents.bind(api);
    let injected = false;
    api.postEvents = async (...args) => {
      if (!injected) {
        injected = true;
        await outbox.enqueueChunk(SID, "s0", 0, 2000, bytesOf(3));
      }
      return original(...args);
    };
    await outbox.drain(api);
    expect(api.sent.map(label)).toEqual(["e:session_start@1000", "c:s0#0"]);
    expect(outbox.bytes()).toBe(0);
  });

  it("concurrent drains share one run", async () => {
    const outbox = await Outbox.open({ name: freshDb() });
    await outbox.enqueueEvents(SID, [start(SID, 1000)]);
    await outbox.enqueueChunk(SID, "s0", 0, 2000, bytesOf(3));
    const api = new FakeApi();
    await Promise.all([outbox.drain(api), outbox.drain(api), outbox.drain(api)]);
    expect(api.sent).toHaveLength(2);
  });
});

describe("persistence", () => {
  it("a restarted outbox (service worker restart) still holds everything", async () => {
    const name = freshDb();
    const first = await Outbox.open({ name });
    await first.enqueueEvents(SID, [start(SID, 1000)]);
    await first.enqueueChunk(SID, "s0", 0, 2000, bytesOf(7));
    const afterRestart = await Outbox.open({ name });
    expect(afterRestart.bytes()).toBe(first.bytes());
    expect(afterRestart.pendingCount()).toBe(2);
    const api = new FakeApi();
    await afterRestart.drain(api);
    expect(api.sent.map(label)).toEqual(["e:session_start@1000", "c:s0#0"]);
  });
});

describe("cap reached flags session", () => {
  it("refuses new chunks at the cap, flags the session, and sends lost_audio at the next upload", async () => {
    const outbox = await Outbox.open({ name: freshDb(), capBytes: 500, now: () => 9_000_000 });
    await outbox.enqueueEvents(SID, [start(SID, 1000)]); // about 270 bytes
    expect(await outbox.enqueueChunk(SID, "s0", 0, 2000, bytesOf(150))).toBe(true);
    expect(outbox.lostAudioSessions()).toEqual([]);

    expect(await outbox.enqueueChunk(SID, "s0", 1, 4000, bytesOf(150))).toBe(false);
    expect(await outbox.enqueueChunk(SID, "s0", 2, 6000, bytesOf(150))).toBe(false);
    expect(outbox.lostAudioSessions()).toEqual([SID]);
    expect(outbox.pendingCount()).toBe(3); // start, one chunk, one marker: the refused chunks were not stored

    const api = new FakeApi();
    await outbox.drain(api);
    expect(api.sent.map(label)).toEqual(["e:session_start@1000", "c:s0#0", "e:raw@9000000"]);
    const marker = api.sent.at(-1) as Extract<Sent, { op: "events" }>;
    expect(marker.events).toEqual([
      { type: "raw", t: 9_000_000, kind: "lost_audio", data: { reason: "outbox_full", stream: "s0", first_seq: 1 } },
    ]);
  });

  it("the marker has the shape of the shared fixture the daemon is tested with", async () => {
    const fixture = JSON.parse(
      readFileSync(new URL("../../tests/fixtures/protocol/lost_audio_marker.json", import.meta.url), "utf8"),
    ) as { type: string; kind: string; data: Record<string, unknown> };
    const outbox = await Outbox.open({ name: freshDb(), capBytes: 10, now: () => 9_000_000 });
    await outbox.enqueueChunk(SID, "s1", 12, 2000, bytesOf(60));
    const api = new FakeApi();
    await outbox.drain(api);
    const [marker] = (api.sent[0] as Extract<Sent, { op: "events" }>).events as unknown as (typeof fixture)[];
    expect(marker).toMatchObject({ type: fixture.type, kind: fixture.kind });
    expect(Object.keys(marker!).sort()).toEqual(Object.keys(fixture).sort());
    expect(Object.keys(marker!.data).sort()).toEqual(Object.keys(fixture.data).sort());
  });

  it("a refusal is sticky per stream: the daemon cannot use chunks after a gap, so none is stored", async () => {
    const outbox = await Outbox.open({ name: freshDb(), capBytes: 100 });
    expect(await outbox.enqueueChunk(SID, "s0", 0, 2000, bytesOf(80))).toBe(true);
    expect(await outbox.enqueueChunk(SID, "s0", 1, 4000, bytesOf(80))).toBe(false);
    await outbox.drain(new FakeApi()); // space is free again
    expect(await outbox.enqueueChunk(SID, "s0", 2, 6000, bytesOf(10))).toBe(false); // same stream: still refused
    expect(await outbox.enqueueChunk(SID, "s1", 0, 6000, bytesOf(10))).toBe(true); // another stream is fine
    expect(await outbox.enqueueChunk(SID2, "s0", 0, 6000, bytesOf(10))).toBe(true); // another session too
  });

  it("the flag and the sticky set survive a restart", async () => {
    const name = freshDb();
    const first = await Outbox.open({ name, capBytes: 100 });
    expect(await first.enqueueChunk(SID, "s0", 0, 2000, bytesOf(150))).toBe(false);
    expect(first.lostAudioSessions()).toEqual([SID]);

    const restarted = await Outbox.open({ name, capBytes: 100 });
    expect(restarted.lostAudioSessions()).toEqual([SID]);
    await restarted.drain(new FakeApi()); // frees all space
    expect(await restarted.enqueueChunk(SID, "s0", 1, 4000, bytesOf(10))).toBe(false);
    expect(await restarted.enqueueChunk(SID, "s1", 0, 4000, bytesOf(10))).toBe(true);
  });

  it("delivering session_end does not clear the flag while the session still has queued data", async () => {
    const name = freshDb();
    const outbox = await Outbox.open({ name, capBytes: 300, now: () => 9_000_000 });
    await outbox.enqueueEvents(SID, [start(SID, 1000)]);
    await outbox.enqueueChunk(SID, "s0", 0, 2000, bytesOf(100)); // refused: 270 + 100 > 300
    await outbox.enqueueEvents(SID, [{ type: "session_end", t: 8000, reason: "left" }]);
    expect(outbox.lostAudioSessions()).toEqual([SID]);

    // the daemon goes away right after session_end: the lost_audio marker (t later) is still queued
    const api = new FakeApi();
    const original = api.postEvents.bind(api);
    api.postEvents = async (sid, events, batch) => {
      if ((events[0] as { type: string }).type === "raw") throw new DaemonError("unreachable", "down");
      return original(sid, events, batch);
    };
    await expect(outbox.drain(api)).rejects.toMatchObject({ kind: "unreachable" });
    expect(api.sent.map(label)).toEqual(["e:session_start@1000", "e:session_end@8000"]);
    expect(outbox.lostAudioSessions()).toEqual([SID]);

    const restarted = await Outbox.open({ name, capBytes: 300 });
    expect(restarted.lostAudioSessions()).toEqual([SID]); // not forgotten by a restart either
    await restarted.drain(new FakeApi());
    expect(restarted.lostAudioSessions()).toEqual([]); // ended and fully delivered: now it clears
  });

  it("a flag of a session that never ended expires after a day", async () => {
    const name = freshDb();
    let now = 1_000_000;
    const first = await Outbox.open({ name, capBytes: 10, now: () => now });
    await first.enqueueChunk(SID, "s0", 0, 2000, bytesOf(60));
    await first.drain(new FakeApi()); // marker delivered, nothing queued, but no session_end ever came
    now += 25 * 3600 * 1000;
    const later = await Outbox.open({ name, capBytes: 10, now: () => now });
    expect(later.lostAudioSessions()).toEqual([]);
  });

  it("events are never refused: they are small and attribution depends on them", async () => {
    const outbox = await Outbox.open({ name: freshDb(), capBytes: 1 });
    await outbox.enqueueEvents(SID, [start(SID, 1000)]);
    expect(outbox.pendingCount()).toBe(1);
  });

  it("frees space as items are delivered", async () => {
    const outbox = await Outbox.open({ name: freshDb(), capBytes: 100 });
    expect(await outbox.enqueueChunk(SID, "s0", 0, 2000, bytesOf(80))).toBe(true);
    expect(await outbox.enqueueChunk(SID, "s1", 0, 4000, bytesOf(80))).toBe(false);
    await outbox.drain(new FakeApi());
    expect(await outbox.enqueueChunk(SID, "s2", 0, 6000, bytesOf(80))).toBe(true);
  });
});

describe("session_start goes first", () => {
  it("even when something carries an earlier t than started_at", async () => {
    const outbox = await Outbox.open({ name: freshDb() });
    await outbox.enqueueChunk(SID, "s0", 0, 500, bytesOf(4)); // buffered audio from before consent
    await outbox.enqueueEvents(SID, [{ type: "consent", t: 900, mode: "ask", decision: "yes", buffered_from: 500 }]);
    await outbox.enqueueEvents(SID, [start(SID, 1000)]);
    const api = new FakeApi();
    await outbox.drain(api);
    expect(api.sent.map(label)).toEqual(["e:session_start@1000", "c:s0#0", "e:consent@900"]);
  });

  it("session_start is first even when it travels in a batch with other events (it is stored alone)", async () => {
    const outbox = await Outbox.open({ name: freshDb() });
    await outbox.enqueueChunk(SID, "s0", 0, 500, bytesOf(4));
    await outbox.enqueueEvents(SID, [start(SID, 1000), activity(1500)]);
    const api = new FakeApi();
    await outbox.drain(api);
    expect(api.sent[0]).toMatchObject({ op: "events" });
    expect(api.sent.map(label)).toEqual(["e:session_start@1000", "c:s0#0", "e:activity@1500"]);
  });
});

describe("daemon answers", () => {
  it.each(["duplicate", "unknown_session"] as const)("%s counts as success", async (outcome) => {
    const outbox = await Outbox.open({ name: freshDb() });
    await outbox.enqueueEvents(SID, [start(SID, 1000)]);
    await outbox.enqueueChunk(SID, "s0", 0, 2000, bytesOf(5));
    const api = new FakeApi(0, outcome);
    await outbox.drain(api);
    expect(api.sent).toHaveLength(2);
    expect(outbox.pendingCount()).toBe(0);
    expect(outbox.bytes()).toBe(0);
    expect(outbox.unknownSessionCount()).toBe(outcome === "unknown_session" ? 2 : 0);
  });

  it("unknown_session is counted and logged, not discarded silently", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
    const outbox = await Outbox.open({ name: freshDb() });
    await outbox.enqueueChunk(SID, "s0", 0, 2000, bytesOf(5));
    await outbox.drain(new FakeApi(0, "unknown_session"));
    expect(outbox.unknownSessionCount()).toBe(1);
    expect(warn).toHaveBeenCalledWith(expect.stringContaining(SID));
    warn.mockRestore();
  });

  it("401 stops the drain, keeps the data and means unpaired", async () => {
    const outbox = await Outbox.open({ name: freshDb() });
    await outbox.enqueueEvents(SID, [start(SID, 1000)]);
    const api = new FakeApi(1, "stored", () => new DaemonError("unauthorized", "no", 401));
    const error = await outbox.drain(api).catch((e: unknown) => e);
    expect(stateFromError(error)).toEqual({ kind: "unpaired" });
    expect(outbox.pendingCount()).toBe(1);
  });

  it("an item the daemon refuses for good is dropped so it cannot block the queue", async () => {
    const outbox = await Outbox.open({ name: freshDb() });
    await outbox.enqueueEvents(SID, [start(SID, 1000)]);
    await outbox.enqueueChunk(SID, "s0", 0, 2000, bytesOf(5));
    const api = new FakeApi(1, "stored", () => new DaemonError("rejected", "bad event", 400));
    await outbox.drain(api);
    expect(api.sent.map(label)).toEqual(["c:s0#0"]);
    expect(outbox.pendingCount()).toBe(0);
    expect(outbox.droppedCount()).toBe(1);
  });

  it("an unexpected error from the api is treated as unreachable and keeps the data", async () => {
    const outbox = await Outbox.open({ name: freshDb() });
    await outbox.enqueueEvents(SID, [start(SID, 1000)]);
    const api = new FakeApi();
    api.postEvents = async () => {
      throw new TypeError("Failed to fetch");
    };
    await expect(outbox.drain(api)).rejects.toMatchObject({ kind: "unreachable" });
    expect(outbox.pendingCount()).toBe(1);
  });

  it("retries an events batch under the same batch id", async () => {
    const outbox = await Outbox.open({ name: freshDb() });
    await outbox.enqueueEvents(SID, [start(SID, 1000)]);
    const ids: (string | undefined)[] = [];
    let attempts = 0;
    const api: UploadApi = {
      async postEvents(_sid, _events, batchId) {
        ids.push(batchId);
        if (++attempts === 1) throw new DaemonError("unreachable", "response lost");
        return "stored";
      },
      async putChunk() {
        return "stored";
      },
    };
    await outbox.drain(api).catch(() => undefined);
    await outbox.drain(api);
    expect(ids).toHaveLength(2);
    expect(ids[0]).toBeTruthy();
    expect(ids[0]).toBe(ids[1]);
    expect(ids[0]).toMatch(/^[A-Za-z0-9._:-]{1,128}$/);
  });
});

describe("one failing session does not stall the others", () => {
  const serverError = () => new DaemonError("server", "boom", 500);

  async function twoSessions() {
    const outbox = await Outbox.open({ name: freshDb() });
    await outbox.enqueueEvents(SID, [start(SID, 1000)]);
    await outbox.enqueueChunk(SID, "s0", 0, 2000, bytesOf(5));
    await outbox.enqueueEvents(SID2, [start(SID2, 1100)]);
    await outbox.enqueueChunk(SID2, "s0", 0, 2100, bytesOf(5));
    return outbox;
  }

  it("a 5xx on one session skips to the next one, then the drain reports the error", async () => {
    const outbox = await twoSessions();
    const api = new FakeApi();
    api.failSessions.set(SID, serverError());
    await expect(outbox.drain(api)).rejects.toMatchObject({ kind: "server" });
    expect(api.sent.map((s) => s.sid)).toEqual([SID2, SID2]); // the healthy session got through
    expect(outbox.pendingCount()).toBe(2); // the failing one is kept, in order
    expect(outbox.retryDelayMs()).toBe(1000);

    api.failSessions.clear();
    await outbox.drain(api);
    expect(api.sent.filter((s) => s.sid === SID).map(label)).toEqual(["e:session_start@1000", "c:s0#0"]);
  });

  it("many quick failed passes do not give an item up: only time does", async () => {
    let now = 1_000_000;
    const outbox = await Outbox.open({ name: freshDb(), now: () => now });
    await outbox.enqueueEvents(SID, [start(SID, 1000)]);
    await outbox.enqueueEvents(SID2, [start(SID2, 1100)]);
    const api = new FakeApi();
    api.failSessions.set(SID, new DaemonError("server", "boom", 500));
    for (let pass = 0; pass < 50; pass++) {
      now += 1000; // a pass a second, the other session delivering every time
      await outbox.enqueueEvents(SID2, [activity(3000 + pass)]);
      await expect(outbox.drain(api)).rejects.toMatchObject({ kind: "server" });
    }
    expect(outbox.droppedCount()).toBe(0);
  });

  it("after 10 minutes of failures the stuck item is given up and what is behind it moves on", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
    let now = 1_000_000;
    const outbox = await Outbox.open({ name: freshDb(), now: () => now });
    await outbox.enqueueEvents(SID, [start(SID, 1000)]);
    await outbox.enqueueEvents(SID, [activity(2000)]);
    await outbox.enqueueEvents(SID2, [start(SID2, 1100)]);
    const api = new FakeApi();
    api.failSessions.set(SID, new DaemonError("server", "boom", 500));
    const pass = async () => {
      await outbox.enqueueEvents(SID2, [activity(now)]); // the other session keeps delivering
      await expect(outbox.drain(api)).rejects.toMatchObject({ kind: "server" });
    };
    await pass(); // first failure
    now += GIVE_UP_AFTER_MS - 1;
    await pass();
    expect(outbox.droppedCount()).toBe(0);
    now += 1;
    await pass();
    expect(outbox.droppedCount()).toBe(1); // session_start of SID
    expect(outbox.pendingCount()).toBe(1); // its activity is still queued (and has its own clock)

    api.failSessions.clear();
    await outbox.drain(api);
    expect(outbox.pendingCount()).toBe(0);
    warn.mockRestore();
  });

  it("giving up on a session_start flags the session like a refusal does (badge !, lost)", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
    let now = 1_000_000;
    const outbox = await Outbox.open({ name: freshDb(), now: () => now });
    await outbox.enqueueEvents(SID, [start(SID, 1000)]);
    await outbox.enqueueEvents(SID2, [start(SID2, 1100)]);
    const api = new FakeApi();
    api.failSessions.set(SID, new DaemonError("server", "boom", 500));
    const pass = async () => {
      await outbox.enqueueEvents(SID2, [activity(now)]);
      await expect(outbox.drain(api)).rejects.toMatchObject({ kind: "server" });
    };
    await pass();
    expect(outbox.lostAudioSessions()).toEqual([]); // not given up yet
    now += GIVE_UP_AFTER_MS;
    await pass();
    expect(outbox.droppedCount()).toBe(1);
    expect(outbox.lostAudioSessions()).toEqual([SID]);
    warn.mockRestore();
  });

  it("giving up on something other than a session_start does not flag the session", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
    let now = 1_000_000;
    const outbox = await Outbox.open({ name: freshDb(), now: () => now });
    await outbox.enqueueEvents(SID, [start(SID, 1000)]);
    const ok = new FakeApi();
    await outbox.drain(ok); // the start is through
    await outbox.enqueueEvents(SID, [activity(2000)]);
    await outbox.enqueueEvents(SID2, [start(SID2, 1100)]);
    const api = new FakeApi();
    api.failSessions.set(SID, new DaemonError("server", "boom", 500));
    await expect(outbox.drain(api)).rejects.toMatchObject({ kind: "server" });
    now += GIVE_UP_AFTER_MS;
    await outbox.enqueueEvents(SID2, [activity(now)]);
    await expect(outbox.drain(api)).rejects.toMatchObject({ kind: "server" });
    expect(outbox.droppedCount()).toBe(1);
    expect(outbox.lostAudioSessions()).toEqual([]);
    warn.mockRestore();
  });

  it("the failure clock survives a restart", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
    const name = freshDb();
    let now = 1_000_000;
    const first = await Outbox.open({ name, now: () => now });
    await first.enqueueEvents(SID, [start(SID, 1000)]);
    await first.enqueueEvents(SID2, [start(SID2, 1100)]);
    const api = new FakeApi();
    api.failSessions.set(SID, new DaemonError("server", "boom", 500));
    await expect(first.drain(api)).rejects.toMatchObject({ kind: "server" });
    now += GIVE_UP_AFTER_MS;
    const restarted = await Outbox.open({ name, now: () => now });
    await restarted.enqueueEvents(SID2, [activity(5000)]);
    await expect(restarted.drain(api)).rejects.toMatchObject({ kind: "server" });
    expect(restarted.droppedCount()).toBe(1);
    expect(restarted.pendingCount()).toBe(0);
    warn.mockRestore();
  });

  it("a success of the session starts the failure clock again", async () => {
    let now = 1_000_000;
    const outbox = await Outbox.open({ name: freshDb(), now: () => now });
    await outbox.enqueueEvents(SID, [start(SID, 1000)]);
    await outbox.enqueueChunk(SID, "s0", 0, 2000, bytesOf(5));
    await outbox.enqueueEvents(SID2, [start(SID2, 1100)]);
    const api = new FakeApi();
    let failChunks = false;
    api.failSessions.set(SID, new DaemonError("server", "boom", 500));
    const original = api.putChunk.bind(api);
    api.putChunk = async (...args) => {
      if (failChunks) throw new DaemonError("server", "boom", 500);
      return original(...args);
    };
    await expect(outbox.drain(api)).rejects.toMatchObject({ kind: "server" }); // the start fails at t0
    now += GIVE_UP_AFTER_MS - 1000;
    api.failSessions.clear();
    failChunks = true;
    await outbox.enqueueEvents(SID2, [activity(3000)]);
    await expect(outbox.drain(api)).rejects.toMatchObject({ kind: "server" }); // start ok, chunk fails
    now += 2000; // 10 min after the start's first failure, but the chunk failed only 2 s ago
    await outbox.enqueueEvents(SID2, [activity(3001)]);
    await expect(outbox.drain(api)).rejects.toMatchObject({ kind: "server" });
    expect(outbox.droppedCount()).toBe(0);
  });

  it("a chunk given up on ends its stream like a refused one: sticky, queued chunks dropped, marker sent", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
    let now = 1_000_000;
    const outbox = await Outbox.open({ name: freshDb(), now: () => now });
    await outbox.enqueueEvents(SID, [start(SID, 1000)]);
    await outbox.enqueueChunk(SID, "s0", 0, 2000, bytesOf(5));
    await outbox.enqueueChunk(SID, "s0", 1, 4000, bytesOf(5));
    await outbox.enqueueChunk(SID, "s1", 0, 4500, bytesOf(5));
    await outbox.enqueueEvents(SID2, [start(SID2, 1100)]);
    await outbox.drain(new FakeApi()); // drain the starts... and everything: refill what fails below
    await outbox.enqueueChunk(SID, "s0", 2, 6000, bytesOf(5));
    await outbox.enqueueChunk(SID, "s0", 3, 8000, bytesOf(5));
    await outbox.enqueueChunk(SID, "s1", 1, 8500, bytesOf(5));
    const api = new FakeApi();
    const original = api.putChunk.bind(api);
    api.putChunk = async (sid, stream, seq, t, bytes) => {
      if (stream === "s0" && seq === 2) throw new DaemonError("server", "boom", 500);
      return original(sid, stream, seq, t, bytes);
    };
    const pass = async () => {
      await outbox.enqueueEvents(SID2, [activity(now)]);
      await expect(outbox.drain(api)).rejects.toMatchObject({ kind: "server" });
    };
    await pass();
    now += GIVE_UP_AFTER_MS;
    await pass();
    await outbox.drain(api);
    expect(outbox.pendingCount()).toBe(0);
    const sent = api.sent.filter((x) => x.sid === SID).map(label);
    expect(sent).toContain("c:s1#1"); // the other stream goes on
    expect(sent).not.toContain("c:s0#3"); // queued behind the gap: dropped
    const marker = api.sent.flatMap((x) => (x.op === "events" ? x.events : [])).find((e) => e.type === "raw") as unknown as {
      data: Record<string, unknown>;
    };
    expect(marker.data).toEqual({ reason: "upload_failed", stream: "s0", first_seq: 2 });
    expect(outbox.lostAudioSessions()).toEqual([SID]);
    expect(await outbox.enqueueChunk(SID, "s0", 4, 10_000, bytesOf(5))).toBe(false); // sticky
    warn.mockRestore();
  });

  it("when everything fails with 5xx (a daemon-wide bug) nothing is ever dropped", async () => {
    const outbox = await twoSessions();
    const api = new FakeApi(100, "stored", serverError);
    for (let pass = 0; pass < 12; pass++) await expect(outbox.drain(api)).rejects.toMatchObject({ kind: "server" });
    expect(outbox.droppedCount()).toBe(0);
    expect(outbox.pendingCount()).toBe(4);
  });
});

describe("failures back off, whatever failed", () => {
  it("a storage error during a drain also counts, so there is no tight retry loop", async () => {
    const outbox = await Outbox.open({ name: freshDb() });
    await outbox.enqueueEvents(SID, [start(SID, 1000)]);
    vi.spyOn(outbox as unknown as { remove: () => Promise<void> }, "remove").mockRejectedValueOnce(new Error("QuotaExceededError"));
    await expect(outbox.drain(new FakeApi())).rejects.toThrow("QuotaExceededError");
    expect(outbox.retryDelayMs()).toBe(1000);
  });
});

describe("keeping the service worker alive", () => {
  it("calls keepAlive every few uploaded items", async () => {
    const keepAlive = vi.fn();
    const outbox = await Outbox.open({ name: freshDb(), keepAlive });
    await outbox.enqueueEvents(SID, [start(SID, 1000)]);
    for (let seq = 0; seq < 20; seq++) await outbox.enqueueChunk(SID, "s0", seq, 2000 + seq, bytesOf(2));
    await outbox.drain(new FakeApi());
    expect(keepAlive.mock.calls.length).toBeGreaterThanOrEqual(4);
  });

  it("a keepAlive that throws does not stop the drain", async () => {
    const outbox = await Outbox.open({
      name: freshDb(),
      keepAlive: () => {
        throw new Error("no api");
      },
    });
    for (let seq = 0; seq < 12; seq++) await outbox.enqueueChunk(SID, "s0", seq, 2000 + seq, bytesOf(2));
    const api = new FakeApi();
    await outbox.drain(api);
    expect(api.sent).toHaveLength(12);
  });
});

describe("large pre-consent flush", () => {
  const raw = (t: number, size: number) => ({ type: "raw", t, kind: "meet.sync", data: { text: "x".repeat(size) } });
  /** Like the daemon: a body over its limit is refused with 413 ("rejected"). */
  class LimitedApi extends FakeApi {
    constructor(private readonly limit: number) {
      super();
    }
    override async postEvents(sid: string, events: unknown[], batch?: string): Promise<UploadOutcome> {
      if (new TextEncoder().encode(JSON.stringify(events)).length > this.limit) throw new DaemonError("rejected", "too_large", 413);
      return super.postEvents(sid, events, batch);
    }
  }

  it("keeps session_start in a record of its own and splits the rest under the record cap; nothing is lost", async () => {
    expect(EVENTS_RECORD_MAX_BYTES).toBe(1024 * 1024);
    const outbox = await Outbox.open({ name: freshDb() });
    const events = [start(SID, 1000), ...Array.from({ length: 12 }, (_, i) => raw(1001 + i, 400_000)), activity(2000)];
    await outbox.enqueueEvents(SID, events);
    expect(outbox.pendingCount()).toBeGreaterThanOrEqual(7); // start + 12 x 400 kB in records of at most 1 MiB

    const api = new LimitedApi(EVENTS_RECORD_MAX_BYTES + 1024);
    await outbox.drain(api);
    const posts = api.sent as Extract<Sent, { op: "events" }>[];
    expect(posts[0]!.events.map((e) => e.type)).toEqual(["session_start"]);
    expect(posts.flatMap((p) => p.events)).toHaveLength(events.length); // every event, once
    expect(posts.flatMap((p) => p.events.map((e) => e.t ?? e.started_at))).toEqual(events.map((e) => (e as { t?: number }).t ?? 1000));
    expect(outbox.droppedCount()).toBe(0);
    expect(outbox.lostAudioSessions()).toEqual([]);
  });

  it("a session_start the daemon refuses for good flags the session (badge !) instead of vanishing silently", async () => {
    const name = freshDb();
    let now = 1_000_000;
    const outbox = await Outbox.open({ name, now: () => now });
    await outbox.enqueueEvents(SID, [start(SID, 1000)]);
    await outbox.enqueueEvents(SID, [activity(2000)]);
    const api = new FakeApi(1, "stored", () => new DaemonError("rejected", "too_large", 413));
    await outbox.drain(api);
    expect(outbox.droppedCount()).toBe(1);
    expect(outbox.lostAudioSessions()).toEqual([SID]);
    await outbox.enqueueEvents(SID, [{ type: "session_end", t: 3000, reason: "left" }]);
    await outbox.drain(api); // delivered (the daemon answers unknown session): the flag stays
    expect(outbox.lostAudioSessions()).toEqual([SID]);
    expect((await Outbox.open({ name, now: () => now })).lostAudioSessions()).toEqual([SID]); // and survives a restart
    now += 25 * 3600 * 1000;
    expect(outbox.lostAudioSessions()).toEqual([]); // a day later it is forgotten
    expect((await Outbox.open({ name, now: () => now })).lostAudioSessions()).toEqual([]);
  });
});

describe("a cold start with a big backlog", () => {
  /** Store names whose values (not just keys) are read while `fn` runs. */
  async function valueReads(fn: () => Promise<unknown>): Promise<string[]> {
    const names: string[] = [];
    const proto = IDBObjectStore.prototype as unknown as Record<string, (...args: unknown[]) => unknown>;
    const originals = new Map<string, (...args: unknown[]) => unknown>();
    for (const method of ["get", "getAll", "openCursor"]) {
      const original = proto[method]!;
      originals.set(method, original);
      proto[method] = function (this: IDBObjectStore, ...args: unknown[]) {
        names.push(this.name);
        return original.apply(this, args);
      };
    }
    try {
      await fn();
    } finally {
      for (const [method, original] of originals) proto[method] = original;
    }
    return names;
  }

  it("opening reads only the small item headers, never the audio bytes or the events", async () => {
    const name = freshDb();
    const first = await Outbox.open({ name });
    await first.enqueueEvents(SID, [start(SID, 1000)]);
    for (let seq = 0; seq < 20; seq++) await first.enqueueChunk(SID, "s0", seq, 2000 + seq * 2000, bytesOf(1000));
    let reopened: Outbox | undefined;
    const read = await valueReads(async () => {
      reopened = await Outbox.open({ name });
    });
    expect(read).not.toContain("chunks");
    expect(read).not.toContain("events");
    expect(reopened!.pendingCount()).toBe(21);
    expect(reopened!.bytes()).toBe(first.bytes());
    const api = new FakeApi();
    await reopened!.drain(api);
    expect(api.sent.map(label).slice(0, 3)).toEqual(["e:session_start@1000", "c:s0#0", "c:s0#1"]);
  });

  it("a database of the previous version is migrated: its items get headers and are delivered", async () => {
    const name = freshDb();
    await new Promise<void>((resolve, reject) => {
      const open = indexedDB.open(name, 2);
      open.onupgradeneeded = () => {
        const db = open.result;
        db.createObjectStore("events", { keyPath: "id", autoIncrement: true });
        db.createObjectStore("chunks", { keyPath: "id", autoIncrement: true });
        db.createObjectStore("lost", { keyPath: "sid" });
      };
      open.onsuccess = () => {
        const db = open.result;
        const tx = db.transaction(["events", "chunks"], "readwrite");
        tx.objectStore("events").add({ sid: SID, t: 1000, size: 300, batch: "b1", events: [start(SID, 1000)], start: true });
        tx.objectStore("chunks").add({ sid: SID, stream: "s0", seq: 0, t: 2000, size: 5, bytes: bytesOf(5), strikes: 2 });
        tx.oncomplete = () => {
          db.close();
          resolve();
        };
        tx.onerror = () => reject(tx.error);
      };
      open.onerror = () => reject(open.error);
    });
    const outbox = await Outbox.open({ name });
    expect(outbox.pendingCount()).toBe(2);
    expect(outbox.bytes()).toBe(305);
    const api = new FakeApi();
    await outbox.drain(api);
    expect(api.sent.map(label)).toEqual(["e:session_start@1000", "c:s0#0"]);
    expect((await Outbox.open({ name })).pendingCount()).toBe(0);
  });
});
