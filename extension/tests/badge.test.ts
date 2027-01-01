import { describe, expect, it } from "vitest";
import { badgeFor, type BadgeInput } from "../src/background/badge";

const idle: BadgeInput = {
  daemon: { kind: "ok" },
  lostAudio: false,
  recording: false,
  starting: false,
  blocked: false,
  waitingConsent: false,
  permissionsMissing: false,
  allDisabled: false,
};
const badge = (over: Partial<BadgeInput>, lang: "en" | "ru" = "en") => badgeFor({ ...idle, ...over }, lang);

describe("badge states", () => {
  it("idle is empty", () => {
    expect(badge({}).text).toBe("");
  });

  it("a started recording with no audio stored yet is …, never REC", () => {
    expect(badge({ starting: true }).text).toBe("…");
    expect(badge({ starting: true, recording: true }).text).toBe("REC"); // another tab does record
    expect(badge({ starting: true, waitingConsent: true }).text).toBe("…");
  });

  it("a call that cannot be heard is ! even while something records, in both languages", () => {
    expect(badge({ blocked: true, recording: true })).toMatchObject({ text: "!", title: "pleed: cannot record: it does not hear the call you are in" });
    expect(badge({ blocked: true }, "ru").title).toMatch(/не могу записать/);
  });

  it("recording is REC on red", () => {
    const b = badge({ recording: true });
    expect(b.text).toBe("REC");
    expect(b.color).toBe("#d93025");
  });

  it("waiting for consent is ?", () => {
    expect(badge({ waitingConsent: true }).text).toBe("?");
  });

  it("all platforms disabled is a dash", () => {
    expect(badge({ allDisabled: true }).text).toBe("—");
  });

  it("daemon unreachable is ! on amber, even while recording", () => {
    const b = badge({ daemon: { kind: "unreachable" }, recording: true });
    expect(b.text).toBe("!");
    expect(b.color).toBe("#f9ab00");
  });

  it("missing host permissions are ! on amber while idle", () => {
    const b = badge({ permissionsMissing: true });
    expect(b.text).toBe("!");
    expect(b.color).toBe("#f9ab00");
    expect(b.title).toMatch(/Allow/);
    expect(badge({ permissionsMissing: true }, "ru").title).toMatch(/Разрешить/);
  });

  it("missing host permissions never hide a recording or a consent prompt (and do win over the off dash)", () => {
    expect(badge({ permissionsMissing: true, recording: true }).text).toBe("REC");
    expect(badge({ permissionsMissing: true, waitingConsent: true }).text).toBe("?");
    expect(badge({ permissionsMissing: true, allDisabled: true }).text).toBe("!");
  });

  it("lost audio is !", () => {
    expect(badge({ lostAudio: true, recording: true }).text).toBe("!");
  });

  it("not paired is ! with a pairing hint", () => {
    const b = badge({ daemon: { kind: "unpaired" } });
    expect(b.text).toBe("!");
    expect(b.title).toMatch(/pair/i);
  });

  it("protocol mismatch shows update hint: badge ! and the title names the side to update", () => {
    const ext = badge({ daemon: { kind: "protocol", update: "extension", daemon: 2 } });
    expect(ext.text).toBe("!");
    expect(ext.title).toMatch(/update the extension/i);
    const daemon = badge({ daemon: { kind: "protocol", update: "daemon", daemon: 0 } });
    expect(daemon.text).toBe("!");
    expect(daemon.title).toMatch(/update the daemon/i);
  });

  it("the title is in the UI language", () => {
    expect(badge({ recording: true }, "ru").title).toMatch(/запис/i);
    expect(badge({ daemon: { kind: "unreachable" } }, "ru").title).toMatch(/фоновая программа pleed/i); // never «демон»
  });
});
