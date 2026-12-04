import { describe, expect, it, vi } from "vitest";
import {
  DaemonClient,
  DaemonError,
  stateFromError,
  stateFromHealth,
  type FetchLike,
} from "../src/background/api";

const BASE = "http://127.0.0.1:47811";

function reply(status: number, body?: unknown): Response {
  return new Response(body === undefined ? null : JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function client(handler: (url: string, init: RequestInit) => Response | Promise<Response>, token: string | null = "tok") {
  const fetchMock = vi.fn(async (url: string | URL | Request, init?: RequestInit) => handler(String(url), init ?? {}));
  return { api: new DaemonClient(BASE, token, fetchMock as unknown as FetchLike), fetchMock };
}

describe("DaemonClient requests", () => {
  it("health needs no token", async () => {
    const { api, fetchMock } = client(() => reply(200, { ok: true, version: "0.1.0", protocol: 1 }), null);
    await expect(api.health()).resolves.toEqual({ ok: true, version: "0.1.0", protocol: 1 });
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe(`${BASE}/v1/health`);
    expect(new Headers(init?.headers).has("Authorization")).toBe(false);
  });

  it("the settings page URL carries a short-lived page token, never the extension's own", async () => {
    const { api, fetchMock } = client(() => reply(200, { token: "page-token", expires_in: 3600 }), "extension-token");
    const url = await api.settingsPageUrl();
    expect(url).toBe(`${BASE}/ui/#token=page-token`);
    expect(url).not.toContain("extension-token");
    const [called, init] = fetchMock.mock.calls[0]!;
    expect(called).toBe(`${BASE}/v1/ui-token`);
    expect(init?.method).toBe("POST");
    expect(new Headers(init?.headers).get("Authorization")).toBe("Bearer extension-token");
  });

  it("pair posts the code and returns the token", async () => {
    const { api, fetchMock } = client(() => reply(200, { token: "secret" }), null);
    await expect(api.pair("123456")).resolves.toBe("secret");
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe(`${BASE}/v1/pair`);
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual({ code: "123456" });
  });

  it("sends the bearer token on authenticated routes", async () => {
    const { api, fetchMock } = client(() =>
      reply(200, { protocol: 1, platforms: { meet: { enabled: true, start: "ask" } }, exclude: ["secret"] }),
    );
    const config = await api.extensionConfig();
    expect(config.exclude).toEqual(["secret"]);
    expect(new Headers(fetchMock.mock.calls[0]![1]?.headers).get("Authorization")).toBe("Bearer tok");
  });

  it("the config request names this build and browser when the client has an identity (additive query)", async () => {
    const fetchMock = vi.fn(async () => reply(200, { protocol: 1, platforms: {}, exclude: [], bundled_builds: { chrome: "chrome-0123456789ab" } }));
    const api = new DaemonClient(BASE, "tok", fetchMock as unknown as FetchLike, { build: "chrome-0123456789ab", browser: "chrome/120" });
    const config = await api.extensionConfig();
    expect(config.bundled_builds).toEqual({ chrome: "chrome-0123456789ab" });
    expect(String((fetchMock.mock.calls[0] as unknown[])[0])).toBe(`${BASE}/v1/extension-config?build=chrome-0123456789ab&browser=chrome%2F120&recording_chooser=1`);
  });

  it("an unbuilt client advertises the chooser without a build id", async () => {
    const { api, fetchMock } = client(() => reply(200, { protocol: 1, platforms: {}, exclude: [] }));
    await api.extensionConfig();
    expect(fetchMock.mock.calls[0]![0]).toBe(`${BASE}/v1/extension-config?recording_chooser=1`);
  });

  it("posts events as a JSON array with a retry-safe batch id", async () => {
    const { api, fetchMock } = client(() => reply(200, { ok: true, accepted: 1 }));
    const events = [{ type: "title", t: 1, title: "x" }];
    await expect(api.postEvents("meet-20261203T101530-k3x7", events, "meet-20261203T101530-k3x7.7")).resolves.toBe(
      "stored",
    );
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe(`${BASE}/v1/sessions/meet-20261203T101530-k3x7/events?batch=meet-20261203T101530-k3x7.7`);
    expect(JSON.parse(String(init?.body))).toEqual(events);
  });

  it("puts a chunk with seq in the path and t in the query", async () => {
    const { api, fetchMock } = client(() => reply(200, { duplicate: false }));
    await expect(api.putChunk("meet-20261203T101530-k3x7", "s1", 4, 1796292933100, new Uint8Array([1, 2, 3]))).resolves.toBe(
      "stored",
    );
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe(`${BASE}/v1/sessions/meet-20261203T101530-k3x7/streams/s1/chunks/4?t=1796292933100`);
    expect(init?.method).toBe("PUT");
    expect(new Headers(init?.headers).get("Content-Type")).toBe("audio/webm");
  });

  it("a trailing slash in the base URL is harmless", async () => {
    const fetchMock = vi.fn(async (_url: string) => reply(200, { ok: true, version: "x", protocol: 1 }));
    const api = new DaemonClient(`${BASE}/`, null, fetchMock as unknown as FetchLike);
    await api.health();
    expect(fetchMock.mock.calls[0]![0]).toBe(`${BASE}/v1/health`);
  });
});

describe("duplicate counts as success", () => {
  it("200 {duplicate: true} resolves as duplicate", async () => {
    const { api } = client(() => reply(200, { duplicate: true }));
    await expect(api.putChunk("meet-20261203T101530-k3x7", "s1", 0, 1, new Uint8Array(1))).resolves.toBe("duplicate");
  });

  it("409 unknown_session resolves (nothing more can be done for that session)", async () => {
    const { api } = client(() => reply(409, { error: "unknown_session" }));
    await expect(api.putChunk("meet-20261203T101530-k3x7", "s1", 0, 1, new Uint8Array(1))).resolves.toBe(
      "unknown_session",
    );
    await expect(api.postEvents("meet-20261203T101530-k3x7", [])).resolves.toBe("unknown_session");
  });
});

describe("failures", () => {
  it("401 sets unpaired", async () => {
    const { api } = client(() => reply(401, { error: "unauthorized" }));
    const error = await api.extensionConfig().catch((e: unknown) => e);
    expect(error).toBeInstanceOf(DaemonError);
    expect((error as DaemonError).kind).toBe("unauthorized");
    expect(stateFromError(error)).toEqual({ kind: "unpaired" });
  });

  it("a missing token is unpaired without asking the daemon", async () => {
    const { api, fetchMock } = client(() => reply(200, {}), null);
    const error = await api.extensionConfig().catch((e: unknown) => e);
    expect(stateFromError(error)).toEqual({ kind: "unpaired" });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("a network error is unreachable", async () => {
    const { api } = client(() => {
      throw new TypeError("Failed to fetch");
    });
    const error = await api.health().catch((e: unknown) => e);
    expect(stateFromError(error)).toEqual({ kind: "unreachable" });
  });

  it("426 carries which side has to update", async () => {
    const { api } = client(() => reply(426, { error: "protocol", daemon: 1, update: "extension" }));
    const error = await api.postEvents("meet-20261203T101530-k3x7", []).catch((e: unknown) => e);
    expect(stateFromError(error)).toEqual({ kind: "protocol", update: "extension", daemon: 1 });
    const other = client(() => reply(426, { error: "protocol", daemon: 1, update: "daemon" }));
    expect(stateFromError(await other.api.postEvents("meet-20261203T101530-k3x7", []).catch((e: unknown) => e))).toEqual({
      kind: "protocol",
      update: "daemon",
      daemon: 1,
    });
  });

  it("403 is forbidden, 429 locked, 400 rejected, 500 a server error", async () => {
    const kinds: Record<number, string> = { 403: "forbidden", 429: "locked", 400: "rejected", 413: "rejected", 500: "server" };
    for (const [status, kind] of Object.entries(kinds)) {
      const { api } = client(() => reply(Number(status), { error: "x" }));
      const error = await api.extensionConfig().catch((e: unknown) => e);
      expect((error as DaemonError).kind, status).toBe(kind);
    }
  });

  it("an error that is not a DaemonError is unreachable, never a crash", () => {
    expect(stateFromError(new Error("boom"))).toEqual({ kind: "unreachable" });
  });
});

describe("stateFromHealth", () => {
  it("same protocol is ok", () => {
    expect(stateFromHealth({ ok: true, version: "0.1.0", protocol: 1 }, 1)).toEqual({ kind: "ok", version: "0.1.0" });
  });

  it("a newer daemon means update the extension, an older one update the daemon", () => {
    expect(stateFromHealth({ ok: true, version: "9", protocol: 2 }, 1)).toEqual({
      kind: "protocol",
      update: "extension",
      daemon: 2,
    });
    expect(stateFromHealth({ ok: true, version: "0", protocol: 0 }, 1)).toEqual({
      kind: "protocol",
      update: "daemon",
      daemon: 0,
    });
  });
});
