import { describe, expect, it } from "vitest";
import { BRIDGE_TAG, parsePageMessage, toRelay } from "../src/shared/bridge";
import {
  base64ToBytes,
  bytesToBase64,
  isAllowedSender,
  isToBackground,
  isTrustedPageCommand,
  PAGE_NOTICES,
  type ToBackground,
} from "../src/shared/messages";

const ME = "abcdefghijklmnopabcdefghijklmnop";
const ORIGIN = `chrome-extension://${ME}/`;
const fromPopup = { id: ME, url: `${ORIGIN}popup.html` };
const fromTab = { id: ME, tab: { id: 7 }, url: "https://meet.google.com/abc-defg-hij" };
/** An extension page opened in a tab (the onboarding page): it has a `tab`, but our origin. */
const fromOurTab = { id: ME, tab: { id: 9 }, url: `${ORIGIN}onboarding.html` };

const msg = (kind: ToBackground["kind"]) => ({ kind }) as ToBackground;

describe("who may send what to the background", () => {
  it.each(["events", "chunk", "tab_state", "get_config", "set_platform_start"] as const)("a content script may send %s", (kind) => {
    expect(isAllowedSender(msg(kind), fromTab, ME, ORIGIN)).toBe(true);
  });

  it.each(["auth_changed", "get_status", "dismiss_reload"] as const)("%s only from an extension page, never from a content script", (kind) => {
    expect(isAllowedSender(msg(kind), fromPopup, ME, ORIGIN)).toBe(true);
    expect(isAllowedSender(msg(kind), fromTab, ME, ORIGIN)).toBe(false);
  });

  it.each(["auth_changed", "get_status", "dismiss_reload"] as const)("an extension page opened in a tab (onboarding) may send %s", (kind) => {
    expect(isAllowedSender(msg(kind), fromOurTab, ME, ORIGIN)).toBe(true);
  });

  it.each(["events", "chunk", "tab_state", "get_config", "set_platform_start"] as const)("%s is not an extension-page message, in a tab or not", (kind) => {
    expect(isAllowedSender(msg(kind), fromPopup, ME, ORIGIN)).toBe(false);
    expect(isAllowedSender(msg(kind), fromOurTab, ME, ORIGIN)).toBe(false);
  });

  it("Firefox and its forks: moz-extension:// pages, content scripts on the web page's URL", () => {
    const origin = "moz-extension://0b9f2c1e-7a55-4c3e-9d0e-3f1a2b4c5d6e/";
    const id = "extension@pleed";
    expect(isAllowedSender(msg("get_status"), { id, tab: { id: 3 }, url: `${origin}onboarding.html` }, id, origin)).toBe(true);
    expect(isAllowedSender(msg("auth_changed"), { id, url: `${origin}popup.html` }, id, origin)).toBe(true);
    expect(isAllowedSender(msg("get_status"), { id, tab: { id: 3 }, url: "https://meet.google.com/x" }, id, origin)).toBe(false);
    expect(isAllowedSender(msg("events"), { id, tab: { id: 3 }, url: "https://meet.google.com/x" }, id, origin)).toBe(true);
  });

  it("a page URL that only looks like ours is not ours", () => {
    expect(isAllowedSender(msg("get_status"), { id: ME, tab: { id: 1 }, url: `https://evil.example/${ORIGIN}` }, ME, ORIGIN)).toBe(false);
    expect(isAllowedSender(msg("get_status"), { id: ME, tab: { id: 1 }, url: `chrome-extension://${"z".repeat(32)}/onboarding.html` }, ME, ORIGIN)).toBe(false);
  });

  it("without a URL, only a sender with no tab counts as an extension page", () => {
    expect(isAllowedSender(msg("get_status"), { id: ME }, ME, ORIGIN)).toBe(true);
    expect(isAllowedSender(msg("get_status"), { id: ME, tab: { id: 1 } }, ME, ORIGIN)).toBe(false);
  });

  it("another extension's id is refused", () => {
    expect(isAllowedSender(msg("events"), { id: "z".repeat(32), tab: { id: 1 }, url: "https://meet.google.com/x" }, ME, ORIGIN)).toBe(false);
    expect(isAllowedSender(msg("get_status"), { url: `${ORIGIN}popup.html` }, ME, ORIGIN)).toBe(false);
  });

  it("page commands (record/stop/status) are trusted only from the extension's own pages and background", () => {
    expect(isTrustedPageCommand(fromPopup, ME, ORIGIN)).toBe(true);
    expect(isTrustedPageCommand(fromOurTab, ME, ORIGIN)).toBe(true);
    expect(isTrustedPageCommand({ id: ME, url: `${ORIGIN}background.js` }, ME, ORIGIN)).toBe(true);
    expect(isTrustedPageCommand(fromTab, ME, ORIGIN)).toBe(false);
    expect(isTrustedPageCommand({ id: "other", url: `${ORIGIN}popup.html` }, ME, ORIGIN)).toBe(false);
  });
});

describe("message shapes", () => {
  it("recognises the background kinds only", () => {
    expect(isToBackground({ kind: "events" })).toBe(true);
    expect(isToBackground({ kind: "record_start" })).toBe(false);
    expect(isToBackground(null)).toBe(false);
    expect(isToBackground("events")).toBe(false);
  });

  it("base64 round-trips binary audio, including big chunks", () => {
    const bytes = new Uint8Array(100_000).map((_, i) => i % 256);
    expect(base64ToBytes(bytesToBase64(bytes))).toEqual(bytes);
  });
});

describe("page notices on the bridge", () => {
  const notice = (fields: Record<string, unknown>) => ({ __ct: BRIDGE_TAG, from: "page", type: "notice", ...fields });

  it("lists the notice kinds", () => {
    expect([...PAGE_NOTICES]).toEqual(["discord_dropped", "zoom_blocked"]);
  });

  it("notice with a known kind passes, unknown kind or non-integer code is rejected", () => {
    expect(parsePageMessage(notice({ kind: "zoom_blocked" }))).toEqual({ type: "notice", kind: "zoom_blocked" });
    expect(parsePageMessage(notice({ kind: "discord_dropped", code: 4006 }))).toEqual({ type: "notice", kind: "discord_dropped", code: 4006 });
    expect(parsePageMessage(notice({ kind: "discord_dropped", code: 0 }))).not.toBeNull();
    expect(parsePageMessage(notice({ kind: "discord_dropped", code: 65535 }))).not.toBeNull();
    expect(parsePageMessage(toRelay({ type: "notice", kind: "zoom_blocked" }))).not.toBeNull();
    expect(parsePageMessage(notice({ kind: "other" }))).toBeNull();
    expect(parsePageMessage(notice({}))).toBeNull();
    expect(parsePageMessage(notice({ kind: "discord_dropped", code: 4006.5 }))).toBeNull();
    expect(parsePageMessage(notice({ kind: "discord_dropped", code: -1 }))).toBeNull();
    expect(parsePageMessage(notice({ kind: "discord_dropped", code: 65536 }))).toBeNull();
    expect(parsePageMessage(notice({ kind: "discord_dropped", code: "4006" }))).toBeNull();
    expect(parsePageMessage(notice({ kind: "discord_dropped", code: null }))).toBeNull();
    expect(parsePageMessage(notice({ kind: "__proto__" }))).toBeNull();
  });
});

describe("sound missing on the bridge", () => {
  const sound = (fields: Record<string, unknown>) => ({ __ct: BRIDGE_TAG, from: "page", type: "sound", ...fields });

  it("passes a boolean with a short meeting code, nothing else", () => {
    expect(parsePageMessage(sound({ missing: true, meeting_code: "123", extra: 1 }))).toEqual({ type: "sound", missing: true, meeting_code: "123" });
    expect(parsePageMessage(sound({ missing: false, meeting_code: "" }))).toEqual({ type: "sound", missing: false, meeting_code: "" });
    expect(parsePageMessage(sound({ missing: "yes", meeting_code: "" }))).toBeNull();
    expect(parsePageMessage(sound({ missing: true }))).toBeNull();
    expect(parsePageMessage(sound({ missing: true, meeting_code: "x".repeat(201) }))).toBeNull();
  });
});
