// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { loadAuth } from "../src/background/settings";
import { loadJoinOff } from "../src/shared/join-off";
import { mountPopup, type Popup } from "../src/popup/popup";
import type { ToPage } from "../src/shared/messages";
import { codeField } from "../src/ui/code-field";
import { EXT_ORIGIN, fakeEnv, paste, session, settle, text, type FakeEnv } from "./ui-helpers";

const NOW = Date.UTC(2026, 11, 4, 9, 0, 0);
let popup: Popup | null = null;

beforeEach(() => {
  vi.useFakeTimers({ now: NOW });
  document.body.replaceChildren();
});
afterEach(() => {
  popup?.destroy();
  popup = null;
  vi.useRealTimers();
});

async function open(env: FakeEnv): Promise<HTMLElement> {
  const root = document.createElement("div");
  document.body.append(root);
  popup = mountPopup(root, env);
  await settle(vi);
  return root;
}

const hero = (root: HTMLElement) => root.querySelector<HTMLElement>(".hero")!;
const mainButton = (root: HTMLElement) => hero(root).querySelector<HTMLButtonElement>("button.btn-xl");

function type(input: HTMLInputElement, value: string): void {
  input.value = value;
  input.dispatchEvent(new Event("input", { bubbles: true }));
}

function key(input: HTMLInputElement, name: string): void {
  input.dispatchEvent(new KeyboardEvent("keydown", { key: name, bubbles: true, cancelable: true }));
}

describe("popup renders each daemon state", () => {
  it("daemon offline: says so and shows the fix with copy buttons", async () => {
    const env = fakeEnv();
    env.daemon.up = false;
    const root = await open(env);
    expect(hero(root).classList).toContain("tone-off");
    expect(text(hero(root))).toContain("Daemon offline");
    const commands = [...root.querySelectorAll(".cmd code")].map((c) => c.textContent);
    expect(commands).toEqual(["pleed serve", "pleed setup"]);
    root.querySelector<HTMLButtonElement>(".cmd button")!.click();
    await settle(vi);
    expect(env.copied).toEqual(["pleed serve"]);
    expect(text(root)).toMatch(/kept in the browser/i); // recordings are not lost meanwhile
    expect(root.querySelector(".code-field")).toBeNull();
  });

  it("not paired: the 6-digit code field and a way to get a code", async () => {
    const env = fakeEnv({ paired: false });
    const root = await open(env);
    expect(hero(root).classList).toContain("tone-pair");
    expect(root.querySelectorAll(".code-field input")).toHaveLength(6);
    const help = [...root.querySelectorAll("a")].find((a) => a.textContent === "How do I get a code?")!;
    help.click();
    expect(env.opened).toEqual([`${EXT_ORIGIN}onboarding.html#pair`]);
    expect(root.querySelector(".platforms")).toBeNull(); // nothing that needs the pairing
  });

  it("a stale token counts as not paired", async () => {
    const env = fakeEnv();
    env.daemon.token = "rotated";
    const root = await open(env);
    expect(root.querySelectorAll(".code-field input")).toHaveLength(6);
  });

  it("ready: no call in this tab, the record button explains why it is off", async () => {
    const env = fakeEnv();
    const root = await open(env);
    expect(hero(root).classList).toContain("tone-ready");
    expect(text(hero(root))).toContain("Ready");
    expect(mainButton(root)!.disabled).toBe(true);
    expect(text(hero(root))).toMatch(/Open a call in Google Meet, Telemost, Discord or Zoom to record it/);
  });

  it("the header shows the extension's own version, not the daemon's", async () => {
    const env = fakeEnv();
    const root = await open(env);
    expect(text(root.querySelector(".top")!)).toContain("v0.1.0");
    expect(text(root.querySelector(".top")!)).not.toContain("0.2.0");
  });

  it("ready on a call page: the record button is live", async () => {
    const env = fakeEnv();
    env.page = { platform: "meet", state: "idle" };
    const root = await open(env);
    expect(text(hero(root))).toContain("Ready");
    expect(mainButton(root)!.disabled).toBe(false);
    expect(mainButton(root)!.textContent).toContain("Record this call");
  });

  it("recording: live timer and the meeting title, a stop button", async () => {
    const env = fakeEnv();
    env.page = { platform: "meet", state: "recording", title: "Design review", startedAt: NOW - (12 * 60 + 34) * 1000 };
    const root = await open(env);
    expect(hero(root).classList).toContain("tone-rec");
    expect(text(hero(root))).toContain("Recording");
    expect(hero(root).querySelector(".timer")!.textContent).toBe("12:34");
    expect(text(hero(root))).toContain("Design review");
    expect(mainButton(root)!.textContent).toContain("Stop");
    await vi.advanceTimersByTimeAsync(1000);
    expect(hero(root).querySelector(".timer")!.textContent).toBe("12:35");
  });

  it("a timer past an hour shows hours", async () => {
    const env = fakeEnv();
    env.page = { platform: "meet", state: "recording", startedAt: NOW - (3600 + 5) * 1000 };
    const root = await open(env);
    expect(hero(root).querySelector(".timer")!.textContent).toBe("1:00:05");
  });

  it("waiting for consent", async () => {
    const env = fakeEnv();
    env.page = { platform: "meet", state: "consent" };
    const root = await open(env);
    expect(hero(root).classList).toContain("tone-consent");
    expect(text(hero(root))).toContain("Waiting for consent");
    expect(mainButton(root)!.disabled).toBe(false);
  });

  it.each([
    ["disabled", /switched off for Google Meet/],
    ["excluded", /exclude list/],
  ] as const)("a %s call page: record is off with the reason", async (state, reason) => {
    const env = fakeEnv();
    env.page = { platform: "meet", state };
    const root = await open(env);
    expect(mainButton(root)!.disabled).toBe(true);
    expect(text(hero(root))).toMatch(reason);
  });

  it("a dropped notice is shown with its code", async () => {
    const env = fakeEnv();
    env.page = { platform: "discord", state: "idle", notice: { kind: "discord_dropped", code: 4006, at: NOW - 1000 } };
    const root = await open(env);
    expect(text(root)).toContain("Discord disconnected this tab from the call (code 4006).");
    expect(text(root)).toContain("leave it there to record here.");
    expect(text(root)).not.toContain("{code}");
    const ru = fakeEnv({ lang: "ru" });
    ru.page = { platform: "discord", state: "idle", notice: { kind: "discord_dropped", code: 4006, at: NOW - 1000 } };
    popup?.destroy();
    const ruRoot = await open(ru);
    expect(text(ruRoot)).toContain("Discord отключил эту вкладку от звонка (код 4006).");
    expect(text(ruRoot)).toContain("выйдите там, чтобы записывать здесь.");
  });

  it("the zoom blocked notice is shown", async () => {
    const env = fakeEnv();
    env.page = { platform: "zoom", state: "idle", notice: { kind: "zoom_blocked", at: NOW - 1000 } };
    const root = await open(env);
    expect(text(root)).toContain("This Zoom meeting blocks recording tools in the browser, so pleed cannot record it.");
    const ru = fakeEnv({ lang: "ru" });
    ru.page = { platform: "zoom", state: "idle", notice: { kind: "zoom_blocked", at: NOW - 1000 } };
    popup?.destroy();
    expect(text(await open(ru))).toContain("Эта встреча Zoom запрещает инструменты записи в браузере, pleed не может её записать.");
  });

  it("no notice, no notice line", async () => {
    const env = fakeEnv();
    env.page = { platform: "meet", state: "idle" };
    const root = await open(env);
    expect(root.querySelector(".page-notice")).toBeNull();
  });

  it("an older extension build than the daemon's bundled one: a warning line with the fix", async () => {
    const env = fakeEnv();
    env.buildId = "chrome-000000000001";
    env.daemon.bundledBuilds = { chrome: "chrome-000000000002", firefox: "firefox-000000000003" };
    const root = await open(env);
    const note = root.querySelector(".build-stale");
    expect(note).not.toBeNull();
    expect(text(note!)).toMatch(/reload the extension/i);
    expect(text(note!)).toMatch(/call tab/i);
  });

  it("the same build, a daemon that reports no bundled builds, or an unbuilt popup: no warning", async () => {
    for (const [build, bundled] of [
      ["chrome-000000000002", { chrome: "chrome-000000000002" }],
      ["chrome-000000000001", undefined],
      ["dev", { chrome: "chrome-000000000002" }],
    ] as const) {
      popup?.destroy();
      const env = fakeEnv();
      env.buildId = build;
      env.daemon.bundledBuilds = bundled;
      const root = await open(env);
      expect(root.querySelector(".build-stale"), build).toBeNull();
    }
  });

  it("a newer extension than the daemon (updated by its store): update the program, not reload", async () => {
    for (const lang of ["en", "ru"] as const) {
      popup?.destroy();
      const env = fakeEnv({ lang });
      env.extensionVersion = "0.3.0";
      env.buildId = "firefox-000000000004";
      env.daemon.bundledBuilds = { firefox: "firefox-000000000002" };
      const root = await open(env);
      const note = text(root.querySelector(".build-stale")!);
      expect(note).toContain("uv tool upgrade pleed");
      expect(note).toContain("0.3.0");
      expect(note).toContain("0.2.0");
      expect(note).not.toMatch(/reload the extension|перезагрузите расширение/i);
    }
  });

  it("the build warning in Russian", async () => {
    const env = fakeEnv({ lang: "ru" });
    env.buildId = "firefox-000000000001";
    env.daemon.bundledBuilds = { firefox: "firefox-000000000002" };
    const root = await open(env);
    expect(text(root.querySelector(".build-stale")!)).toMatch(/перезагрузите расширение/i);
  });

  it("protocol mismatch names the side to update", async () => {
    const env = fakeEnv();
    env.daemon.protocol = 2;
    const root = await open(env);
    expect(hero(root).classList).toContain("tone-warn");
    expect(text(hero(root))).toMatch(/update the extension/i);
    expect(text(hero(root))).toContain("Daemon 0.2.0 · extension 0.1.0"); // both versions, labelled
  });

  it("protocol mismatch with a call waiting on the page: Record still shows, with the warning", async () => {
    const env = fakeEnv();
    env.daemon.protocol = 2;
    env.page = { platform: "meet", state: "consent" };
    const root = await open(env);
    expect(mainButton(root)!.disabled).toBe(false);
    expect(mainButton(root)!.textContent).toMatch(/record/i);
    expect(text(root.querySelector(".note.warn")!)).toMatch(/update the extension/i);
  });

  it("a token refused in the middle of a call: the recording and its Stop still show, with the code field", async () => {
    const env = fakeEnv();
    env.daemon.token = "rotated";
    env.page = { platform: "meet", state: "recording", title: "Design review", startedAt: NOW - 60_000 };
    const root = await open(env);
    expect(text(hero(root))).toContain("Recording");
    expect(mainButton(root)!.textContent).toContain("Stop");
    expect(root.querySelectorAll(".code-field input")).toHaveLength(6);
  });

  it("a failure inside the popup is shown, not swallowed (and the poll keeps going)", async () => {
    const env = fakeEnv();
    env.store.get = async () => {
      throw new Error("storage is unavailable");
    };
    const root = await open(env);
    expect(text(root.querySelector(".note.bad")!)).toContain("storage is unavailable");
    await vi.advanceTimersByTimeAsync(2000); // no unhandled rejection from the interval
    expect(root.querySelectorAll(".note.bad")).toHaveLength(1);
  });

  it("Settings that cannot be opened says why", async () => {
    const env = fakeEnv();
    const root = await open(env);
    env.daemon.uiTokenError = "boom";
    [...root.querySelectorAll<HTMLButtonElement>(".footer button")].find((b) => b.textContent?.includes("Settings"))!.click();
    await settle(vi);
    expect(env.opened).toEqual([]);
    expect(text(root.querySelector(".footer-error")!)).toMatch(/Could not open the settings: boom/);
  });

  it("keeps keyboard focus when only another part changes", async () => {
    const env = fakeEnv();
    env.daemon.sessions = [session({ state: "processing" })];
    const root = await open(env);
    const toggle = root.querySelector<HTMLInputElement>(".platforms input")!;
    toggle.focus();
    env.daemon.sessions = [session({ state: "done" })];
    await vi.advanceTimersByTimeAsync(2000);
    await settle(vi);
    expect(text(root.querySelector(".sessions")!)).toContain("done");
    expect(document.activeElement).toBe(toggle);
  });

  it("lost audio is shown as a warning", async () => {
    const env = fakeEnv();
    env.background = { lostAudio: true };
    const root = await open(env);
    expect(root.querySelector(".note.warn")).not.toBeNull();
  });

  it("camera and microphone switches: off at first, stored apart, there even with the daemon off", async () => {
    const env = fakeEnv({ paired: false });
    env.daemon.up = false;
    const root = await open(env);
    const [camera, mic] = [...root.querySelectorAll<HTMLInputElement>(".join-off input[type=checkbox]")];
    expect([camera!.checked, mic!.checked]).toEqual([false, false]);
    camera!.checked = true;
    camera!.dispatchEvent(new Event("change", { bubbles: true }));
    await settle(vi);
    expect(await loadJoinOff(env.store)).toEqual({ camera: true, mic: false });
    await popup!.refresh();
    expect(root.querySelector<HTMLInputElement>(".join-off input")!.checked).toBe(true);
  });

  it("platform toggles and the last 5 sessions with state chips", async () => {
    const env = fakeEnv();
    env.daemon.sessions = [
      session({ id: "a", title: "Weekly sync", state: "recording" }),
      session({ id: "b", title: "", meeting_code: "xyz-abcd-efg", state: "processing" }),
      session({ id: "c", state: "done" }),
      session({ id: "d", state: "failed" }),
      session({ id: "e", state: "queued", lost_audio: true }),
      session({ id: "f", state: "done" }),
    ];
    const root = await open(env);
    expect(env.daemon.called("GET", "/v1/sessions")[0]!.path).toBe("/v1/sessions?limit=5");
    const rows = root.querySelectorAll(".sessions li");
    expect(rows).toHaveLength(5);
    expect(text(rows[1]!)).toContain("xyz-abcd-efg");
    const chips = [...root.querySelectorAll(".sessions .chip")].map((c) => `${c.className}|${c.textContent}`);
    expect(chips).toEqual([
      "chip accent live|recording",
      "chip accent|transcribing",
      "chip good|done",
      "chip bad|failed",
      "chip outline|waiting for transcription",
      "chip warn|audio lost",
    ]);

    const toggle = root.querySelector<HTMLInputElement>(".platforms input[type=checkbox]")!;
    expect(toggle.checked).toBe(true);
    toggle.checked = false;
    toggle.dispatchEvent(new Event("change", { bubbles: true }));
    await settle(vi);
    const put = env.daemon.called("PUT", "/v1/settings")[0]!;
    expect(put.body).toEqual({ platforms: { meet: { enabled: false, start: "ask" } } }); // read-only keys left out
  });

  it("clicking a session opens the settings page at Sessions, with a short-lived page token", async () => {
    const env = fakeEnv();
    env.daemon.sessions = [session()];
    const root = await open(env);
    root.querySelector<HTMLButtonElement>(".sessions li button")!.click();
    await settle(vi);
    expect(env.opened).toEqual(["http://127.0.0.1:47811/ui/#token=ui-1h&section=sessions"]);
    expect(env.opened[0]).not.toContain("ext-token");
    expect(env.closed).toBe(1);
  });

  it("no sessions yet: an empty state that says what to do", async () => {
    const env = fakeEnv();
    const root = await open(env);
    expect(text(root.querySelector(".sessions")!)).toMatch(/No calls yet/);
  });

  it("footer: Settings opens the settings page, Help the guide", async () => {
    const env = fakeEnv();
    const root = await open(env);
    const footer = root.querySelector(".footer")!;
    const byText = (label: string) => [...footer.querySelectorAll<HTMLElement>("button, a")].find((b) => b.textContent?.includes(label))!;
    byText("Settings").click();
    await settle(vi);
    byText("Help").click();
    expect(env.opened).toEqual(["http://127.0.0.1:47811/ui/#token=ui-1h", `${EXT_ORIGIN}onboarding.html`]);
  });

  it("speaks Russian without the word «демон»", async () => {
    const env = fakeEnv({ lang: "ru" });
    env.daemon.up = false;
    const root = await open(env);
    expect(text(root)).toMatch(/фоновая программа pleed/i);
    expect(text(root)).not.toMatch(/демон/i);
  });

  it("re-renders when the state changes, without losing what is being typed", async () => {
    const env = fakeEnv({ paired: false });
    const root = await open(env);
    const first = root.querySelector<HTMLInputElement>(".code-field input")!;
    type(first, "4");
    await vi.advanceTimersByTimeAsync(2000); // a poll with nothing new
    expect(root.querySelector<HTMLInputElement>(".code-field input")).toBe(first);
    expect(first.value).toBe("4");
    env.daemon.up = false;
    await vi.advanceTimersByTimeAsync(2000);
    expect(text(hero(root))).toContain("Daemon offline");
  });
});

describe("code field accepts paste and auto-submits", () => {
  const make = () => {
    const done: string[] = [];
    const field = codeField({ label: "Pairing code", onComplete: (code) => done.push(code) });
    document.body.append(field.root);
    const inputs = [...field.root.querySelectorAll("input")];
    return { field, inputs, done };
  };

  it.each(["123 456", "123456", " 12-34-56 "])("a paste of %j fills every box and submits", (data) => {
    const { inputs, done, field } = make();
    inputs[0]!.focus();
    paste(inputs[0]!, data);
    expect(inputs.map((i) => i.value).join("")).toBe("123456");
    expect(field.value()).toBe("123456");
    expect(done).toEqual(["123456"]);
  });

  it("a paste with more digits takes the 3+3 group in it", () => {
    const { inputs, done } = make();
    paste(inputs[0]!, "pleed v0.1: your code is 482 913");
    expect(done).toEqual(["482913"]);
  });

  it("a paste with more digits and no clear code does not submit (a wrong try costs an attempt)", () => {
    const { inputs, done } = make();
    paste(inputs[0]!, "1234567");
    expect(done).toEqual([]);
    paste(inputs[0]!, "482 9137");
    expect(done).toEqual([]);
    expect(inputs.map((i) => i.value).join("")).toBe(""); // nothing an Enter could submit
    key(inputs[0]!, "Enter");
    expect(done).toEqual([]);
  });

  it("a paste of a few digits fills the first boxes and waits for the rest", () => {
    const { inputs, done } = make();
    paste(inputs[0]!, "12-3");
    expect(inputs.map((i) => i.value).join("")).toBe("123");
    expect(done).toEqual([]);
  });

  it("a paste into a later box still fills from the first", () => {
    const { inputs, done } = make();
    paste(inputs[3]!, "654321");
    expect(done).toEqual(["654321"]);
  });

  it("typing advances, Backspace on an empty box goes back, the sixth digit submits", () => {
    const { inputs, done } = make();
    inputs[0]!.focus();
    type(inputs[0]!, "1");
    expect(document.activeElement).toBe(inputs[1]);
    type(inputs[1]!, "x"); // not a digit: ignored, focus stays
    expect(inputs[1]!.value).toBe("");
    expect(document.activeElement).toBe(inputs[1]);
    key(inputs[1]!, "Backspace");
    expect(document.activeElement).toBe(inputs[0]);
    expect(inputs[0]!.value).toBe("");
    for (const [i, digit] of ["9", "8", "7", "6", "5"].entries()) type(inputs[i]!, digit);
    expect(done).toEqual([]);
    type(inputs[5]!, "4");
    expect(done).toEqual(["987654"]);
  });

  it("an autofill of several digits into one box spreads them", () => {
    const { inputs, done } = make();
    type(inputs[0]!, "123456");
    expect(done).toEqual(["123456"]);
  });

  it("each box is labelled for screen readers", () => {
    const { inputs } = make();
    expect(inputs[0]!.getAttribute("aria-label")).toBe("Pairing code, digit 1 of 6");
    expect(inputs[0]!.inputMode).toBe("numeric");
    expect(inputs[0]!.autocomplete).toBe("one-time-code");
  });

  it("in the popup: a pasted code pairs, saves the token and tells the background", async () => {
    const env = fakeEnv({ paired: false });
    const root = await open(env);
    paste(root.querySelector(".code-field input")!, "123 456");
    await settle(vi);
    expect(env.daemon.called("POST", "/v1/pair")[0]!.body).toEqual({ code: "123456" });
    expect((await loadAuth(env.store)).token).toBe("ext-token");
    expect(env.toBackground.map((m) => m.kind)).toContain("auth_changed");
    expect(text(hero(root))).toContain("Ready");
  });

  it.each([
    [false, /wrong or expired/],
    [true, /Too many wrong codes/],
  ])("in the popup: a refused code (locked %s) says why and clears the boxes", async (locked, message) => {
    const env = fakeEnv({ paired: false });
    env.daemon.locked = locked;
    const root = await open(env);
    paste(root.querySelector(".code-field input")!, "999999");
    await settle(vi);
    expect(text(root.querySelector(".code-error")!)).toMatch(message);
    expect([...root.querySelectorAll<HTMLInputElement>(".code-field input")].map((i) => i.value).join("")).toBe("");
  });
});

describe("record button sends record_start to the active tab", () => {
  it("record_start, then the popup asks the page again", async () => {
    const env = fakeEnv();
    env.page = { platform: "meet", state: "idle" };
    const root = await open(env);
    env.toTabs.length = 0;
    mainButton(root)!.click();
    await settle(vi);
    expect(env.toTabs[0]).toEqual({ tabId: 7, message: { kind: "record_start" } });
    env.page = { platform: "meet", state: "recording", startedAt: NOW };
    await vi.advanceTimersByTimeAsync(400);
    expect(text(hero(root))).toContain("Recording");
  });

  it("Stop sends record_stop", async () => {
    const env = fakeEnv();
    env.page = { platform: "meet", state: "recording", startedAt: NOW };
    const root = await open(env);
    env.toTabs.length = 0;
    mainButton(root)!.click();
    await settle(vi);
    expect(env.toTabs[0]).toEqual({ tabId: 7, message: { kind: "record_stop" } });
  });
});

describe("missing host permissions", () => {
  const TELEMOST = ["https://telemost.yandex.ru/*", "https://telemost.360.yandex.ru/*"];
  const DAEMON = "http://127.0.0.1:47811/*";
  const card = (root: HTMLElement) => root.querySelector<HTMLElement>(".perms-card");
  const allow = (root: HTMLElement) => root.querySelector<HTMLButtonElement>(".perms-allow")!;

  it("nothing missing: no card", async () => {
    const root = await open(fakeEnv());
    expect(card(root)).toBeNull();
    expect(text(root)).not.toMatch(/Allow pleed/);
  });

  it("something missing: a warning card at the top names the platforms and has an Allow button", async () => {
    const env = fakeEnv();
    env.background = { missingOrigins: [...TELEMOST, DAEMON, "https://discord.com/*", "https://ptb.discord.com/*"] };
    const root = await open(env);
    expect(card(root)).not.toBeNull();
    expect(root.children[1]).toBe(card(root)); // right under the title bar, above the hero
    expect(card(root)!.classList).toContain("warn");
    const body = text(card(root)!);
    expect(body).toContain("Allow pleed on call sites");
    expect(body).toContain("Yandex Telemost, the pleed app on this computer, Discord");
    expect(body).not.toContain("Google Meet");
    expect(text(allow(root))).toBe("Allow");
  });

  it("the card in Russian", async () => {
    const env = fakeEnv({ lang: "ru" });
    env.background = { missingOrigins: [...TELEMOST, DAEMON] };
    const root = await open(env);
    expect(text(card(root)!)).toContain("Разрешите pleed работать на сайтах звонков");
    expect(text(card(root)!)).toContain("Яндекс Телемост, приложение pleed на этом компьютере");
    expect(text(allow(root))).toBe("Разрешить");
  });

  it("Allow asks the browser for exactly the missing origins, then the card goes", async () => {
    const env = fakeEnv();
    env.background = { missingOrigins: [...TELEMOST] };
    const root = await open(env);
    allow(root).click(); // the request is made synchronously inside the click
    expect(env.permissionRequests).toEqual([TELEMOST]);
    env.background = { missingOrigins: [], reloadOrigins: [...TELEMOST] }; // the background sees the grant
    await settle(vi);
    expect(card(root)).toBeNull();
    expect(text(root.querySelector(".perms-granted")!)).toContain("Reload open call tabs to start recording");
  });

  it("the reload hint comes from the background: a popup opened after the prompt closed the first one shows it", async () => {
    const env = fakeEnv();
    env.background = { missingOrigins: [], reloadOrigins: [...TELEMOST] }; // nobody clicked in this popup
    const root = await open(env);
    expect(card(root)).toBeNull();
    expect(text(root.querySelector(".perms-granted")!)).toContain("Reload open call tabs to start recording");
  });

  it("no hint when nothing was granted", async () => {
    expect((await open(fakeEnv())).querySelector(".perms-granted")).toBeNull();
  });

  it("the hint in Russian", async () => {
    const env = fakeEnv({ lang: "ru" });
    env.background = { reloadOrigins: [...TELEMOST] };
    const root = await open(env);
    expect(text(root.querySelector(".perms-granted")!)).toContain("Перезагрузите открытые вкладки звонков, чтобы запись заработала");
  });

  it("Dismiss tells the background and the hint goes", async () => {
    const env = fakeEnv();
    env.background = { reloadOrigins: [...TELEMOST] };
    const root = await open(env);
    root.querySelector<HTMLButtonElement>(".perms-dismiss")!.click();
    await settle(vi);
    expect(env.toBackground.some((m) => m.kind === "dismiss_reload")).toBe(true);
    expect(root.querySelector(".perms-granted")).toBeNull();
  });

  it("a refusal keeps the card and no reload hint; the button works again", async () => {
    const env = fakeEnv();
    env.grantAnswer = false;
    env.background = { missingOrigins: [...TELEMOST] };
    const root = await open(env);
    allow(root).click();
    await settle(vi);
    expect(card(root)).not.toBeNull();
    expect(root.querySelector(".perms-granted")).toBeNull();
    expect(allow(root).disabled).toBe(false);
  });

  it("a browser error is shown in the card", async () => {
    const env = fakeEnv();
    env.requestPermissions = async () => Promise.reject(new Error("may only be called from a user input handler"));
    env.background = { missingOrigins: [...TELEMOST] };
    const root = await open(env);
    allow(root).click();
    await settle(vi);
    expect(text(card(root)!)).toContain("may only be called from a user input handler");
  });

  it("on a call site that is not allowed the record button says why instead of a silent grey", async () => {
    const env = fakeEnv();
    env.background = { missingOrigins: [...TELEMOST] };
    env.activeUrl = "https://telemost.yandex.ru/j/123";
    const root = await open(env);
    expect(mainButton(root)!.disabled).toBe(true);
    expect(text(hero(root))).toContain("pleed is not allowed on Yandex Telemost yet: press Allow above.");
    expect(text(hero(root))).not.toContain("Open a call in");
  });

  it("a tab whose URL the browser hides gets the general hint; a site that is allowed gets the usual text", async () => {
    const env = fakeEnv();
    env.background = { missingOrigins: [...TELEMOST] };
    env.activeUrl = undefined;
    expect(text(hero(await open(env)))).toContain("If this tab is a call, pleed may not be allowed on its site yet");
    popup?.destroy();
    const other = fakeEnv();
    other.background = { missingOrigins: [...TELEMOST] };
    other.activeUrl = "https://meet.google.com/abc-defg-hij"; // Meet is granted, only Telemost is missing
    expect(text(hero(await open(other)))).toContain("Open a call in Google Meet");
    popup?.destroy();
    const plain = fakeEnv();
    plain.background = { missingOrigins: [...TELEMOST] };
    plain.activeUrl = "https://example.com/"; // models a visible URL; a real Firefox hides it here (the general hint above)
    expect(text(hero(await open(plain)))).toContain("Open a call in Google Meet");
  });

  it("only the daemon origin missing: no hint on the record button, the card still says so", async () => {
    const env = fakeEnv();
    env.background = { missingOrigins: [DAEMON] };
    const root = await open(env);
    expect(text(hero(root))).toContain("Open a call in Google Meet");
    expect(text(card(root)!)).toContain("the pleed app on this computer");
  });

  it("a working call page keeps its own state even with something missing", async () => {
    const env = fakeEnv();
    env.background = { missingOrigins: [...TELEMOST] };
    env.page = { platform: "meet", state: "idle" };
    const root = await open(env);
    expect(mainButton(root)!.disabled).toBe(false);
    expect(card(root)).not.toBeNull();
  });
});

describe("sound that is not there", () => {
  const SID = "zoom-20261203T101530-k3x7";
  const recording = { platform: "zoom", state: "recording", session: SID, title: "", startedAt: NOW - 20_000 } as const;

  it("a started recording is «Waiting for sound» until the daemon has audio of this very session", async () => {
    const env = fakeEnv();
    env.page = { ...recording };
    env.background = { recording: true, audioSessions: ["zoom-20261203T101530-aaaa"] }; // another tab's
    const root = await open(env);
    expect(text(hero(root))).toContain("Waiting for sound");
    expect(text(hero(root))).toContain("has not received any sound");
    expect(root.querySelector(".rec-dot")).toBeNull();
    expect(mainButton(root)!.textContent).toMatch(/stop/i);
    env.background = { audioSessions: ["zoom-20261203T101530-aaaa", SID] };
    await vi.advanceTimersByTimeAsync(2100);
    await settle(vi);
    expect(text(hero(root))).toContain("Recording");
    expect(root.querySelector(".rec-dot")).not.toBeNull();
  });

  it("the daemon is down before any audio reached it: says where the sound is", async () => {
    const env = fakeEnv();
    env.daemon.up = false;
    env.page = { ...recording };
    expect(text(hero(await open(env)))).toContain("the sound is kept in the browser");
  });

  it("a call that cannot be heard: the reason instead of a button that does nothing", async () => {
    const env = fakeEnv({ lang: "ru" });
    env.page = { platform: "zoom", state: "idle", noSound: true };
    const root = await open(env);
    expect(text(hero(root))).toContain("Не могу записать");
    expect(text(hero(root))).toContain("Вы в созвоне Zoom, но pleed его не слышит");
    expect(mainButton(root)).toBeNull();
  });

  it("the sound lost during a recording: the recording stays, with the warning", async () => {
    const env = fakeEnv();
    env.page = { ...recording, noSound: true };
    env.background = { audioSessions: [SID] };
    const root = await open(env);
    expect(text(hero(root))).toContain("Recording");
    expect(text(root.querySelector(".no-sound")!)).toContain("pleed does not hear it");
  });

  it.each([
    ["the page has no session to record (it does not answer)", undefined, "pleed does not hear a call in this tab"],
    ["the page says why", { ok: false, reason: "no_call" }, "pleed does not hear a call in this tab"],
    ["it was declined", { ok: false, reason: "closed" }, "was declined or stopped"],
    ["no sound", { ok: false, reason: "no_sound" }, "pleed does not hear it"],
  ])("Record never does nothing in silence: %s", async (_name, reply, words) => {
    const env = fakeEnv();
    env.page = { platform: "zoom", state: "idle" };
    const send = env.sendToTab;
    env.sendToTab = async <T,>(tabId: number, message: ToPage) => (message.kind === "record_start" ? (reply as T | undefined) : send<T>(tabId, message));
    const root = await open(env);
    mainButton(root)!.click();
    await vi.advanceTimersByTimeAsync(2100);
    await settle(vi);
    expect(text(root.querySelector(".record-refused")!)).toContain(words);
    expect(mainButton(root)!.disabled).toBe(false); // it can be tried again
    env.page = { ...recording };
    await vi.advanceTimersByTimeAsync(2100);
    await settle(vi);
    expect(root.querySelector(".record-refused")).toBeNull();
  });

  it("a press that worked leaves no note", async () => {
    const env = fakeEnv();
    env.page = { platform: "zoom", state: "idle" };
    const root = await open(env);
    mainButton(root)!.click();
    await vi.advanceTimersByTimeAsync(2100);
    await settle(vi);
    expect(root.querySelector(".record-refused")).toBeNull();
  });
});
