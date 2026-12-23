import { readFileSync, readdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { PROTOCOL_VERSION, newSessionId, validateEvent } from "../src/shared/protocol";

const FIXTURES = join(dirname(fileURLToPath(import.meta.url)), "..", "..", "tests", "fixtures", "protocol");
const load = (name: string): unknown => JSON.parse(readFileSync(join(FIXTURES, name), "utf8"));

describe("protocol fixtures validate", () => {
  it("every event of the shared valid session passes the guards", () => {
    const events = load("valid_session.json") as unknown[];
    expect(events.length).toBeGreaterThan(5);
    for (const event of events) {
      expect(validateEvent(event), JSON.stringify(event)).toBeNull();
    }
  });

  it("every event of the mixed-lane session passes the guards", () => {
    for (const event of load("valid_mixed_lanes.json") as unknown[]) {
      expect(validateEvent(event), JSON.stringify(event)).toBeNull();
    }
  });

  it("every event of a session that continues another passes the guards", () => {
    const events = load("valid_continues.json") as unknown[];
    for (const event of events) expect(validateEvent(event), JSON.stringify(event)).toBeNull();
    expect(validateEvent({ ...(events[0] as object), continues: 5 })).toMatch(/continues/);
  });

  const invalid = readdirSync(FIXTURES).filter((n) => n.startsWith("invalid_"));

  it("finds the shared invalid fixtures", () => {
    expect(invalid.length).toBeGreaterThanOrEqual(4);
  });

  it.each(invalid)("%s is rejected", (name) => {
    expect(validateEvent(load(name))).not.toBeNull();
  });
});

describe("guards", () => {
  const stream = { type: "stream_added", t: 1, stream: "s1", kind: "lane", recorder_start: 2 };

  it("keeps extra fields and unknown event types (forward compatibility)", () => {
    expect(validateEvent({ ...stream, future: true })).toBeNull();
    expect(validateEvent({ type: "from_the_future", whatever: 1 })).toBeNull();
  });

  it("mixed is for lanes only, with a known signal and lags of 0..10000 ms", () => {
    const mixed = { signal: "multi", on_lag_ms: 350, off_lag_ms: 1200 };
    expect(validateEvent({ ...stream, mixed })).toBeNull();
    expect(validateEvent({ ...stream, mixed: { ...mixed, signal: "single" } })).toBeNull();
    expect(validateEvent({ ...stream, kind: "mic", mixed })).not.toBeNull();
    expect(validateEvent({ ...stream, kind: "participant", mixed })).not.toBeNull();
    expect(validateEvent({ ...stream, mixed: { ...mixed, signal: "both" } })).not.toBeNull();
    expect(validateEvent({ ...stream, mixed: { ...mixed, on_lag_ms: 10001 } })).not.toBeNull();
    expect(validateEvent({ ...stream, mixed: { ...mixed, off_lag_ms: -1 } })).not.toBeNull();
    expect(validateEvent({ ...stream, mixed: { signal: "multi", on_lag_ms: 1 } })).not.toBeNull();
    expect(validateEvent({ ...stream, mixed: null })).toBeNull();
  });

  it("title takes an optional meeting_code string", () => {
    const title = { type: "title", t: 1, title: "x" };
    expect(validateEvent(title)).toBeNull();
    expect(validateEvent({ ...title, meeting_code: "abc-defg-hij" })).toBeNull();
    expect(validateEvent({ ...title, meeting_code: 5 })).not.toBeNull();
  });

  it("refuses non-objects, missing types and non-number times", () => {
    expect(validateEvent(null)).not.toBeNull();
    expect(validateEvent([])).not.toBeNull();
    expect(validateEvent({ t: 1 })).not.toBeNull();
    expect(validateEvent({ ...stream, t: true })).not.toBeNull();
    expect(validateEvent({ ...stream, t: Number.NaN })).not.toBeNull();
    expect(validateEvent({ ...stream, t: -1 })).not.toBeNull();
  });

  it("refuses stream names the daemon would refuse", () => {
    expect(validateEvent({ ...stream, stream: "S1" })).not.toBeNull();
    expect(validateEvent({ ...stream, stream: "s1~2" })).not.toBeNull();
    expect(validateEvent({ ...stream, stream: "../x" })).not.toBeNull();
  });

  it("checks consent and session_end values", () => {
    const consent = { type: "consent", t: 1, mode: "ask", decision: "yes", buffered_from: 0 };
    expect(validateEvent(consent)).toBeNull();
    expect(validateEvent({ ...consent, decision: "maybe" })).not.toBeNull();
    expect(validateEvent({ type: "session_end", t: 1, reason: "left" })).toBeNull();
    expect(validateEvent({ type: "session_end", t: 1, reason: "boredom" })).not.toBeNull();
  });
});

describe("session ids", () => {
  it("builds <platform>-<YYYYMMDDTHHMMSS>-<4 base32> in UTC", () => {
    const id = newSessionId("meet", Date.UTC(2026, 11, 3, 10, 15, 30), () => 0.5);
    expect(id).toMatch(/^meet-20261203T101530-[a-z2-7]{4}$/);
  });

  it("produces ids the guard accepts", () => {
    const id = newSessionId("meet", 1796292930000);
    const start = {
      type: "session_start",
      protocol: PROTOCOL_VERSION,
      session: id,
      platform: "meet",
      meeting_code: "abc-defg-hij",
      title: "x",
      url: "https://meet.google.com/abc-defg-hij",
      started_at: 1796292930000,
      ext_version: "0.1.0",
      browser: "chrome/120",
    };
    expect(validateEvent(start)).toBeNull();
  });
});
