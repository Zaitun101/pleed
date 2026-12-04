/**
 * Protocol v1 (docs/protocol.md): event types, guards that mirror the daemon's validation,
 * and session id generation. The daemon is the reference; these guards exist so the page
 * never queues an event the daemon would refuse for good.
 */

export const PROTOCOL_VERSION = 1;
export const DEFAULT_DAEMON_URL = "http://127.0.0.1:47811";

export type Platform = "meet" | "telemost" | "discord" | "zoom";
/** Platforms this extension has an adapter for; the popup lists these. */
export const SUPPORTED_PLATFORMS: readonly Platform[] = ["meet", "telemost", "discord", "zoom"];
/**
 * The platform whose call page lives on `hostname` (the manifest's host list), or null. Used to bind
 * a content script's claim about its platform to the page it really runs on.
 */
export function platformOfHost(hostname: string): Platform | null {
  const host = hostname.toLowerCase();
  if (host === "meet.google.com") return "meet";
  if (host === "telemost.yandex.ru" || host === "telemost.360.yandex.ru") return "telemost";
  if (host === "discord.com" || host === "ptb.discord.com" || host === "canary.discord.com") return "discord";
  if (host === "zoom.us" || host.endsWith(".zoom.us")) return "zoom";
  return null;
}

/** Whether a platform's page ever names the call (a `title` in `session_start` or a later `title` event).
 *  Telemost and Zoom never do: the relay does not wait for a title there, and only code-based exclude rules apply. */
const PLATFORM_HAS_TITLE: Readonly<Record<Platform, boolean>> = { meet: true, telemost: false, discord: true, zoom: false };
/** False only for a known platform without titles; an unknown platform may still send one (wait for it). */
export function platformHasTitle(platform: string): boolean {
  return (PLATFORM_HAS_TITLE as Record<string, boolean | undefined>)[platform] ?? true;
}
export type StartMode = "always" | "ask" | "manual";
export type StreamKind = "lane" | "participant" | "mic";
export type EndReason = "left" | "page_closed" | "no_media" | "user_stop";

export interface SessionStart {
  type: "session_start";
  protocol: number;
  session: string;
  platform: string;
  meeting_code: string;
  title: string;
  url: string;
  started_at: number;
  ext_version: string;
  browser: string;
  recording_role?: "personal" | "guest";
  recording_attempt?: string;
}
/** A lane that mixes several people: how its activity signal behaves. Lags are 0..10000 ms. */
export interface MixedSpec {
  /** `multi`: the activity sets may hold several people at once (Telemost VAD); `single`: at most one name at a time (Zoom flag). */
  signal: "multi" | "single";
  /** How late the signal turns on after the speech does. */
  on_lag_ms: number;
  /** How late the signal turns off after the speech does. */
  off_lag_ms: number;
}
export interface StreamAdded {
  type: "stream_added";
  t: number;
  stream: string;
  kind: StreamKind;
  participant?: string;
  recorder_start: number;
  /** Only on a `lane` that is a mix of several people. Additive within v1. */
  mixed?: MixedSpec;
}
export interface StreamRemoved {
  type: "stream_removed";
  t: number;
  stream: string;
}
export interface Activity {
  type: "activity";
  t: number;
  changes: { stream: string; sources: string[] }[];
}
export interface Directory {
  type: "directory";
  t: number;
  entries: { participant: string; name?: string; is_self?: boolean; sources?: string[] }[];
}
export interface Title {
  type: "title";
  t: number;
  title: string;
  /** The meeting code, once known (a call that started without one). Additive; stored by the daemon only while its code is empty. */
  meeting_code?: string;
}
export interface Raw {
  type: "raw";
  t: number;
  kind: string;
  data: unknown;
}
export interface Consent {
  type: "consent";
  t: number;
  mode: string;
  decision: "yes" | "no" | "timeout";
  buffered_from: number;
}
export interface SessionEnd {
  type: "session_end";
  t: number;
  reason: EndReason;
}
/** A type this version does not know: sent and kept as is. */
export interface UnknownEvent {
  type: string;
  [field: string]: unknown;
}

export type ProtocolEvent =
  | SessionStart
  | StreamAdded
  | StreamRemoved
  | Activity
  | Directory
  | Title
  | Raw
  | Consent
  | SessionEnd
  | UnknownEvent;

// <platform>-<YYYYMMDDTHHMMSS>-<4 lowercase base32 chars>; ASCII only (becomes a directory name).
export const SESSION_ID_RE = /^[a-z][a-z0-9]*-[0-9]{8}T[0-9]{6}-[a-z2-7]{4}$/;
// Stream names become file names on the daemon; it adds its own `~k` suffix, clients never send `~`.
export const STREAM_RE = /^[a-z][a-z0-9_]{0,31}$/;

const BASE32 = "abcdefghijklmnopqrstuvwxyz234567";

const pad = (n: number, width = 2) => String(n).padStart(width, "0");

/** `<platform>-<YYYYMMDDTHHMMSS>-<4 base32>`, the time in UTC. */
export function newSessionId(platform: string, nowMs: number = Date.now(), random: () => number = Math.random): string {
  const d = new Date(nowMs);
  const stamp =
    `${d.getUTCFullYear()}${pad(d.getUTCMonth() + 1)}${pad(d.getUTCDate())}` +
    `T${pad(d.getUTCHours())}${pad(d.getUTCMinutes())}${pad(d.getUTCSeconds())}`;
  let suffix = "";
  for (let i = 0; i < 4; i++) suffix += BASE32[Math.min(31, Math.floor(random() * 32))];
  return `${platform}-${stamp}-${suffix}`;
}

type Obj = Record<string, unknown>;

const isObj = (v: unknown): v is Obj => typeof v === "object" && v !== null && !Array.isArray(v);
const isStr = (v: unknown): v is string => typeof v === "string";
/** Epoch ms: a finite, non-negative JS number. Booleans are not numbers here. */
const isMillis = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v) && v >= 0;
const isStream = (v: unknown): v is string => isStr(v) && STREAM_RE.test(v);
const optional = (v: unknown, check: (x: unknown) => boolean) => v === undefined || v === null || check(v);
const isLag = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v) && v >= 0 && v <= 10_000;
const isMixedSpec = (v: unknown): boolean =>
  isObj(v) && (v.signal === "multi" || v.signal === "single") && isLag(v.on_lag_ms) && isLag(v.off_lag_ms);
const isStrList = (v: unknown) => Array.isArray(v) && v.every(isStr);

/** Required fields of each known event type; each check returns an error text or null. */
const RULES: Record<string, (e: Obj) => string | null> = {
  session_start: (e) => {
    if (typeof e.protocol !== "number" || !Number.isInteger(e.protocol)) return "protocol must be an integer";
    if (e.protocol !== PROTOCOL_VERSION) return `protocol ${e.protocol} is not ${PROTOCOL_VERSION}`;
    if (!isStr(e.session) || !SESSION_ID_RE.test(e.session)) return "bad session id";
    for (const key of ["platform", "meeting_code", "title", "url", "ext_version", "browser"]) {
      if (!isStr(e[key])) return `${key} must be a string`;
    }
    if (e.recording_role != null || e.recording_attempt != null) {
      if (e.recording_role !== "personal" && e.recording_role !== "guest") return "bad recording role";
      if (!isStr(e.recording_attempt) || !/^[a-f0-9]{32}$/.test(e.recording_attempt)) return "bad recording attempt";
    }
    return isMillis(e.started_at) ? null : "started_at must be epoch ms";
  },
  stream_added: (e) => {
    if (!isMillis(e.t)) return "t must be epoch ms";
    if (!isStream(e.stream)) return "bad stream name";
    if (e.kind !== "lane" && e.kind !== "participant" && e.kind !== "mic") return "kind must be lane, participant or mic";
    if (!optional(e.participant, isStr)) return "participant must be a string";
    if (!optional(e.mixed, isMixedSpec)) return "mixed needs signal multi|single and on_lag_ms, off_lag_ms within 0..10000";
    if (e.mixed != null && e.kind !== "lane") return "mixed is only for lanes";
    return isMillis(e.recorder_start) ? null : "recorder_start must be epoch ms";
  },
  stream_removed: (e) => (!isMillis(e.t) ? "t must be epoch ms" : isStream(e.stream) ? null : "bad stream name"),
  activity: (e) => {
    if (!isMillis(e.t)) return "t must be epoch ms";
    const ok =
      Array.isArray(e.changes) &&
      e.changes.every((c) => isObj(c) && isStream(c.stream) && isStrList(c.sources));
    return ok ? null : "bad changes";
  },
  directory: (e) => {
    if (!isMillis(e.t)) return "t must be epoch ms";
    const ok =
      Array.isArray(e.entries) &&
      e.entries.every(
        (x) =>
          isObj(x) &&
          isStr(x.participant) &&
          optional(x.name, isStr) &&
          optional(x.is_self, (v) => typeof v === "boolean") &&
          optional(x.sources, isStrList),
      );
    return ok ? null : "bad entries";
  },
  title: (e) => {
    if (!isMillis(e.t)) return "t must be epoch ms";
    if (!isStr(e.title)) return "title must be a string";
    return optional(e.meeting_code, isStr) ? null : "meeting_code must be a string";
  },
  raw: (e) => (!isMillis(e.t) ? "t must be epoch ms" : isStr(e.kind) && "data" in e ? null : "raw needs kind and data"),
  consent: (e) => {
    if (!isMillis(e.t)) return "t must be epoch ms";
    if (!isStr(e.mode)) return "mode must be a string";
    if (e.decision !== "yes" && e.decision !== "no" && e.decision !== "timeout") return "bad decision";
    return isMillis(e.buffered_from) ? null : "buffered_from must be epoch ms";
  },
  session_end: (e) => {
    if (!isMillis(e.t)) return "t must be epoch ms";
    const reasons = ["left", "page_closed", "no_media", "user_stop"];
    return isStr(e.reason) && reasons.includes(e.reason) ? null : "bad reason";
  },
};

/** `null` when the daemon would accept the event, otherwise why it would not. */
export function validateEvent(event: unknown): string | null {
  if (!isObj(event)) return "event must be an object";
  if (!isStr(event.type)) return "event needs a type";
  const rule = Object.hasOwn(RULES, event.type) ? RULES[event.type] : undefined;
  return rule ? rule(event) : null; // unknown types are kept, never rejected
}

export const isValidEvent = (event: unknown): event is ProtocolEvent => validateEvent(event) === null;
