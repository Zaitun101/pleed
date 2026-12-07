// @vitest-environment jsdom
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { openOnboardingOnInstall, ONBOARDING_PAGE } from "../src/background/welcome";
import { mountOnboarding, type Onboarding } from "../src/onboarding/onboarding";
import { installCommand, INSTALL_SOURCE } from "../src/shared/install";
import { strings as onboardingStrings } from "../src/onboarding/i18n";
import { strings as popupStrings } from "../src/popup/i18n";
import { TAB_PAGE_SENDER, fakeEnv, paste, settle, text, type FakeEnv } from "./ui-helpers";

let page: Onboarding | null = null;

beforeEach(() => {
  vi.useFakeTimers({ now: Date.UTC(2026, 11, 4, 9, 0, 0) });
  document.body.replaceChildren();
  setVisibility("visible");
});
afterEach(() => {
  page?.destroy();
  page = null;
  vi.useRealTimers();
});

function setVisibility(state: DocumentVisibilityState): void {
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => state });
  document.dispatchEvent(new Event("visibilitychange"));
}

async function open(env: FakeEnv): Promise<HTMLElement> {
  env.sender = TAB_PAGE_SENDER; // opened with tabs.create: the browser gives it a `tab`
  const root = document.createElement("div");
  document.body.append(root);
  page = mountOnboarding(root, env);
  await settle(vi);
  return root;
}

const step = (root: HTMLElement, id: string) => root.querySelector<HTMLElement>(`[data-step="${id}"]`)!;
const stateOf = (root: HTMLElement, id: string) => step(root, id).dataset.state;

describe("onboarding live checks update", () => {
  it("walks from nothing to done as the checks pass, polling every 2 s", async () => {
    const env = fakeEnv({ paired: false });
    env.daemon.up = false;
    const root = await open(env);
    expect(stateOf(root, "daemon")).toBe("fail");
    expect(stateOf(root, "pair")).toBe("locked");
    expect(stateOf(root, "test")).toBe("locked");
    expect(root.querySelector(".done")).toBeNull();

    env.daemon.up = true;
    await vi.advanceTimersByTimeAsync(1999);
    expect(stateOf(root, "daemon")).toBe("fail");
    await vi.advanceTimersByTimeAsync(1);
    await settle(vi);
    expect(stateOf(root, "daemon")).toBe("ok");
    expect(text(step(root, "daemon"))).toContain("pleed 0.2.0 is running");
    expect(stateOf(root, "pair")).toBe("current");

    paste(step(root, "pair").querySelector(".code-field input")!, "123456");
    await settle(vi);
    expect(stateOf(root, "pair")).toBe("ok");
    expect(step(root, "pair").querySelector("details")!.closest("[hidden]")).not.toBeNull();
    expect(stateOf(root, "test")).toBe("current");
    expect(env.toBackground.map((m) => m.kind)).toContain("auth_changed"); // accepted from a page in a tab

    step(root, "test").querySelector<HTMLButtonElement>("button.btn-primary")!.click();
    expect(env.opened).toEqual(["https://meet.new"]);
    env.background = { recording: true };
    await vi.advanceTimersByTimeAsync(2000);
    await settle(vi);
    expect(stateOf(root, "test")).toBe("ok");
    expect(root.querySelector(".done")).not.toBeNull();

    env.background = { recording: false }; // the test call ended: still done
    await vi.advanceTimersByTimeAsync(2000);
    await settle(vi);
    expect(stateOf(root, "test")).toBe("ok");
  });

  it("the test step completes only through the background's answer to get_status", async () => {
    const env = fakeEnv();
    env.background = { recording: true };
    const root = await open(env);
    expect(env.toBackground.map((m) => m.kind)).toContain("get_status");
    expect(stateOf(root, "test")).toBe("ok");
  });

  it("a failure is shown on the page, not swallowed, and polling goes on", async () => {
    const env = fakeEnv();
    env.store.get = async () => {
      throw new Error("storage is unavailable");
    };
    const root = await open(env);
    expect(text(root.querySelector(".ob-error")!)).toContain("storage is unavailable");
    await vi.advanceTimersByTimeAsync(2000);
    expect(root.querySelectorAll(".ob-error")).toHaveLength(1);
  });

  it("Open settings that fails says why", async () => {
    const env = fakeEnv();
    env.background = { recording: true };
    const root = await open(env);
    env.daemon.uiTokenError = "boom";
    root.querySelector<HTMLButtonElement>(".done button")!.click();
    await settle(vi);
    expect(env.opened).toEqual([]);
    expect(text(root.querySelector(".done")!)).toMatch(/Could not open the settings: boom/);
  });

  it("an already paired browser starts at the test step", async () => {
    const env = fakeEnv();
    const root = await open(env);
    expect(stateOf(root, "daemon")).toBe("ok");
    expect(stateOf(root, "pair")).toBe("ok");
    expect(stateOf(root, "test")).toBe("current");
  });

  it("polls only while the page is visible", async () => {
    const env = fakeEnv();
    await open(env);
    const healthCalls = () => env.daemon.called("GET", "/v1/health").length;
    const before = healthCalls();
    setVisibility("hidden");
    await vi.advanceTimersByTimeAsync(10_000);
    expect(healthCalls()).toBe(before);
    setVisibility("visible");
    await settle(vi);
    expect(healthCalls()).toBe(before + 1); // checks at once on return
    await vi.advanceTimersByTimeAsync(2000);
    expect(healthCalls()).toBe(before + 2);
  });

  it("a daemon that goes away turns the first step back to ✗", async () => {
    const env = fakeEnv();
    const root = await open(env);
    env.daemon.up = false;
    await vi.advanceTimersByTimeAsync(2000);
    await settle(vi);
    expect(stateOf(root, "daemon")).toBe("fail");
  });

  it("shows the install command for this computer, with a copy button, and switches OS", async () => {
    const env = fakeEnv({ paired: false });
    env.daemon.up = false;
    env.platform = { os: "mac", arch: "arm" };
    const root = await open(env);
    const help = step(root, "pair").querySelector("details")!;
    expect(help.open).toBe(false);
    expect(help.closest("[hidden]")).toBeNull();
    help.querySelector("summary")!.click();
    expect(help.open).toBe(true);
    const commands = () => [...help.querySelectorAll(".cmd code")].map((c) => c.textContent);
    expect(commands()).toEqual([installCommand("mac", "arm"), "pleed setup --no-extension"]);
    help.querySelector<HTMLButtonElement>(".cmd button")!.click();
    await settle(vi);
    expect(env.copied).toEqual([installCommand("mac", "arm")]);

    const win = help.querySelector<HTMLInputElement>('input[value="win"]')!;
    win.click();
    expect(commands()).toEqual([installCommand("win", "x86-64"), "pleed setup --no-extension"]);
    expect(help.querySelector('a[href$="/docs/install-windows.md"]')).not.toBeNull();
    env.daemon.up = true;
    await page!.check();
    expect(help.open).toBe(true);
    expect(help.closest("[hidden]")).toBeNull();
    expect(text(step(root, "pair"))).toContain("pleed pair");
  });

  it("on a system pleed does not run on, says which systems it supports", async () => {
    const env = fakeEnv();
    env.daemon.up = false;
    env.platform = { os: "linux", arch: "x86-64" };
    const root = await open(env);
    const daemon = step(root, "daemon");
    expect(text(daemon)).toMatch(/macOS and Windows/);
    expect(root.querySelector<HTMLInputElement>('input[value="mac"]')!.checked).toBe(true);
  });

  it("speaks Russian without the word «демон»", async () => {
    const env = fakeEnv({ lang: "ru", paired: false });
    env.daemon.up = false;
    const root = await open(env);
    expect(text(root)).toMatch(/Добро пожаловать/);
    expect(text(root)).not.toMatch(/демон/i);
  });
});

describe("install command", () => {
  it("one constant source; mlx on Apple silicon, faster-whisper elsewhere, openai always (as the README)", () => {
    expect(INSTALL_SOURCE).toBe("git+https://github.com/Zaitun101/pleed#subdirectory=daemon");
    expect(installCommand("mac", "arm")).toBe(`uv tool install "pleed[mlx,openai] @ ${INSTALL_SOURCE}"`);
    expect(installCommand("mac", "arm64")).toBe(installCommand("mac", "arm"));
    expect(installCommand("mac", "x86-64")).toBe(`uv tool install "pleed[faster,openai] @ ${INSTALL_SOURCE}"`);
    // Windows: Python 3.12, as docs/install-windows.md says.
    expect(installCommand("win", "x86-64")).toBe(`uv tool install --python 3.12 "pleed[faster,openai] @ ${INSTALL_SOURCE}"`);
  });

  it("is the command the README tells people to run, and the extras exist in the daemon package", () => {
    const repo = join(dirname(fileURLToPath(import.meta.url)), "..", "..");
    for (const doc of ["README.md", "README.ru.md", "docs/install-macos.md", "docs/install-macos.ru.md"]) {
      expect(readFileSync(join(repo, doc), "utf8"), doc).toContain(installCommand("mac", "arm"));
    }
    for (const doc of ["docs/install-windows.md", "docs/install-windows.ru.md"]) {
      expect(readFileSync(join(repo, doc), "utf8"), doc).toContain(installCommand("win", "x86-64"));
    }
    const pyproject = readFileSync(join(repo, "daemon", "pyproject.toml"), "utf8");
    for (const extra of ["mlx", "faster", "openai"]) expect(pyproject).toMatch(new RegExp(`^${extra}\\s*=`, "m"));
  });
});

describe("opened on install", () => {
  it("opens the onboarding page on install only, not on update", () => {
    const opened: string[] = [];
    openOnboardingOnInstall({ reason: "install" }, (path) => opened.push(path));
    openOnboardingOnInstall({ reason: "update" }, (path) => opened.push(path));
    openOnboardingOnInstall({ reason: "chrome_update" }, (path) => opened.push(path));
    expect(opened).toEqual([ONBOARDING_PAGE]);
    expect(ONBOARDING_PAGE).toBe("onboarding.html");
  });
});

describe("strings", () => {
  it.each([
    ["popup", popupStrings],
    ["onboarding", onboardingStrings],
  ] as const)("%s: every key in both languages, and the Russian UI never says «демон»", (_name, table) => {
    expect(Object.keys(table.ru).sort()).toEqual(Object.keys(table.en).sort());
    for (const [key, value] of Object.entries(table.ru)) expect(value, key).not.toMatch(/демон/i);
  });

  it("the test-call hint names every platform with an adapter", () => {
    for (const name of ["Google Meet", "Telemost", "Discord", "Zoom"]) expect(onboardingStrings.en.test_any).toContain(name);
    for (const name of ["Google Meet", "Телемост", "Discord", "Zoom"]) expect(onboardingStrings.ru.test_any).toContain(name);
  });
});
