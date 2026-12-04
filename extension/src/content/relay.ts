/**
 * Relay (isolated world, document_start): the only part of the page side that may talk to the
 * background. It sits between the page core (`page/core.ts`, which any page script can imitate)
 * and the background, and it
 *
 *   - validates every page message (`shared/bridge.ts`) and forwards only events, chunks and its
 *     own `tab_state` / `get_config`; a page message can never carry another command;
 *   - applies the start mode (`always` | `ask` | `manual`): until the user agrees, events and
 *     chunks wait in memory, for at most 10 minutes;
 *   - applies the exclude list of the config;
 *   - drives the toolbar badge through `tab_state`;
 *   - passes popup commands (`record_start` / `record_stop` / `page_status`) to the page logic,
 *     and answers the background's `page_session`, only from the extension itself
 *     (`isTrustedPageCommand`).
 *
 * Everything the browser sends for a tab carries that tab's id (`sender.tab`), so two tabs in one
 * browser are two separate sessions for the background.
 */

import { RECORDER_STOP_TIMEOUT_MS, parsePageMessage, toPage, type PageToRelay, type RelayToPage } from "../shared/bridge";
import {
  isTrustedPageCommand,
  type ChunkMessage,
  type ConfigReply,
  type MessageSender,
  type PageNotice,
  type PageSessionReply,
  type PageState,
  type PageStatus,
  type TabState,
  type ToBackground,
  type ToPage,
} from "../shared/messages";
import { platformHasTitle, type Activity, type Consent, type Directory, type EndReason, type ProtocolEvent, type SessionStart, type StartMode } from "../shared/protocol";
import { splitBySize } from "../shared/batches";
import { showConsentBanner, type Banner, type BannerOptions } from "./consent";
import { telemostRoomUrl, type ManagedRecorder } from "../shared/recording-choice";

/** How long audio and events may wait for a decision. */
export const MAX_BUFFER_MS = 10 * 60 * 1000;
/** How long to wait for the meeting title (the exclude check needs it) before going on without it.
 *  Not waited for on platforms that never send a title (`platformHasTitle`). */
export const TITLE_WAIT_MS = 10_000;
/** How long the popup keeps showing a page notice (it is cleared sooner by the next session start). */
export const NOTICE_TTL_MS = 30 * 60_000;
const CONFIG_TIMEOUT_MS = 5000;
/** A background that does not answer the config request (a cold service worker) is asked again:
 *  after 1 s, doubling, at most every 15 s, for as long as the call may wait for a decision. */
export const CONFIG_RETRY_START_MS = 1000;
export const CONFIG_RETRY_MAX_MS = 15_000;
/** Past this much buffered data (chunk base64 characters plus event JSON characters) before a
 *  decision, recording stops. */
export const MAX_BUFFER_BYTES = 64 * 1024 * 1024;
/** Buffered events go to the background in messages of at most this many JSON characters. */
export const FLUSH_BATCH_CHARS = 1024 * 1024;
/** Past this many buffered events before a decision, recording stops. */
export const MAX_BUFFER_EVENTS = 10_000;
/** Messages the background did not take yet (it restarts, or is busy) wait in order, up to this many
 *  characters (chunk base64 + event JSON); room for a full pre-consent flush and more. Past it a
 *  stream's next chunk is refused, and every later one of that stream (a gap ruins the stream). */
export const SEND_QUEUE_MAX_CHARS = MAX_BUFFER_BYTES + 32 * 1024 * 1024;
/** Retry delays of a message the background did not take: 250 ms, doubling, at most 5 s. */
export const SEND_RETRY_START_MS = 250;
export const SEND_RETRY_MAX_MS = 5000;
/** The page's recorders may take `RECORDER_STOP_TIMEOUT_MS` to stop, plus encoding: wait longer. */
export const STOP_ACK_TIMEOUT_MS = RECORDER_STOP_TIMEOUT_MS + 3500;

export interface RelayWindow {
  location: Pick<Location, "href">;
  navigator: { language: string };
  document: Document;
  postMessage(message: unknown, targetOrigin: string): void;
  addEventListener(type: "message", listener: (event: MessageEvent) => void): void;
  addEventListener(type: "pagehide", listener: () => void): void;
}

export interface RelayRuntime {
  id: string;
  /** `runtime.getURL("")`: commands are trusted only from pages of this origin. */
  origin: string;
  /** False once the extension was reloaded or removed (`chrome.runtime.id` is gone): this content
   *  script is orphaned and every extension call throws. */
  isAlive?(): boolean;
  version: string;
  sendMessage(message: ToBackground): Promise<unknown>;
  onMessage: {
    addListener(
      listener: (message: unknown, sender: MessageSender, sendResponse: (response?: unknown) => void) => boolean | void,
    ): void;
  };
}

export interface RelayDeps {
  win: RelayWindow;
  runtime: RelayRuntime;
  showBanner?: (options: BannerOptions) => Banner;
  log?: (...args: unknown[]) => void;
}

type Buffered = { kind: "event"; event: ProtocolEvent } | { kind: "chunk"; message: ChunkMessage };
type Outgoing = { n: number; message: ToBackground; size: number };

/**
 * gate:     the title is not known yet (nothing is forwarded, in every mode);
 * pending:  `ask` / `manual` waiting for the user; audio and events are buffered;
 * live:     forwarding;
 * stopping: the user (or a late exclude match) stopped a live recording, the last chunks are coming;
 * closed:   nothing is forwarded any more (`why` says why).
 */
type Phase = "gate" | "pending" | "live" | "stopping" | "closed";
type ClosedWhy = "disabled" | "unpaired" | "excluded" | "declined" | "timeout" | "overflow" | "ended" | "stopped";

interface Session {
  id: string;
  platform: string;
  mode: StartMode;
  exclude: string[];
  phase: Phase;
  why?: ClosedWhy;
  buffer: Buffered[];
  /** Epoch ms of the earliest buffered item: the session's start. */
  bufferedFrom: number;
  /** Buffered data (chunk base64 + event JSON characters) and events, bounded before a decision. */
  bufferedBytes: number;
  bufferedEvents: number;
  title: string;
  code: string;
  /** The title is known, or the platform never sends one (nothing to wait for). */
  titleKnown: boolean;
  /** The user already said yes (popup «Record») while the title was still unknown. */
  consented: boolean;
  start: SessionStart;
  chooser?: boolean;
  managed?: ManagedRecorder;
  selfName?: string;
  unsafe?: boolean;
  selecting?: boolean;
  captureAllowed?: boolean;
  choiceDirectory?: Map<string, Extract<ProtocolEvent, { type: "directory" }>["entries"][number]>;
  choiceActivity?: Extract<ProtocolEvent, { type: "activity" }>;
  /** The background's config (mode, exclude list, pairing) has been applied. Until then the gate
   *  stays shut, whatever the title. */
  configKnown: boolean;
  /** Epoch ms the gate started waiting for the title. */
  gateSince: number;
  banner: Banner | null;
  timers: ReturnType<typeof setTimeout>[];
}

const MODES: readonly string[] = ["always", "ask", "manual"];

/**
 * The exclude rule, identical to the daemon's (`daemon/src/pleed/exclude.py`; both are tested
 * against `tests/fixtures/exclude_cases.json`):
 * 1. texts and patterns are normalized: Unicode NFKC, then `toLowerCase()` (no case folding, so
 *    `ß` does not match `ss`);
 * 2. a pattern that is empty or only the spaces listed below is ignored (the built-in `trim()` and
 *    Python's `strip()` disagree about U+001C-U+001F, U+0085 and U+FEFF, so the set is explicit);
 *    any other pattern is used as written, spaces included;
 * 3. a pattern matches when it is a substring of any normalized text (the meeting title, the code).
 */
const BLANK = /^[\t\n\v\f\r \u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]*$/;
const normalize = (text: string): string => text.normalize("NFKC").toLowerCase();

export function isExcluded(patterns: readonly string[], ...texts: string[]): boolean {
  const haystacks = texts.map(normalize);
  return patterns.some((pattern) => {
    const needle = normalize(pattern);
    return !BLANK.test(needle) && haystacks.some((text) => text.includes(needle));
  });
}

export class Relay {
  private readonly win: RelayWindow;
  private readonly runtime: RelayRuntime;
  private readonly showBanner: (options: BannerOptions) => Banner;
  private readonly log: (...args: unknown[]) => void;
  private platform: string | null = null;
  private session: Session | null = null;
  private tabState: TabState | null = null;
  /** The last notice the page posted: for the popup only, never forwarded. */
  private notice: PageNotice | null = null;
  /** The extension was reloaded under this page: nothing can be sent any more. */
  private dead = false;
  /** Page messages are handled one at a time: `session_start` waits for the config. */
  private queue: Promise<void> = Promise.resolve();
  /** Messages for the background not handed over yet, in order (`n`); and those the background did
   *  not take, waiting for the retry timer. Sent at once while all is well. */
  private readonly outbox: Outgoing[] = [];
  private readonly retrying: Outgoing[] = [];
  /** Characters of every message not yet taken by the background (queued, in flight, retrying). */
  private outboxChars = 0;
  private sentCount = 0;
  private retryTimer: ReturnType<typeof setTimeout> | null = null;
  private retryMs = 0;
  /** Streams (per session) whose chunks are refused since the send queue overflowed. */
  private readonly lostStreams = new Map<string, Set<string>>();

  constructor(deps: RelayDeps) {
    this.win = deps.win;
    this.runtime = deps.runtime;
    this.showBanner = deps.showBanner ?? showConsentBanner;
    this.log = deps.log ?? ((...args) => console.warn("[pleed]", ...args));
  }

  start(): void {
    this.win.addEventListener("message", (event) => {
      if (event.source !== this.win) return; // not from this page's own scripts (e.g. an iframe)
      const message = parsePageMessage(event.data);
      if (message) this.queue = this.queue.then(() => this.onPageMessage(message)).catch((error) => this.log("relay error", error));
    });
    this.win.addEventListener("pagehide", () => this.onPageHide());
    this.runtime.onMessage.addListener((message, sender, sendResponse) => {
      if (!isTrustedPageCommand(sender, this.runtime.id, this.runtime.origin)) return false;
      const command = message as Partial<ToPage> | null;
      // The popup asks every frame of the tab and takes the first answer, so a frame with nothing to
      // say (no platform, no session) stays silent instead of answering `undefined` / `ok: false`.
      const owns = this.session !== null;
      if (command?.kind === "page_status") {
        const status = this.status();
        if (status) sendResponse(status);
      } else if (command?.kind === "page_session") sendResponse(this.pageSession());
      else if (command?.kind === "record_personal" && owns) {
        void this.choosePersonal().then(sendResponse, () => sendResponse({ ok: false, error: "unavailable" }));
        return true;
      } else if (command?.kind === "guest_status" && this.session?.managed) {
        sendResponse({ failure: this.session.unsafe, drained: this.session.phase === "closed" && this.outboxChars === 0 });
      } else if (command?.kind === "guest_start" && this.session) {
        const { session } = this;
        const { managed } = session;
        if (!managed) return false;
        if (session.phase === "pending" && !session.unsafe && session.selfName === managed.name) {
          this.startChoice(session, "guest", managed.attempt);
        }
        sendResponse({ ok: session.phase === "live", failure: session.unsafe });
      } else if (command?.kind === "record_start") {
        const ok = this.recordStart();
        if (owns) sendResponse({ ok });
      } else if (command?.kind === "record_stop") {
        const ok = this.recordStop();
        if (owns) sendResponse({ ok });
      }
      return false;
    });
    this.toPage({ cmd: "probe" });
  }

  // ---- popup commands -----------------------------------------------------------------

  status(): PageStatus | undefined {
    const platform = this.session?.platform ?? this.platform;
    if (!platform) return undefined;
    const state = this.pageState();
    const session = this.session;
    const notice = this.notice && Date.now() - this.notice.at < NOTICE_TTL_MS ? { notice: this.notice } : {};
    // Title and start only for a recording: it passed the exclude check, so its title is fine to show.
    if (state === "recording" && session) return { platform, state, title: session.title, startedAt: session.bufferedFrom, ...notice };
    return { platform, state, ...notice };
  }

  /** For the background after the tab loaded something: the session this document owns (in any
   *  phase: a closed one may still have its end in the send queue) and the badge state. */
  pageSession(): PageSessionReply {
    return { session: this.session?.id ?? null, tabState: this.tabState };
  }

  private pageState(): PageState {
    const session = this.session;
    if (!session) return "idle";
    switch (session.phase) {
      case "gate":
        return session.platform === "telemost" && !session.captureAllowed ? "idle" : "buffering";
      case "pending":
        if (session.chooser) return "choose";
        return session.mode === "ask" ? "consent" : "buffering";
      case "live":
      case "stopping":
        return "recording";
      case "closed":
        return session.why === "disabled" ? "disabled" : session.why === "excluded" ? "excluded" : "idle";
    }
  }

  /** Popup «Record this call»: the same as «Record» on the banner. */
  recordStart(): boolean {
    const session = this.session;
    if (!session || session.chooser || (session.platform === "telemost" && !session.configKnown)) return false;
    if (session.phase === "gate") {
      session.consented = true;
      return true;
    }
    if (session.phase !== "pending") return false;
    this.goLive(session);
    return true;
  }

  private async choosePersonal(): Promise<{ ok: boolean; error?: string }> {
    const session = this.session;
    if (!session || !session.chooser || session.managed || session.phase !== "pending" || session.selecting) {
      return { ok: false, error: "unavailable" };
    }
    session.selecting = true;
    try {
      const reply = await this.runtime.sendMessage({ kind: "personal_start", session: session.id, title: session.title }) as {
        attempt?: string; error?: string;
      } | null;
      if (this.session !== session || session.phase !== "pending" || !reply?.attempt) {
        return { ok: false, error: reply?.error ?? "unavailable" };
      }
      this.startChoice(session, "personal", reply.attempt);
      return { ok: true };
    } finally {
      session.selecting = false;
    }
  }

  /** Popup «Stop». */
  recordStop(): boolean {
    const session = this.session;
    if (!session) return false;
    if (session.phase === "live") {
      this.stopLive(session);
      return true;
    }
    if (session.phase === "gate" || session.phase === "pending") {
      this.close(session, "declined", true);
      return true;
    }
    return false;
  }

  // ---- page messages ------------------------------------------------------------------

  private async onPageMessage(message: PageToRelay): Promise<void> {
    if (this.dead) return;
    switch (message.type) {
      case "hello":
        this.platform = message.platform;
        return;
      case "event":
        return message.event.type === "session_start"
          ? this.onSessionStart(message.event as SessionStart)
          : this.onEvent(message.event);
      case "chunk":
        return this.onChunk(message);
      case "stopped":
        if (this.session?.id === message.session && this.session.phase === "stopping") this.finishStop(this.session);
        return;
      case "notice":
        if (message.kind === "guest_outgoing" && this.session?.managed) {
          this.session.unsafe = true;
          if (this.session.phase === "live") this.stopLive(this.session);
        }
        this.notice = { kind: message.kind, ...(message.code === undefined ? {} : { code: message.code }), at: Date.now() };
    }
  }

  private async onSessionStart(event: SessionStart): Promise<void> {
    const previous = this.session;
    if (previous && previous.phase !== "closed") {
      // One live session per page. A new one while the old is still stopping ends the old one
      // (the page core must not wait for it); the same session again is ignored.
      if (previous.phase !== "stopping" || previous.id === event.session) return;
      this.finishStop(previous);
    }
    this.notice = null; // a new call: what the last one said is stale
    const config = await this.fetchConfig();
    const session: Session = {
      id: event.session,
      platform: event.platform,
      mode: "ask",
      exclude: [],
      phase: "gate",
      buffer: [],
      bufferedFrom: event.started_at,
      bufferedBytes: 0,
      bufferedEvents: 0,
      title: event.title,
      code: event.meeting_code,
      // A platform that never names its calls (Telemost, Zoom) has nothing to wait for.
      titleKnown: event.title.trim() !== "" || !platformHasTitle(event.platform),
      consented: false,
      start: event,
      configKnown: false,
      gateSince: Date.now(),
      banner: null,
      timers: [],
    };
    this.session = session;
    if (config === "unknown") {
      // Not a "no": the background is slow (a cold service worker). The call is recorded into the
      // buffer, nothing leaves the page, and the config is asked for again; it decides when it comes.
      if (event.platform !== "telemost") this.startBuffering(session, event);
      this.retryConfig(session, CONFIG_RETRY_START_MS);
      return;
    }
    if (!this.applyConfig(session, config)) return this.deny(session, session.why ?? "unpaired");
    this.applyStartPolicy(session);
  }

  private applyStartPolicy(session: Session): void {
    if (session.chooser) {
      session.phase = "pending";
      if (session.managed) this.toPage({ cmd: "remote_only", session: session.id });
      return;
    }
    if (!session.captureAllowed) this.startBuffering(session, session.start);
    this.armTitleWait(session);
  }

  /** Takes the config's mode and exclude list; false (with `why` set) when the call must not be
   *  recorded at all: not paired, platform off, or excluded by its code or title. */
  private applyConfig(session: Session, config: ConfigReply | null): boolean {
    const entry = config?.platforms[session.platform];
    session.mode = entry && MODES.includes(entry.start) ? (entry.start as StartMode) : "ask";
    session.exclude = config?.exclude ?? [];
    session.chooser = entry?.choose_recorder === true;
    session.managed = config?.recorder;
    session.configKnown = true;
    session.why = !config?.paired ? "unpaired" : !entry?.enabled ? "disabled" : this.excludedNow(session) ? "excluded" : undefined;
    if (session.managed && (session.platform !== "telemost" || session.managed.code !== session.code)) {
      session.why = "disabled";
    }
    return session.why === undefined;
  }

  /** The page may record; audio and events wait in the buffer for at most 10 minutes, counted from
   *  the call's start. `ext_version` is stamped here: the page has no extension API. */
  private startBuffering(session: Session, event: SessionStart): void {
    session.captureAllowed = true;
    this.toPage({ cmd: "allow", session: session.id, allow: true });
    this.bufferEvent(session, { ...event, ext_version: this.runtime.version });
    const waited = Math.max(0, Date.now() - event.started_at);
    session.timers.push(setTimeout(() => this.onDeadline(session), Math.max(0, MAX_BUFFER_MS - waited)));
  }

  /** The gate opens when the title is known, or `TITLE_WAIT_MS` after the start without it. */
  private armTitleWait(session: Session): void {
    if (session.titleKnown) return this.openGate(session);
    const left = TITLE_WAIT_MS - (Date.now() - session.gateSince);
    if (left <= 0) return this.openGate(session);
    session.timers.push(setTimeout(() => this.openGate(session), left));
  }

  private retryConfig(session: Session, delay: number): void {
    session.timers.push(
      setTimeout(() => {
        void this.fetchConfig().then((config) => {
          if (this.session !== session || session.phase !== "gate" || this.dead) return;
          if (config === "unknown") return this.retryConfig(session, Math.min(CONFIG_RETRY_MAX_MS, delay * 2));
          if (this.applyConfig(session, config)) return this.applyStartPolicy(session);
          // Nothing was forwarded yet: drop the buffer and stop the page's recorders.
          this.close(session, session.why ?? "unpaired", true);
        });
      }, delay),
    );
  }

  private onEvent(event: ProtocolEvent): void {
    const session = this.session;
    if (!session || session.phase === "closed" || session.phase === "stopping") return;
    if (event.type === "title" && typeof event.title === "string") {
      session.title = event.title;
      session.titleKnown ||= event.title.trim() !== "";
      // A call begun on the new-meeting page learns its code later: the exclude list matches it too.
      if (!session.code && typeof event.meeting_code === "string") session.code = event.meeting_code;
      // The title that matched is not forwarded either.
      if (this.excludedNow(session)) return this.exclude(session);
    }
    if (event.type === "session_end") return this.onSessionEnd(session, event);
    if (event.type === "directory" && session.managed) {
      for (const entry of (event as Directory).entries) {
        if (!entry.is_self) continue;
        session.selfName = entry.name;
        if (entry.name !== session.managed.name) {
          session.unsafe = true;
          if (session.phase === "live") this.stopLive(session);
          return;
        }
      }
    }
    if (session.managed && event.type === "stream_added" && event.kind !== "lane") return;
    if (session.phase === "live") this.forwardEvent(session, event);
    else if (session.chooser || !session.captureAllowed) {
      if (event.type === "directory") {
        const directory = session.choiceDirectory ??= new Map();
        for (const entry of (event as Directory).entries) {
          if (directory.has(entry.participant) || directory.size < 512) directory.set(entry.participant, entry);
        }
      } else if (event.type === "activity") session.choiceActivity = event as Activity;
    } else this.bufferEvent(session, event);
    if (event.type === "title" && session.titleKnown && session.phase === "gate") this.openGate(session);
  }

  private bufferEvent(session: Session, event: ProtocolEvent): void {
    session.buffer.push({ kind: "event", event });
    session.bufferedBytes += JSON.stringify(event).length;
    if (++session.bufferedEvents > MAX_BUFFER_EVENTS || session.bufferedBytes > MAX_BUFFER_BYTES) {
      this.close(session, "overflow", true);
    }
  }

  private onChunk(message: Extract<PageToRelay, { type: "chunk" }>): void {
    const session = this.session;
    if (!session || !session.captureAllowed || session.id !== message.session) return;
    const chunk: ChunkMessage = { kind: "chunk", ...message };
    if (session.phase === "live" || session.phase === "stopping") {
      this.send(chunk);
    } else if (session.phase === "gate" || session.phase === "pending") {
      session.buffer.push({ kind: "chunk", message: chunk });
      session.bufferedBytes += message.data.length;
      // Bounded by time, by size and by count; past any of them the recording stops for good.
      if (message.t - session.bufferedFrom > MAX_BUFFER_MS || session.bufferedBytes > MAX_BUFFER_BYTES) {
        this.close(session, "overflow", true);
      }
    }
  }

  private onSessionEnd(session: Session, event: ProtocolEvent): void {
    // The call is over. A session that was only ever allowed to listen (`ask` / `manual` without
    // a yes) leaves nothing behind. Otherwise it ends as the page says.
    if (session.phase === "gate") {
      if (session.mode !== "always" && !session.consented) return this.close(session, "ended", false);
      this.openGate(session);
    }
    if (session.phase === "live") {
      this.forwardEvent(session, event);
      this.close(session, "ended", false);
    } else if (session.phase !== "closed") {
      this.close(session, "ended", false);
    }
  }

  // ---- the gate and the consent -------------------------------------------------------

  private excludedNow(session: Session): boolean {
    return isExcluded(session.exclude, session.title, session.code);
  }

  /** The title is known (or 10 s passed, or the call ended): the exclude check decides, then the mode. */
  private openGate(session: Session): void {
    if (session.phase !== "gate" || !session.configKnown) return;
    if (this.excludedNow(session)) return this.exclude(session);
    if (session.mode === "always" || session.consented) return this.goLive(session);
    session.phase = "pending";
    if (session.mode === "ask") {
      this.setTabState("consent");
      this.showAskBanner(session);
    }
  }

  private showAskBanner(session: Session): void {
    try {
      session.banner = this.showBanner({
        doc: this.win.document,
        language: this.win.navigator.language,
        platform: session.platform,
        onDecision: ({ decision, always }) => {
          session.banner = null;
          if (session.phase !== "pending") return;
          if (decision !== "yes") return this.close(session, "declined", true);
          this.goLive(session);
          // After the recording started: the daemon-side switch can fail without costing audio.
          if (always) this.send({ kind: "set_platform_start", platform: session.platform, start: "always" });
        },
      });
    } catch (error) {
      // No banner means no way to ask: do not record.
      this.log("consent banner failed", error);
      this.close(session, "declined", true);
    }
  }

  private onDeadline(session: Session): void {
    if (session.phase === "gate" || session.phase === "pending") this.close(session, "timeout", true);
  }

  private goLive(session: Session): void {
    this.clearTimers(session);
    session.banner?.close();
    session.banner = null;
    const buffered = session.buffer;
    session.buffer = [];
    session.phase = "live";
    this.setTabState("recording");
    const events = buffered.flatMap((item) => (item.kind === "event" ? [item.event] : []));
    for (const batch of splitBySize(events, FLUSH_BATCH_CHARS)) this.send({ kind: "events", session: session.id, events: batch });
    for (const item of buffered) if (item.kind === "chunk") this.send(item.message);
    if (session.mode !== "always" && !session.managed) {
      const consent: Consent = {
        type: "consent",
        t: Date.now(),
        mode: session.mode,
        decision: "yes",
        buffered_from: session.bufferedFrom,
      };
      this.forwardEvent(session, consent);
    }
  }

  private startChoice(session: Session, role: "guest" | "personal", attempt: string): void {
    const url = telemostRoomUrl(this.win.location.href) ?? telemostRoomUrl(session.start.url);
    if (!url) return;
    const t = Date.now();
    session.bufferedFrom = t;
    session.mode = "manual";
    session.captureAllowed = true;
    this.bufferEvent(session, {
      ...session.start, url, title: session.title, started_at: t, ext_version: this.runtime.version,
      recording_role: role, recording_attempt: attempt,
    });
    if (session.choiceDirectory?.size) {
      this.bufferEvent(session, { type: "directory", t, entries: [...session.choiceDirectory.values()] });
    }
    if (session.choiceActivity) this.bufferEvent(session, { ...session.choiceActivity, t });
    this.goLive(session);
    this.toPage({ cmd: "allow", session: session.id, allow: true });
  }

  // ---- ending -------------------------------------------------------------------------

  /** A live recording is stopped on the user's word (or by a late exclude match): the page
   *  finishes its recorders, their last chunks still go out, then `session_end user_stop`. */
  private stopLive(session: Session): void {
    session.phase = "stopping";
    this.toPage({ cmd: "stop", session: session.id });
    session.timers.push(setTimeout(() => this.finishStop(session), STOP_ACK_TIMEOUT_MS));
  }

  private finishStop(session: Session): void {
    if (session.phase !== "stopping") return;
    this.forwardEvent(session, { type: "session_end", t: Date.now(), reason: "user_stop" satisfies EndReason });
    this.close(session, "stopped", false);
    if (session.chooser && !session.managed) {
      this.toPage({ cmd: "prepare", session: session.id });
    }
  }

  /** The meeting matches the exclude list. Before the first forward nothing ever leaves. A live
   *  recording ends at once as `user_stop`: the page is told to stop, no further chunk is
   *  forwarded (the recorders' last chunks cover the time around the match), and the rest is
   *  dropped. What was forwarded before the match stays in the daemon: it cannot be recalled. */
  private exclude(session: Session): void {
    if (session.phase === "live") {
      this.forwardEvent(session, { type: "session_end", t: Date.now(), reason: "user_stop" satisfies EndReason });
      this.close(session, "stopped", true);
    } else {
      this.close(session, "excluded", true);
    }
  }

  private deny(session: Session, why: ClosedWhy): void {
    this.toPage({ cmd: "allow", session: session.id, allow: false });
    this.close(session, why, false);
  }

  /** Nothing more is forwarded. `stopPage`: the page's recorders stop and the buffer is dropped. */
  private close(session: Session, why: ClosedWhy, stopPage: boolean): void {
    this.clearTimers(session);
    session.banner?.close();
    session.banner = null;
    session.buffer = [];
    session.phase = "closed";
    session.why = why;
    if (stopPage) this.toPage({ cmd: "stop", session: session.id });
    this.setTabState(null);
  }

  private clearTimers(session: Session): void {
    for (const timer of session.timers) clearTimeout(timer);
    session.timers = [];
  }

  private onPageHide(): void {
    const session = this.session;
    if (!session) return;
    if (session.phase === "live" || session.phase === "stopping") {
      this.forwardEvent(session, { type: "session_end", t: Date.now(), reason: "page_closed" satisfies EndReason });
    }
    if (session.phase !== "closed") this.close(session, "ended", false);
  }

  // ---- talking out --------------------------------------------------------------------

  private forwardEvent(session: Session, event: ProtocolEvent): void {
    this.send({ kind: "events", session: session.id, events: [event] });
  }

  private setTabState(state: TabState | null): void {
    if (this.tabState === state) return;
    this.tabState = state;
    this.send({ kind: "tab_state", state });
  }

  /** Hands a message to the background. Messages go out at once and in order; one the background
   *  did not take (its service worker is restarting) is retried with backoff, and while a retry is
   *  pending later messages wait behind it, so a stream's chunks keep their order and no chunk is lost
   *  to a passing hiccup. Only an orphaned content script (the extension was reloaded) stops it all. */
  private send(message: ToBackground): void {
    if (this.dead) return;
    if (this.runtime.isAlive && !this.runtime.isAlive()) return this.die("the extension was reloaded or removed");
    let size: number;
    if (message.kind === "chunk") {
      if (this.lostStreams.get(message.session)?.has(message.stream)) return; // sticky: a gap ruins the stream
      size = message.data.length;
      if (this.outboxChars + size > SEND_QUEUE_MAX_CHARS) return this.refuseStream(message);
    } else {
      size = JSON.stringify(message).length;
    }
    this.outbox.push({ n: this.sentCount++, message, size });
    this.outboxChars += size;
    this.pump();
  }

  /** The send queue is full: this stream loses its audio from here on, and the daemon is told. */
  private refuseStream(chunk: ChunkMessage): void {
    const lost = this.lostStreams.get(chunk.session) ?? new Set<string>();
    this.lostStreams.set(chunk.session, lost);
    lost.add(chunk.stream);
    this.log(`send queue full: audio of stream ${chunk.stream} is lost from chunk ${chunk.seq} on`);
    const marker: ProtocolEvent = {
      type: "raw",
      t: Date.now(),
      kind: "lost_audio",
      data: { reason: "relay_queue_full", stream: chunk.stream, first_seq: chunk.seq },
    };
    this.send({ kind: "events", session: chunk.session, events: [marker] });
  }

  private pump(): void {
    while (!this.dead && this.retryTimer === null && this.outbox.length > 0) this.dispatch(this.outbox.shift()!);
  }

  private dispatch(item: Outgoing): void {
    let delivery: Promise<unknown>;
    try {
      delivery = this.runtime.sendMessage(item.message);
    } catch (error) {
      // An orphaned content script (extension reloaded or updated mid-call): the call throws at once.
      return this.die(error);
    }
    delivery.then(
      () => {
        this.outboxChars -= item.size;
        this.retryMs = 0;
      },
      (error: unknown) => {
        if (this.dead) return;
        if (isOrphaned(error) || this.runtime.isAlive?.() === false) return this.die(error);
        this.retrying.push(item);
        if (this.retryTimer !== null) return;
        if (this.retryMs === 0) this.log("background unreachable, retrying", error);
        this.retryMs = Math.min(SEND_RETRY_MAX_MS, this.retryMs ? this.retryMs * 2 : SEND_RETRY_START_MS);
        this.retryTimer = setTimeout(() => {
          this.retryTimer = null;
          // What failed goes first, in its original order, then what queued up meanwhile.
          const again = this.retrying.splice(0).sort((a, b) => a.n - b.n);
          this.outbox.unshift(...again);
          this.pump();
        }, this.retryMs);
      },
    );
  }

  /** The extension was reloaded under this page. Nothing can reach the background any more:
   *  tell the page to stop its recorders (they would encode into nothing), stop everything here,
   *  and go silent. Logged once. A reload of the page brings the new content scripts. */
  private die(reason: unknown): void {
    if (this.dead) return;
    this.dead = true;
    this.outbox.length = 0;
    this.retrying.length = 0;
    this.outboxChars = 0;
    if (this.retryTimer !== null) clearTimeout(this.retryTimer);
    this.retryTimer = null;
    this.log("pleed: the extension was reloaded; recording of this page stopped. Reload the page.", reason);
    const session = this.session;
    if (session && session.phase !== "closed") {
      this.clearTimers(session);
      session.banner?.close();
      session.banner = null;
      session.buffer = [];
      session.phase = "closed";
      session.why = "ended";
      this.toPage({ cmd: "stop", session: session.id });
    }
  }

  private toPage(message: RelayToPage): void {
    this.win.postMessage(toPage(message), "*");
  }

  /** The platform settings. `"unknown"` when the background did not answer (in time, or sensibly):
   *  ask again later. `null` only when this content script is orphaned. */
  private async fetchConfig(): Promise<ConfigReply | "unknown" | null> {
    if (this.dead) return null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    try {
      const reply = await Promise.race([
        this.runtime.sendMessage({ kind: "get_config" }),
        new Promise<null>((resolve) => (timer = setTimeout(() => resolve(null), CONFIG_TIMEOUT_MS))),
      ]);
      return isConfigReply(reply) ? reply : "unknown";
    } catch (error) {
      if (isOrphaned(error) || this.runtime.isAlive?.() === false) {
        this.die(error);
        return null;
      }
      this.log("no config from the background yet", error);
      return "unknown";
    } finally {
      clearTimeout(timer);
    }
  }
}

function isOrphaned(error: unknown): boolean {
  return /context invalidated/i.test(error instanceof Error ? error.message : String(error));
}

function isConfigReply(value: unknown): value is ConfigReply {
  if (typeof value !== "object" || value === null) return false;
  const reply = value as Partial<ConfigReply>;
  return typeof reply.paired === "boolean" && typeof reply.platforms === "object" && reply.platforms !== null && Array.isArray(reply.exclude);
}

// Entry of relay.js. Not started under test (no extension runtime there).
if (typeof chrome !== "undefined" && chrome.runtime?.id) {
  new Relay({
    win: window,
    runtime: {
      id: chrome.runtime.id,
      origin: chrome.runtime.getURL(""),
      version: chrome.runtime.getManifest().version,
      isAlive: () => {
        try {
          return Boolean(chrome.runtime?.id);
        } catch {
          return false;
        }
      },
      sendMessage: (message) => chrome.runtime.sendMessage(message),
      onMessage: chrome.runtime.onMessage,
    },
  }).start();
}
