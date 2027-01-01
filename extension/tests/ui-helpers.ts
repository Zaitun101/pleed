/** Fakes for the popup and onboarding tests: a daemon behind `fetch`, the browser behind `UiEnv`. */

import type { SessionSummary } from "../src/background/api";
import { saveToken } from "../src/background/settings";
import { isAllowedSender, type MessageSender, type PageStatus, type StatusReply, type ToBackground, type ToPage } from "../src/shared/messages";
import type { UiEnv } from "../src/ui/env";
import { memoryStore } from "./helpers";

export const EXT_ID = "abcdefghijklmnopabcdefghijklmnop";
export const EXT_ORIGIN = `chrome-extension://${EXT_ID}/`;
/** How the browser describes the popup and an extension page opened in a tab (it has a `tab`). */
export const POPUP_SENDER: MessageSender = { id: EXT_ID, url: `${EXT_ORIGIN}popup.html` };
export const TAB_PAGE_SENDER: MessageSender = { id: EXT_ID, tab: { id: 12 }, url: `${EXT_ORIGIN}onboarding.html` };

export interface Call {
  method: string;
  path: string;
  body?: unknown;
  auth?: string;
}

/** A daemon that answers like the real one; flip its fields to change what it says. */
export class FakeDaemon {
  up = true;
  /** Not the extension's version (0.1.0): the popup must not mix them up. */
  version = "0.2.0";
  protocol = 1;
  /** The extension token the daemon accepts. */
  token = "ext-token";
  pairCode = "123456";
  locked = false;
  /** Set: `POST /v1/ui-token` fails with HTTP 500 and this error. */
  uiTokenError: string | null = null;
  platforms: Record<string, { enabled: boolean; start: string }> = { meet: { enabled: true, start: "ask" } };
  sessions: SessionSummary[] = [];
  /** `bundled_builds` of the extension config (undefined: a daemon that predates build ids). */
  bundledBuilds: Record<string, string> | undefined = undefined;
  calls: Call[] = [];

  fetch = async (input: string, init: RequestInit = {}): Promise<Response> => {
    const url = new URL(input);
    const method = init.method ?? "GET";
    const headers = (init.headers ?? {}) as Record<string, string>;
    const body = typeof init.body === "string" ? JSON.parse(init.body) : undefined;
    this.calls.push({ method, path: url.pathname + url.search, body, auth: headers.Authorization });
    if (!this.up) throw new TypeError("Failed to fetch");
    const json = (status: number, data: unknown) =>
      new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json" } });
    const authorized = headers.Authorization === `Bearer ${this.token}`;
    const route = `${method} ${url.pathname}`;
    if (route === "GET /v1/health") return json(200, { ok: true, version: this.version, protocol: this.protocol });
    if (route === "POST /v1/pair") {
      if (this.locked) return json(429, { error: "too_many_attempts" });
      if (body?.code !== this.pairCode) return json(400, { error: "invalid_code" });
      return json(200, { token: this.token });
    }
    if (!authorized) return json(401, { error: "unauthorized" });
    if (route === "GET /v1/extension-config") {
      return json(200, { protocol: 1, platforms: this.platforms, exclude: [], ...(this.bundledBuilds ? { bundled_builds: this.bundledBuilds } : {}) });
    }
    if (route === "GET /v1/settings") return json(200, { settings: { platforms: this.platforms, hooks: {} }, schema: {}, readonly: ["hooks"] });
    if (route === "PUT /v1/settings") {
      this.platforms = body.platforms;
      return json(200, body);
    }
    if (route === "GET /v1/sessions") return json(200, this.sessions.slice(0, Number(url.searchParams.get("limit") ?? 50)));
    if (route === "POST /v1/ui-token") return this.uiTokenError ? json(500, { error: this.uiTokenError }) : json(200, { token: "ui-1h", expires_in: 3600 });
    return json(404, { error: "not_found" });
  };

  called(method: string, path: string): Call[] {
    return this.calls.filter((c) => c.method === method && c.path.startsWith(path));
  }
}

export interface FakeEnv extends UiEnv {
  daemon: FakeDaemon;
  store: ReturnType<typeof memoryStore>;
  /** What the active tab's call page answers to `page_status` (null: no call page in the tab). */
  page: PageStatus | null;
  activeTab: number | undefined;
  /** The active tab's URL as the browser reveals it (undefined: hidden, as without host permission). */
  activeUrl: string | undefined;
  /** What `permissions.request` is asked for (each call), and whether the user says yes. */
  permissionRequests: string[][];
  grantAnswer: boolean;
  background: Partial<StatusReply>;
  /** Who the page is to the background: checked with the real `isAllowedSender`, as index.ts does. */
  sender: MessageSender;
  /** Messages the background accepted. */
  toBackground: ToBackground[];
  toTabs: { tabId: number; message: ToPage }[];
  opened: string[];
  copied: string[];
  closed: number;
  platform: { os: string; arch: string };
}

export function fakeEnv(options: { lang?: "en" | "ru"; paired?: boolean; sender?: MessageSender } = {}): FakeEnv {
  const daemon = new FakeDaemon();
  const store = memoryStore();
  if (options.paired !== false) void saveToken(store, daemon.token);
  const env: FakeEnv = {
    lang: options.lang ?? "en",
    extensionVersion: "0.1.0",
    buildId: "dev",
    sender: options.sender ?? POPUP_SENDER,
    daemon,
    store,
    fetch: daemon.fetch,
    page: null,
    activeTab: 7,
    activeUrl: undefined,
    permissionRequests: [],
    grantAnswer: true,
    background: {},
    toBackground: [],
    toTabs: [],
    opened: [],
    copied: [],
    closed: 0,
    platform: { os: "mac", arch: "arm" },
    async send<T>(message: ToBackground): Promise<T> {
      // The background's listener returns false for a refused sender: the browser then rejects.
      if (!isAllowedSender(message, env.sender, EXT_ID, EXT_ORIGIN)) throw new Error("Could not establish connection. Receiving end does not exist.");
      env.toBackground.push(message);
      if (message.kind === "get_status") {
        return { daemon: { kind: "ok" }, paired: true, lostAudio: false, recording: false, audioSessions: [], pendingBytes: 0, pendingItems: 0, droppedItems: 0, unknownSessionItems: 0, missingOrigins: [], reloadOrigins: [], ...env.background } as T;
      }
      if (message.kind === "dismiss_reload") env.background = { ...env.background, reloadOrigins: [] };
      return { ok: true } as T;
    },
    async activeTabId() {
      return env.activeTab;
    },
    async activeTabUrl() {
      return env.activeUrl;
    },
    async requestPermissions(origins: string[]) {
      env.permissionRequests.push(origins);
      return env.grantAnswer;
    },
    async sendToTab<T>(tabId: number, message: ToPage): Promise<T | undefined> {
      env.toTabs.push({ tabId, message });
      if (message.kind === "page_status") return (env.page ?? undefined) as T | undefined;
      return { ok: true } as T;
    },
    openTab(url: string) {
      env.opened.push(url);
    },
    extensionUrl(path: string) {
      return `${EXT_ORIGIN}${path}`;
    },
    async platformInfo() {
      return env.platform;
    },
    async copy(text: string) {
      env.copied.push(text);
    },
    closeWindow() {
      env.closed++;
    },
  };
  return env;
}

export const session = (over: Partial<SessionSummary> = {}): SessionSummary => ({
  id: "meet-20261203T101530-k3x7",
  platform: "meet",
  meeting_code: "abc-defg-hij",
  title: "Weekly sync",
  state: "done",
  created_at: Date.UTC(2026, 11, 3, 10, 15),
  ...over,
});

/** Lets every pending promise and the fake fetches settle (fake timers keep running at 0 ms). */
export async function settle(vi: { advanceTimersByTimeAsync(ms: number): Promise<unknown> }): Promise<void> {
  for (let i = 0; i < 5; i++) await vi.advanceTimersByTimeAsync(0);
}

export const text = (root: ParentNode): string => (root as HTMLElement).textContent?.replace(/\s+/g, " ") ?? "";

export function paste(target: HTMLElement, data: string): void {
  const event = new Event("paste", { bubbles: true, cancelable: true }) as Event & { clipboardData: unknown };
  event.clipboardData = { getData: () => data };
  target.dispatchEvent(event);
}
