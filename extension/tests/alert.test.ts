// @vitest-environment jsdom
import { beforeEach, describe, expect, it } from "vitest";
import { showNoSoundAlert } from "../src/content/alert";

beforeEach(() => document.body.replaceChildren());

const show = (language = "en-US", platform = "zoom", below?: HTMLElement) => showNoSoundAlert({ doc: document, language, platform, below });
const box = (root: ShadowRoot) => root.querySelector<HTMLElement>("[role=alert]")!;

describe("the «cannot record» warning", () => {
  it("says so loudly in the page's language, with what to do", () => {
    expect(box(show().root).textContent).toMatch(/Cannot record.*You are in a call in Zoom.*Reload the tab/);
    const ru = box(show("ru-RU", "telemost").root).textContent!;
    expect(ru).toMatch(/Не могу записать/);
    expect(ru).toContain("Вы в созвоне в Телемосте");
  });

  it("the page cannot reach into it, and it never takes the focus", () => {
    const input = document.createElement("input");
    document.body.append(input);
    input.focus();
    const alert = show();
    expect(alert.host.shadowRoot).toBeNull();
    expect(document.activeElement).toBe(input);
    expect(alert.root.querySelector("style")).toBeNull(); // the page's CSP would block it
  });

  it("its button and close() remove it", () => {
    const first = show();
    first.root.querySelector("button")!.click();
    expect(first.host.isConnected).toBe(false);
    const second = show();
    second.close();
    second.close();
    expect(second.host.isConnected).toBe(false);
  });

  it("goes under a consent banner that is already there", () => {
    const banner = document.createElement("div");
    banner.getBoundingClientRect = () => ({ bottom: 90.4 }) as DOMRect;
    const own = show().host.style.top;
    expect(show("en", "zoom", banner).host.style.top).toBe(own); // gone from the page already
    document.body.append(banner);
    expect(show("en", "zoom", banner).host.style.top).toBe("102px");
  });
});
