/**
 * The wire between the page core (MAIN world) and the relay (isolated world): `window.postMessage`
 * with a tag. Any script in the page can post such a message, so the relay validates every one
 * with `parsePageMessage` and forwards only what the pipeline needs; the page can never address
 * the background with anything else (see `content/relay.ts`).
 */

import { PAGE_NOTICES, type PageNoticeKind } from "./messages";
import { SESSION_ID_RE, STREAM_RE, validateEvent, type ProtocolEvent } from "./protocol";

export const BRIDGE_TAG = "pleed/1";

/** How long a page recorder waits for the browser to finish after a stop. The relay waits for the
 *  page's `stopped` answer longer than this (see `STOP_ACK_TIMEOUT_MS` in content/relay.ts). */
export const RECORDER_STOP_TIMEOUT_MS = 1500;

/** One base64 chunk of 2 s of Opus is a few KB; this only stops absurd messages. */
export const MAX_CHUNK_BASE64 = 2 * 1024 * 1024;

/** Longer than any platform's meeting code; this only stops absurd messages. */
const MAX_MEETING_CODE = 200;

export type PageToRelay =
  /** An adapter matched this page: the relay may answer the popup's status request. `session`: the
   *  session the core is recording right now, so a relay that came later can take it over. */
  | { type: "hello"; platform: string; session?: string }
  | { type: "event"; event: ProtocolEvent }
  | { type: "chunk"; session: string; stream: string; seq: number; t: number; data: string }
  /** The page core stopped its recorders on request (every final chunk was posted before this). */
  | { type: "stopped"; session: string }
  /** Something for the popup to show, whatever the session phase (see `PAGE_NOTICES`). */
  | { type: "notice"; kind: PageNoticeKind; code?: number }
  /** The user is in a call whose sound the adapter cannot reach (`missing`), or no longer is. */
  | { type: "sound"; missing: boolean; meeting_code: string };

export type RelayToPage =
  /** The relay is up: re-send `hello` (the two content scripts start in no fixed order). */
  | { cmd: "probe" }
  /** Answer to `session_start`: may recorders run for this session? */
  | { cmd: "allow"; session: string; allow: boolean }
  /** This relay does not know the session (the extension was reloaded mid-call, and the relay that did
   *  is gone): record the same tracks under a new session that `continues` it. */
  | { cmd: "restart"; session: string }
  /** Stop all recorders of the session; the page answers `stopped`. */
  | { cmd: "stop"; session: string };

const isObj = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null && !Array.isArray(v);
const isMillis = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v) && v >= 0;
const isSession = (v: unknown): v is string => typeof v === "string" && SESSION_ID_RE.test(v);

export function toRelay(message: PageToRelay): unknown {
  return { __ct: BRIDGE_TAG, from: "page", ...message };
}

export function toPage(message: RelayToPage): unknown {
  return { __ct: BRIDGE_TAG, from: "relay", ...message };
}

/** A message from the page, or null for anything that is not exactly one of ours. A `consent`
 *  event never comes from the page: only the relay knows what the user decided. */
export function parsePageMessage(data: unknown): PageToRelay | null {
  if (!isObj(data) || data.__ct !== BRIDGE_TAG || data.from !== "page") return null;
  switch (data.type) {
    case "hello":
      return typeof data.platform === "string" && /^[a-z][a-z0-9]*$/.test(data.platform)
        ? { type: "hello", platform: data.platform, ...(isSession(data.session) ? { session: data.session } : {}) }
        : null;
    case "event": {
      if (!isObj(data.event) || data.event.type === "consent") return null;
      return validateEvent(data.event) === null ? { type: "event", event: data.event as ProtocolEvent } : null;
    }
    case "chunk": {
      const { session, stream, seq, t, data: bytes } = data;
      const ok =
        isSession(session) &&
        typeof stream === "string" &&
        STREAM_RE.test(stream) &&
        typeof seq === "number" &&
        Number.isInteger(seq) &&
        seq >= 0 &&
        isMillis(t) &&
        typeof bytes === "string" &&
        bytes.length <= MAX_CHUNK_BASE64;
      return ok ? { type: "chunk", session, stream, seq, t, data: bytes } : null;
    }
    case "stopped":
      return isSession(data.session) ? { type: "stopped", session: data.session } : null;
    case "notice": {
      const { kind, code } = data;
      if (typeof kind !== "string" || !(PAGE_NOTICES as readonly string[]).includes(kind)) return null;
      if (code === undefined) return { type: "notice", kind: kind as PageNoticeKind };
      return typeof code === "number" && Number.isInteger(code) && code >= 0 && code <= 65535
        ? { type: "notice", kind: kind as PageNoticeKind, code }
        : null;
    }
    case "sound": {
      const { missing, meeting_code } = data;
      return typeof missing === "boolean" && typeof meeting_code === "string" && meeting_code.length <= MAX_MEETING_CODE
        ? { type: "sound", missing, meeting_code }
        : null;
    }
    default:
      return null;
  }
}

export function parseRelayMessage(data: unknown): RelayToPage | null {
  if (!isObj(data) || data.__ct !== BRIDGE_TAG || data.from !== "relay") return null;
  switch (data.cmd) {
    case "probe":
      return { cmd: "probe" };
    case "allow":
      return isSession(data.session) && typeof data.allow === "boolean"
        ? { cmd: "allow", session: data.session, allow: data.allow }
        : null;
    case "restart":
      return isSession(data.session) ? { cmd: "restart", session: data.session } : null;
    case "stop":
      return isSession(data.session) ? { cmd: "stop", session: data.session } : null;
    default:
      return null;
  }
}
