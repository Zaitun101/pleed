import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { CONFIG_RETRY_START_MS } from "../src/content/relay";
import type { ConfigReply } from "../src/shared/messages";
import { makeRig, track } from "./page-helpers";

const CODE = "12345678901234";
const ATTEMPT = "badc0ffee0ddf00d1234567890abcdef";
const GUEST = "Стенограмма · Учебный pleed";
const settings = (start: string): ConfigReply => ({
  paired: true, platforms: { telemost: { enabled: true, start, choose_recorder: true } }, exclude: [],
});

beforeEach(() => vi.useFakeTimers({ now: 1796374800000 }));
afterEach(() => vi.useRealTimers());

describe("Telemost recording chooser", () => {
  it.each(["always", "ask", "manual"])("captures nothing in %s until explicit personal confirmation", async (mode) => {
    const rig = makeRig({ platform: "telemost", config: settings(mode) });
    const send = rig.runtime.sendMessage.bind(rig.runtime);
    vi.spyOn(rig.runtime, "sendMessage").mockImplementation((message) =>
      message.kind === "personal_start" ? Promise.resolve({ attempt: ATTEMPT }) : send(message));
    const session = await rig.join("", CODE);
    rig.page.ctx().recordTrack("mic", "mic", track("sender"));
    rig.page.ctx().recordTrack("mix", "lane", track("receiver"));
    await rig.flush();
    expect(rig.relay.status()?.state).toBe("choose");
    expect(rig.banners).toEqual([]);
    expect(rig.runtime.forwarded).toEqual([]);
    expect(rig.recorders.started).toEqual([]);
    expect(rig.runtime.command({ kind: "record_start" })).toEqual({ ok: false });
    rig.runtime.command({ kind: "record_personal" });
    await rig.flush();
    expect(rig.recorders.started.map((entry) => entry.track.id)).toEqual(["sender", "receiver"]);
    expect(rig.runtime.forwarded).toContainEqual({ kind: "events", session, events: [
      expect.objectContaining({ type: "session_start", recording_role: "personal", recording_attempt: ATTEMPT }),
    ] });

    expect(rig.runtime.command({ kind: "record_stop" })).toEqual({ ok: true });
    await rig.flush();
    expect(rig.runtime.forwarded.filter((m) => m.kind === "chunk").map((m) => m.data)).toEqual(["final", "final"]);
    expect(rig.runtime.eventTypes.at(-1)).toBe("session_end");
  });

  it("does not capture while Telemost policy is unknown", async () => {
    const rig = makeRig({ platform: "telemost", config: "fail" });
    await rig.join("", CODE);
    await rig.addStream();
    expect(rig.recorders.started).toEqual([]);
    rig.runtime.config = settings("always");
    await vi.advanceTimersByTimeAsync(CONFIG_RETRY_START_MS);
    expect(rig.relay.status()?.state).toBe("choose");
    expect(rig.recorders.started).toEqual([]);
  });

  it("requires a trusted start and the expected self identity, and records only the remote lane", async () => {
    const rig = makeRig({
      platform: "telemost", config: { ...settings("always"), recorder: { attempt: ATTEMPT, code: CODE, name: GUEST } },
    });
    await rig.join("", CODE);
    rig.page.ctx().recordTrack("mic", "mic", track("sender"));
    rig.page.ctx().recordTrack("mix", "lane", track("receiver"));
    expect(rig.runtime.command({ kind: "guest_start" })).toMatchObject({ ok: false });
    rig.page.ctx().emit({ type: "directory", t: Date.now(), entries: [{ participant: "g", name: GUEST, is_self: true }] });
    await rig.flush();
    rig.runtime.command({ kind: "guest_start" }, { id: rig.runtime.id, url: rig.win.location.href, tab: {} });
    expect(rig.recorders.started).toEqual([]);
    expect(rig.runtime.command({ kind: "guest_start" })).toMatchObject({ ok: true });
    await rig.flush();
    expect(rig.recorders.started.map((entry) => entry.track.id)).toEqual(["receiver"]);
    expect(rig.runtime.eventTypes).not.toContain("consent");
    rig.page.ctx().emit({ type: "directory", t: Date.now(), entries: [{ participant: "g", name: "Other", is_self: true }] });
    await rig.flush();
    expect(rig.runtime.command({ kind: "guest_status" })).toEqual({ failure: true, drained: true });
  });
});
