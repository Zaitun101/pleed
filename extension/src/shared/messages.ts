/**
 * Messages between the parts of the extension.
 *
 *   page (MAIN world) <-> relay (content script) -> background: the relay forwards `ToBackground`
 *   popup -> background: `ToBackground`;  popup -> page via the relay: `ToPage`
 *
 * Messages are JSON-serialised by Chrome, so audio travels as base64 (`bytesToBase64`).
 * Task 13 builds the page side on these types.
 */

import type { DaemonState, Update } from "../background/api";
import type { ProtocolEvent, StartMode } from "./protocol";

/** What a tab with a supported call page reports for the badge. Absent = idle. `blocked`: the user is in
 *  a call whose sound pleed cannot reach. */
export type TabState = "recording" | "consent" | "blocked";

export interface EventsMessage {
  kind: "events";
  session: string;
  events: ProtocolEvent[];
}

export interface ChunkMessage {
  kind: "chunk";
  session: string;
  stream: string;
  seq: number;
  /** Epoch ms at `dataavailable`. */
  t: number;
  /** WebM/Opus bytes, base64. */
  data: string;
}

/** The tab's call page tells the background what the badge should show. `null` = idle. */
export interface TabStateMessage {
  kind: "tab_state";
  state: TabState | null;
}

/** The relay asks what to do on this page. */
export interface GetConfigMessage {
  kind: "get_config";
}

/** The popup asks for the background's view. */
export interface GetStatusMessage {
  kind: "get_status";
}

/** The popup paired or unpaired: the background re-reads the token and reconnects. */
export interface AuthChangedMessage {
  kind: "auth_changed";
}

/** The relay, after «Record» with «always record <platform>» ticked on the consent banner: switch
 *  that platform's start mode in the daemon's settings. The background validates and applies it. */
export interface SetPlatformStartMessage {
  kind: "set_platform_start";
  platform: string;
  start: StartMode;
}

/** The popup: the user dismissed the «reload open call tabs» hint. */
export interface DismissReloadMessage {
  kind: "dismiss_reload";
}

export type ToBackground =
  | EventsMessage
  | ChunkMessage
  | TabStateMessage
  | GetConfigMessage
  | GetStatusMessage
  | AuthChangedMessage
  | DismissReloadMessage
  | SetPlatformStartMessage;

export interface ConfigReply {
  paired: boolean;
  platforms: Record<string, { enabled: boolean; start: StartMode | string }>;
  /** Case-insensitive substrings: do not record a meeting whose title or code contains one. */
  exclude: string[];
}

export interface StatusReply {
  daemon: DaemonState;
  paired: boolean;
  lostAudio: boolean;
  /** Some tab is recording a call right now, and the daemon has audio of it. */
  recording: boolean;
  /** Sessions the daemon has stored audio of (the latest ones). Until a session is here its recording is
   *  only «starting»: nothing proves yet that sound is being saved. */
  audioSessions: string[];
  pendingBytes: number;
  pendingItems: number;
  /** Items the outbox gave up on (daemon refused them, or kept failing with 5xx). */
  droppedItems: number;
  /** Items the daemon discarded because it never saw their session's start. */
  unknownSessionItems: number;
  /** Host permissions of the manifest the browser has not granted (recomputed on every ask). */
  missingOrigins: string[];
  /** Origins granted since the call tabs were last reloaded (the permission prompt may have closed
   *  the popup): tabs open on them need a reload. Cleared by the user or by a page of that site reporting in. */
  reloadOrigins: string[];
}

export interface OkReply {
  ok: boolean;
  /** Set when the outbox refused the data (cap reached). */
  refused?: boolean;
}

/** Popup -> the call page of the active tab. */
export type ToPage =
  | { kind: "record_start" } // «Record this call»
  | { kind: "record_stop" } // «Stop»
  | { kind: "page_status" }
  | { kind: "page_session" }; // the background, after the tab started loading something

/** The relay's answer to `page_session`: the session this document owns (in any phase) and the
 *  badge state it last reported. A tab whose relay answers is still the same call page. */
export interface PageSessionReply {
  session: string | null;
  tabState: TabState | null;
}

export function isPageSessionReply(value: unknown): value is PageSessionReply {
  if (typeof value !== "object" || value === null) return false;
  const reply = value as Partial<PageSessionReply>;
  const session = reply.session;
  const state = reply.tabState;
  return (
    (session === null || typeof session === "string") &&
    (state === null || state === "recording" || state === "consent" || state === "blocked")
  );
}

/** Why the page did not start a recording on `record_start`. `no_call`: it hears no call; `no_sound`: the
 *  user is in a call but its sound cannot be reached; `closed`: this call was declined, stopped or gave up
 *  waiting, and its page has let go of the audio. */
export type RecordRefusal = "no_call" | "no_sound" | "closed";

/** The relay's answer to `record_start` / `record_stop`. */
export interface CommandReply {
  ok: boolean;
  reason?: RecordRefusal;
}

export type PageState =
  | "idle" // call page without recording (start mode `manual`, or `ask` before the prompt)
  | "buffering" // audio kept in page memory until consent
  | "consent" // consent prompt shown
  | "recording"
  | "disabled" // platform switched off in settings
  | "excluded"; // title or code matches `exclude`

/** Things the popup should tell the user about a call page that the page state alone does not say.
 *  `discord_dropped`: Discord closed this tab's voice connection (`code` is the close code);
 *  `zoom_blocked`: the meeting sits behind the host's anti-bot wall, so nothing can be recorded. */
export const PAGE_NOTICES = ["discord_dropped", "zoom_blocked"] as const;
export type PageNoticeKind = (typeof PAGE_NOTICES)[number];

export interface PageNotice {
  kind: PageNoticeKind;
  /** `discord_dropped`: the WebSocket close code. */
  code?: number;
  /** Epoch ms the relay received it. */
  at: number;
}

export interface PageStatus {
  platform: string;
  state: PageState;
  /** The last page notice, until the next session starts or `NOTICE_TTL_MS` passes. */
  notice?: PageNotice;
  /** The user is in a call whose sound pleed cannot reach (`AdapterContext.soundMissing`). */
  noSound?: true;
  /** While recording: the session, to look up in `StatusReply.audioSessions`. */
  session?: string;
  /** While recording: the meeting title (empty when the page has none yet). */
  title?: string;
  /** While recording: epoch ms the recorded audio starts at (the popup's timer). */
  startedAt?: number;
}

/** Who sent a runtime message: the browser's `MessageSender`, reduced to what we check. */
export interface MessageSender {
  id?: string;
  tab?: unknown;
  /** The page (or frame) that sent it: a content script reports the web page's URL. */
  url?: string;
}

// A content script (a web page's world is one step away) feeds the pipeline and, after the user's
// «Record + always» on the consent banner, may switch its own platform's start mode (the background
// checks the platform against the sender's host). Only our own pages (the popup, the onboarding
// page) may ask about or change the pairing.
export const FROM_CONTENT_SCRIPTS: ReadonlySet<ToBackground["kind"]> = new Set([
  "events",
  "chunk",
  "tab_state",
  "get_config",
  "set_platform_start",
]);
const FROM_EXTENSION_PAGES: ReadonlySet<ToBackground["kind"]> = new Set(["auth_changed", "get_status", "dismiss_reload"]);

/**
 * Whether `sender` is one of our own pages or the background, not a content script. Decided by
 * origin, not by `tab`: an extension page opened in a tab (the onboarding page) has a `tab` too.
 * `origin` is `runtime.getURL("")` (`chrome-extension://<id>/`, `moz-extension://<uuid>/`). Without
 * a URL only a sender with no tab counts as ours.
 */
export function isExtensionPage(sender: MessageSender, runtimeId: string, origin: string): boolean {
  if (sender.id !== runtimeId) return false;
  if (typeof sender.url === "string") return sender.url.startsWith(origin);
  return sender.tab === undefined;
}

/** Whether the background should act on `message` from `sender` (`runtimeId` is this extension's
 *  id, `origin` its `runtime.getURL("")`). */
export function isAllowedSender(message: ToBackground, sender: MessageSender, runtimeId: string, origin: string): boolean {
  if (sender.id !== runtimeId) return false;
  return (isExtensionPage(sender, runtimeId, origin) ? FROM_EXTENSION_PAGES : FROM_CONTENT_SCRIPTS).has(message.kind);
}

/** The relay accepts `ToPage` commands only from the extension itself (its pages or background),
 *  never from a content script or a web page. */
export function isTrustedPageCommand(sender: MessageSender, runtimeId: string, origin: string): boolean {
  return isExtensionPage(sender, runtimeId, origin);
}

export function isToBackground(message: unknown): message is ToBackground {
  if (typeof message !== "object" || message === null) return false;
  const kind = (message as { kind?: unknown }).kind;
  return (
    kind === "events" ||
    kind === "chunk" ||
    kind === "tab_state" ||
    kind === "get_config" ||
    kind === "get_status" ||
    kind === "auth_changed" ||
    kind === "dismiss_reload" ||
    kind === "set_platform_start"
  );
}

export function bytesToBase64(bytes: Uint8Array): string {
  let binary = "";
  const step = 0x8000;
  for (let i = 0; i < bytes.length; i += step) {
    binary += String.fromCharCode(...bytes.subarray(i, i + step));
  }
  return btoa(binary);
}

export function base64ToBytes(text: string): Uint8Array {
  const binary = atob(text);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  return bytes;
}

export type { Update };
