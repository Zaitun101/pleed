/** Client of the local daemon (docs/protocol.md) and the connection state derived from its answers. */

import { PROTOCOL_VERSION, type ProtocolEvent } from "../shared/protocol";
import { BUILD_ID, DEV_BUILD } from "../shared/build";
import { browserOf } from "../shared/browser";
import type { GuestStatus, ManagedRecorder, PlatformRecording } from "../shared/recording-choice";

export type FetchLike = (input: string, init?: RequestInit) => Promise<Response>;

export interface Health {
  ok: boolean;
  version: string;
  protocol: number;
}

export interface ExtensionConfig {
  protocol: number;
  platforms: Record<string, PlatformRecording>;
  recorder?: ManagedRecorder;
  /** The page core records no meeting whose title or code contains one of these (case-insensitive). */
  exclude: string[];
  /** The build id the daemon carries per target (`chrome`, `firefox`); absent from a daemon that predates build ids. */
  bundled_builds?: Record<string, string>;
}

/** Who asks: this extension's build id and browser, sent with the config request so the daemon can tell a
 *  browser that still runs an older build (`pleed doctor`). */
export interface ClientIdentity {
  build: string;
  browser: string;
}

/** This build's identity; null for an unbuilt (`dev`) extension, which sends nothing. */
export function ownIdentity(): ClientIdentity | null {
  if (BUILD_ID === DEV_BUILD) return null;
  const agent = (globalThis as { navigator?: { userAgent?: unknown } }).navigator?.userAgent;
  return { build: BUILD_ID, browser: browserOf(typeof agent === "string" ? agent : "") };
}

/** One row of `GET /v1/sessions` (the daemon's `SessionInfo`; unknown fields are kept). */
export interface SessionSummary {
  id: string;
  platform: string;
  meeting_code: string;
  title: string;
  state: string;
  incomplete?: boolean;
  lost_audio?: boolean;
  created_at: number;
  [field: string]: unknown;
}

export interface SettingsReply {
  settings: Record<string, unknown>;
  schema: unknown;
  readonly: string[];
}

export type Update = "extension" | "daemon";

/** What the extension knows about the daemon right now. */
export type DaemonState =
  | { kind: "ok"; version?: string }
  | { kind: "unpaired" }
  | { kind: "unreachable" }
  | { kind: "protocol"; update: Update; daemon?: number }
  | { kind: "forbidden" }
  | { kind: "error"; status: number };

export type DaemonErrorKind =
  | "unreachable" // no answer at all
  | "unauthorized" // 401: no or wrong token
  | "forbidden" // 403: origin refused
  | "protocol" // 426
  | "locked" // 429: pairing lockout
  | "rejected" // other 4xx: the daemon refuses this request for good
  | "server"; // 5xx

export class DaemonError extends Error {
  readonly kind: DaemonErrorKind;
  readonly status?: number;
  readonly update?: Update;
  readonly daemonProtocol?: number;

  constructor(kind: DaemonErrorKind, message: string, status?: number, extra: { update?: Update; daemonProtocol?: number } = {}) {
    super(message);
    this.name = "DaemonError";
    this.kind = kind;
    this.status = status;
    this.update = extra.update;
    this.daemonProtocol = extra.daemonProtocol;
  }
}

/** Anything thrown while talking to the daemon, as a connection state. */
export function stateFromError(error: unknown): DaemonState {
  if (!(error instanceof DaemonError)) return { kind: "unreachable" };
  switch (error.kind) {
    case "unauthorized":
      return { kind: "unpaired" };
    case "protocol":
      return { kind: "protocol", update: error.update ?? "extension", daemon: error.daemonProtocol };
    case "forbidden":
      return { kind: "forbidden" };
    case "server":
    case "locked":
    case "rejected":
      return { kind: "error", status: error.status ?? 0 };
    case "unreachable":
      return { kind: "unreachable" };
  }
}

/** A reachable daemon is ok only when it speaks the same protocol version. */
export function stateFromHealth(health: Health, ours: number = PROTOCOL_VERSION): DaemonState {
  if (health.protocol === ours) return { kind: "ok", version: health.version };
  return { kind: "protocol", update: health.protocol > ours ? "extension" : "daemon", daemon: health.protocol };
}

/** What happened to an upload that did not fail. All three mean the item is done. */
export type UploadOutcome = "stored" | "duplicate" | "unknown_session";

const REQUEST_TIMEOUT_MS = 30_000;

export class DaemonClient {
  private readonly base: string;

  constructor(
    baseUrl: string,
    private readonly token: string | null,
    private readonly fetchImpl: FetchLike = (input, init) => fetch(input, init),
    private readonly identity: ClientIdentity | null = ownIdentity(),
  ) {
    this.base = baseUrl.replace(/\/+$/, "");
  }

  health(): Promise<Health> {
    return this.json<Health>("GET", "/v1/health", { auth: false });
  }

  /** The settings page's URL with a short-lived (1 h) page token minted for it: the extension's own
   *  token must never end up in a URL (browser history, sync). `section` opens that section. */
  async settingsPageUrl(section?: string): Promise<string> {
    const { token } = await this.json<{ token: string }>("POST", "/v1/ui-token");
    const at = section ? `&section=${encodeURIComponent(section)}` : "";
    return `${this.base}/ui/#token=${encodeURIComponent(token)}${at}`;
  }

  async pair(code: string): Promise<string> {
    const body = await this.json<{ token: string }>("POST", "/v1/pair", { auth: false, body: { code } });
    return body.token;
  }

  /** The query naming this build and browser is additive: a daemon that predates it ignores it. */
  extensionConfig(): Promise<ExtensionConfig> {
    const id = this.identity;
    const query = id ? `?build=${encodeURIComponent(id.build)}&browser=${encodeURIComponent(id.browser)}&recording_chooser=1` : "?recording_chooser=1";
    return this.json<ExtensionConfig>("GET", `/v1/extension-config${query}`);
  }

  guestStatus(url: string): Promise<GuestStatus | null> {
    return this.json("GET", `/v1/recorder?url=${encodeURIComponent(url)}`);
  }

  guestCommand(url: string, start: boolean): Promise<GuestStatus | null> {
    return this.json(start ? "POST" : "DELETE", "/v1/recorder", { body: { url, role: "guest" } });
  }

  personalStart(url: string, session: string, title: string): Promise<{ attempt: string }> {
    return this.json("POST", "/v1/recorder", { body: { url, session, title, role: "personal" } });
  }

  /** `batchId` makes a retry after a lost answer a no-op on the daemon. */
  async postEvents(sid: string, events: readonly ProtocolEvent[], batchId?: string): Promise<UploadOutcome> {
    const query = batchId ? `?batch=${encodeURIComponent(batchId)}` : "";
    const { status } = await this.send("POST", `/v1/sessions/${encodeURIComponent(sid)}/events${query}`, {
      body: events,
      acceptConflict: true,
    });
    return status === 409 ? "unknown_session" : "stored";
  }

  async putChunk(sid: string, stream: string, seq: number, t: number, bytes: Uint8Array): Promise<UploadOutcome> {
    const path = `/v1/sessions/${encodeURIComponent(sid)}/streams/${encodeURIComponent(stream)}/chunks/${seq}?t=${Math.round(t)}`;
    const { status, response } = await this.send("PUT", path, {
      rawBody: bytes as unknown as BodyInit,
      contentType: "audio/webm",
      acceptConflict: true,
    });
    if (status === 409) return "unknown_session";
    const body = (await response.json().catch(() => ({}))) as { duplicate?: boolean };
    return body.duplicate === true ? "duplicate" : "stored";
  }

  settings(): Promise<SettingsReply> {
    return this.json<SettingsReply>("GET", "/v1/settings");
  }

  /** `settings` is the plain settings object, without the read-only keys. */
  putSettings(settings: Record<string, unknown>): Promise<Record<string, unknown>> {
    return this.json<Record<string, unknown>>("PUT", "/v1/settings", { body: settings });
  }

  sessions(limit = 5): Promise<SessionSummary[]> {
    return this.json<SessionSummary[]>("GET", `/v1/sessions?limit=${limit}`);
  }

  // ---- plumbing ------------------------------------------------------------------------

  private async json<T>(method: string, path: string, opts: { auth?: boolean; body?: unknown } = {}): Promise<T> {
    const { response } = await this.send(method, path, opts);
    try {
      return (await response.json()) as T;
    } catch {
      throw new DaemonError("server", "daemon answered with something that is not JSON", response.status);
    }
  }

  private async send(
    method: string,
    path: string,
    opts: { auth?: boolean; body?: unknown; rawBody?: BodyInit; contentType?: string; acceptConflict?: boolean },
  ): Promise<{ status: number; response: Response }> {
    const headers: Record<string, string> = {};
    if (opts.auth !== false) {
      if (!this.token) throw new DaemonError("unauthorized", "not paired", 401);
      headers.Authorization = `Bearer ${this.token}`;
    }
    let body: BodyInit | undefined = opts.rawBody;
    if (opts.body !== undefined) {
      body = JSON.stringify(opts.body);
      headers["Content-Type"] = "application/json";
    }
    if (opts.contentType) headers["Content-Type"] = opts.contentType;

    let response: Response;
    try {
      response = await this.fetchImpl(`${this.base}${path}`, {
        method,
        headers,
        body,
        signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
      });
    } catch (error) {
      throw new DaemonError("unreachable", error instanceof Error ? error.message : "network error");
    }
    if (response.ok) return { status: response.status, response };
    if (response.status === 409 && opts.acceptConflict) return { status: 409, response };
    throw await errorFrom(response);
  }
}

async function errorFrom(response: Response): Promise<DaemonError> {
  const { status } = response;
  const body = (await response.json().catch(() => ({}))) as { error?: unknown; update?: unknown; daemon?: unknown };
  const text = typeof body.error === "string" ? body.error : `HTTP ${status}`;
  if (status === 401) return new DaemonError("unauthorized", text, status);
  if (status === 403) return new DaemonError("forbidden", text, status);
  if (status === 426) {
    return new DaemonError("protocol", text, status, {
      update: body.update === "daemon" ? "daemon" : "extension",
      daemonProtocol: typeof body.daemon === "number" ? body.daemon : undefined,
    });
  }
  if (status === 429) return new DaemonError("locked", text, status);
  if (status >= 500) return new DaemonError("server", text, status);
  return new DaemonError("rejected", text, status);
}
