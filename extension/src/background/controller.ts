/**
 * The background's brain: connection state, the outbox drain with backoff, badge, and the
 * handling of messages from the pages and the popup. `index.ts` only wires browser events
 * to it, so everything here runs under test without a browser.
 */

import {
  stateFromError,
  stateFromHealth,
  type DaemonClient,
  type DaemonState,
  type ExtensionConfig,
} from "./api";
import { badgeFor, type Badge } from "./badge";
import { Outbox } from "./outbox";
import {
  enabledPlatforms,
  loadAuth,
  loadConfig,
  refreshConfig,
  withPlatformStart,
  type Auth,
  type KeyValueStore,
} from "./settings";
import {
  base64ToBytes,
  isPageSessionReply,
  type ConfigReply,
  type OkReply,
  type StatusReply,
  type TabState,
  type ToBackground,
} from "../shared/messages";
import { DAEMON_KIND, originKind, platformOfUrl } from "../shared/permissions";
import type { StartMode } from "../shared/protocol";
import type { Lang } from "../popup/i18n";

export interface ControllerDeps {
  local: KeyValueStore;
  /** Survives a service-worker restart, not a browser restart. */
  session: KeyValueStore;
  outbox: Outbox;
  makeClient(auth: Auth): DaemonClient;
  render(badge: Badge): void | Promise<void>;
  /** The manifest's host permissions the browser has not granted (`shared/permissions.ts`). Without
   *  it nothing is ever missing. */
  missingOrigins?: () => Promise<string[]>;
  lang: Lang;
  /** Asks the relay of one frame of a tab which session its document owns (`page_session`): the
   *  frame that reported the tab's session (the top frame for Meet, an iframe for Telemost and Zoom).
   *  Rejects when that frame has no relay (it left the call page). Without it a loading tab counts
   *  as gone. */
  askTab?: (tabId: number, frameId: number) => Promise<unknown>;
  /** Installs an update the browser holds back and restarts the extension (`runtime.reload`). */
  applyUpdate?: () => void;
  now?: () => number;
  schedule?: (callback: () => void, ms: number) => unknown;
}

/** After a tab starts loading, how long to wait for its `complete` before asking its relay anyway. */
export const TAB_SETTLE_MS = 2000;

const KINDS = ["ok", "unpaired", "unreachable", "protocol", "forbidden", "error"];
const isDaemonState = (value: unknown): value is DaemonState =>
  typeof value === "object" && value !== null && KINDS.includes((value as { kind?: unknown }).kind as string);

const isStartMode = (value: unknown): value is StartMode => value === "always" || value === "ask" || value === "manual";

const TAB_STATES = "tabStates";
const DAEMON_STATE = "daemonState";
/** The browser has a newer version ready and waits for us to take it (`runtime.onUpdateAvailable`). */
const UPDATE_READY = "updateReady";
/** Tab id -> sessions of that tab whose `session_end` has not come yet. */
const OPEN_SESSIONS = "openSessions";
/** Sessions whose `session_end` was seen (oldest first, bounded): a relay retry can deliver events
 *  of a session after its end, and those must not make the tab's session look open again. */
const ENDED_SESSIONS = "endedSessions";
const ENDED_SESSIONS_MAX = 50;
/** Session id -> the frame of its tab that owns it (the frame its first event came from): the frame
 *  to ask about it. Only events that open an open session set it, so a late message from a frame
 *  being torn down, or a top-frame relay's `tab_state`, never redirects the check. */
const SESSION_FRAMES = "sessionFrames";
/** Sessions the daemon has stored audio of (oldest first, bounded). REC is shown for these only: a session
 *  that merely started proves nothing about sound arriving. */
const AUDIO_SESSIONS = "audioSessions";
const AUDIO_SESSIONS_MAX = 50;
/** The missing host permissions as last computed, and the origins granted since (so the hint
 *  «reload the call tabs» survives the popup closing during the browser's permission prompt and a
 *  background restart). */
const MISSING_ORIGINS = "missingOrigins";
const RELOAD_ORIGINS = "reloadOrigins";

export class Controller {
  daemon: DaemonState;
  private auth: Auth;
  private api: DaemonClient;
  private config: ExtensionConfig;
  private tabs: Record<string, TabState>;
  private openSessions: Record<string, string[]>;
  private endedSessions: string[];
  private sessionFrames: Record<string, number>;
  private missing: string[];
  private reload: string[];
  private audioSessions: string[] = [];
  private updateReady = false;
  private permSeq = 0;
  private notBefore = 0; // no upload attempt before this time (backoff)
  private retryScheduled = false;
  /** Tab id -> the latest pending check after a `loading` (a newer `loading` makes older timers moot). */
  private readonly tabChecks = new Map<number, number>();
  private tabCheckCounter = 0;
  private readonly now: () => number;
  private readonly schedule: (callback: () => void, ms: number) => unknown;

  private constructor(
    private readonly deps: ControllerDeps,
    auth: Auth,
    config: ExtensionConfig,
    tabs: Record<string, TabState>,
    daemon: DaemonState,
    openSessions: Record<string, string[]>,
    endedSessions: string[],
    sessionFrames: Record<string, number>,
    missing: string[],
    reload: string[],
  ) {
    this.missing = missing;
    this.reload = reload;
    this.auth = auth;
    this.sessionFrames = sessionFrames;
    this.openSessions = openSessions;
    this.endedSessions = endedSessions;
    this.daemon = auth.token ? daemon : { kind: "unpaired" };
    this.api = deps.makeClient(auth);
    this.config = config;
    this.tabs = tabs;
    this.now = deps.now ?? Date.now;
    this.schedule = deps.schedule ?? ((callback, ms) => setTimeout(callback, ms));
  }

  static async create(deps: ControllerDeps): Promise<Controller> {
    const [auth, config, stored] = await Promise.all([
      loadAuth(deps.local),
      loadConfig(deps.local),
      deps.session.get([TAB_STATES, DAEMON_STATE, OPEN_SESSIONS, ENDED_SESSIONS, SESSION_FRAMES, MISSING_ORIGINS, RELOAD_ORIGINS, UPDATE_READY, AUDIO_SESSIONS]),
    ]);
    const tabs = (stored[TAB_STATES] ?? {}) as Record<string, TabState>;
    const open = (stored[OPEN_SESSIONS] ?? {}) as Record<string, string[]>;
    const ended = Array.isArray(stored[ENDED_SESSIONS]) ? (stored[ENDED_SESSIONS] as string[]) : [];
    // The last known state, so the badge does not flash `!` on every service-worker start; when
    // nothing is known yet (browser just started) assume fine until the first check says otherwise.
    const daemon = isDaemonState(stored[DAEMON_STATE]) ? stored[DAEMON_STATE] : ({ kind: "ok" } as DaemonState);
    const frames = (stored[SESSION_FRAMES] ?? {}) as Record<string, number>;
    const strings = (value: unknown) => (Array.isArray(value) ? value.filter((x): x is string => typeof x === "string") : []);
    const controller = new Controller(deps, auth, config, tabs, daemon, open, ended, frames, strings(stored[MISSING_ORIGINS]), strings(stored[RELOAD_ORIGINS]));
    controller.updateReady = stored[UPDATE_READY] === true;
    controller.audioSessions = strings(stored[AUDIO_SESSIONS]);
    deps.outbox.onAudioStored = (sid) => void controller.audioStored(sid).catch((error) => console.warn("pleed: audio state not saved:", error));
    await controller.refreshPermissions(false);
    await controller.render();
    return controller;
  }

  // ---- messages --------------------------------------------------------------------------

  async handle(message: ToBackground, tabId?: number, frameId?: number, senderUrl?: string): Promise<unknown> {
    switch (message.kind) {
      case "events": {
        await this.pageReportedIn(senderUrl);
        await this.deps.outbox.enqueueEvents(message.session, message.events);
        if (tabId !== undefined) await this.trackSession(tabId, message.session, message.events.some((e) => e.type === "session_end"), frameId);
        void this.kick();
        return { ok: true } satisfies OkReply;
      }
      case "chunk": {
        const stored = await this.deps.outbox.enqueueChunk(
          message.session,
          message.stream,
          message.seq,
          message.t,
          base64ToBytes(message.data),
        );
        if (!stored) await this.render();
        void this.kick();
        return { ok: stored, refused: !stored } satisfies OkReply;
      }
      case "tab_state": {
        await this.pageReportedIn(senderUrl);
        if (tabId !== undefined) await this.setTabState(tabId, message.state);
        return { ok: true } satisfies OkReply;
      }
      case "get_config": {
        await this.pageReportedIn(senderUrl); // a call page loaded: its content script runs
        if (this.auth.token) await this.refreshConfig().catch(() => undefined);
        return {
          paired: this.auth.token !== null,
          platforms: this.config.platforms,
          exclude: this.config.exclude,
        } satisfies ConfigReply;
      }
      case "set_platform_start":
        return { ok: await this.setPlatformStart(message.platform, message.start, senderUrl) } satisfies OkReply;
      case "dismiss_reload":
        await this.setReload([]);
        return { ok: true } satisfies OkReply;
      case "get_status":
        await this.refreshPermissions(); // the user may have changed them since the last event
        return this.status();
      case "auth_changed": {
        this.auth = await loadAuth(this.deps.local);
        this.api = this.deps.makeClient(this.auth);
        this.notBefore = 0;
        await this.checkDaemon();
        void this.kick();
        return { ok: true } satisfies OkReply;
      }
    }
  }

  /**
   * «Always record <platform>» from the consent banner: the same edit as the popup's platform
   * switch (fresh settings from the daemon, one field changed, PUT, refresh the cached config).
   * Never throws: a daemon that is down, a missing pairing or a rejected PUT only costs the
   * preference (the next call asks again), never the recording that was just allowed.
   */
  private async setPlatformStart(platform: unknown, start: unknown, senderUrl: string | undefined): Promise<boolean> {
    if (typeof platform !== "string" || !isStartMode(start)) return false;
    // A page may only change the platform it runs on (a content script's claim is not enough).
    if (platformOfUrl(senderUrl) !== platform) {
      console.warn(`pleed: ignored set_platform_start for ${platform} from ${senderUrl ?? "an unknown page"}`);
      return false;
    }
    try {
      if (!this.auth.token) throw new Error("not paired");
      const body = withPlatformStart(await this.api.settings(), platform, start);
      if (!body) throw new Error(`unknown platform ${platform}`);
      await this.api.putSettings(body);
      await this.refreshConfig().catch(() => undefined); // the preference is saved either way
      return true;
    } catch (error) {
      console.warn(`pleed: could not switch ${platform} to start=${start}:`, error);
      return false;
    }
  }

  status(): StatusReply {
    return {
      daemon: this.daemon,
      paired: this.auth.token !== null,
      lostAudio: this.deps.outbox.lostAudioSessions().length > 0,
      recording: this.recordingTabs().stored,
      audioSessions: this.audioSessions,
      pendingBytes: this.deps.outbox.bytes(),
      pendingItems: this.deps.outbox.pendingCount(),
      droppedItems: this.deps.outbox.droppedCount(),
      unknownSessionItems: this.deps.outbox.unknownSessionCount(),
      missingOrigins: this.missing,
      reloadOrigins: this.reload,
    };
  }

  /** Recomputes the missing host permissions (startup, `permissions.onAdded/onRemoved`, the popup's
   *  ask) and redraws the badge when they changed. An origin that stopped being missing is remembered
   *  as granted-but-not-reloaded (`reloadOrigins`) until the user dismisses it or a page of that site
   *  reports in; an origin that is missing again is forgotten there. Never throws. */
  async refreshPermissions(render = true): Promise<void> {
    const seq = ++this.permSeq;
    let next: string[];
    try {
      next = (await this.deps.missingOrigins?.()) ?? [];
    } catch (error) {
      console.warn("pleed: could not read the granted permissions:", error);
      return;
    }
    if (seq !== this.permSeq) return; // a newer check started meanwhile and will say the last word
    if (JSON.stringify(next) === JSON.stringify(this.missing)) return;
    const granted = this.missing.filter((origin) => !next.includes(origin));
    this.missing = next;
    // Never the daemon's origin: no tab needs a reload for it.
    const reload = [...new Set([...this.reload, ...granted])].filter((origin) => !next.includes(origin) && originKind(origin) !== DAEMON_KIND);
    await this.deps.session.set({ [MISSING_ORIGINS]: next });
    await this.setReload(reload);
    if (render) await this.render();
  }

  private async setReload(origins: string[]): Promise<void> {
    if (JSON.stringify(origins) === JSON.stringify(this.reload)) return;
    this.reload = origins;
    await this.deps.session.set({ [RELOAD_ORIGINS]: origins });
  }

  /** A page of a call site reports in, so its content script runs: that site no longer needs a reload. */
  private async pageReportedIn(senderUrl: string | undefined): Promise<void> {
    if (this.reload.length === 0) return;
    const platform = platformOfUrl(senderUrl);
    if (platform === null) return;
    await this.setReload(this.reload.filter((origin) => originKind(origin) !== platform));
  }

  // ---- connection ------------------------------------------------------------------------

  /** Asks the daemon who it is and whether our token works; refreshes the cached config. */
  async checkDaemon(): Promise<void> {
    if (!this.auth.token) return this.setDaemon({ kind: "unpaired" });
    try {
      const state = stateFromHealth(await this.api.health());
      if (state.kind !== "ok") return await this.setDaemon(state);
      await this.refreshConfig(); // also proves the token is still good
      await this.setDaemon(state);
    } catch (error) {
      await this.setDaemon(stateFromError(error));
    }
  }

  /** Uploads what is queued, unless a backoff is running. */
  async kick(): Promise<void> {
    const { outbox } = this.deps;
    if (outbox.pendingCount() === 0 || this.now() < this.notBefore) return;
    if (!this.auth.token) return this.setDaemon({ kind: "unpaired" });
    try {
      await outbox.drain(this.api);
      this.notBefore = 0;
      if (this.daemon.kind !== "ok") await this.checkDaemon();
      else await this.render(); // lost-audio flags may have cleared
    } catch (error) {
      const state = stateFromError(error);
      await this.setDaemon(state);
      const delay = outbox.retryDelayMs();
      this.notBefore = this.now() + delay;
      if (state.kind === "unreachable" || state.kind === "error") this.scheduleRetry(delay);
    }
  }

  /** A newer version is ready. Installing it restarts the extension, and a content script of a running
   *  call would lose its background in mid-sentence, so it waits until no call is being recorded. (With
   *  no listener for the event Firefox installs at once, call or no call.) */
  async updateAvailable(): Promise<void> {
    this.updateReady = true;
    await this.deps.session.set({ [UPDATE_READY]: true });
    await this.updateWhenIdle();
  }

  private async updateWhenIdle(): Promise<void> {
    // A blocked tab records nothing (and the update may be what it needs), so it does not hold one back.
    if (!this.updateReady || Object.values(this.tabs).some((state) => state !== "blocked") || Object.keys(this.openSessions).length > 0) return;
    this.updateReady = false; // once: the reload ends this instance
    await this.deps.session.set({ [UPDATE_READY]: false });
    this.deps.applyUpdate?.();
  }

  /** Every minute (alarm): a service worker may have been asleep through the backoff timer. */
  async tick(): Promise<void> {
    await this.updateWhenIdle();
    if (this.daemon.kind !== "ok" || this.deps.outbox.pendingCount() > 0) {
      this.notBefore = 0;
      await this.checkDaemon();
      await this.kick();
    }
  }

  private scheduleRetry(delay: number): void {
    if (this.retryScheduled) return;
    this.retryScheduled = true;
    this.schedule(() => {
      this.retryScheduled = false;
      void this.kick();
    }, delay);
  }

  private async refreshConfig(): Promise<void> {
    this.config = await refreshConfig(this.api, this.deps.local);
    await this.render();
  }

  // ---- badge -----------------------------------------------------------------------------

  async setTabState(tabId: number, state: TabState | null): Promise<void> {
    if (state === null) delete this.tabs[String(tabId)];
    else this.tabs[String(tabId)] = state;
    await this.deps.session.set({ [TAB_STATES]: this.tabs });
    await this.render();
  }

  /** The daemon has audio of this session: from now on its tab may show REC. */
  private async audioStored(sid: string): Promise<void> {
    if (this.audioSessions.includes(sid)) return;
    this.audioSessions = [...this.audioSessions, sid].slice(-AUDIO_SESSIONS_MAX);
    await this.deps.session.set({ [AUDIO_SESSIONS]: this.audioSessions });
    await this.render();
  }

  /** The tabs that say they record, split by whether the daemon has audio of their session. */
  private recordingTabs(): { stored: boolean; starting: boolean } {
    const tabs = Object.keys(this.tabs).filter((tab) => this.tabs[tab] === "recording");
    const stored = tabs.filter((tab) => (this.openSessions[tab] ?? []).some((sid) => this.audioSessions.includes(sid)));
    return { stored: stored.length > 0, starting: stored.length < tabs.length };
  }

  /** The tab was closed: its state goes, and a session it never ended gets `session_end page_closed`
   *  from here (the page's own `pagehide` message can be lost). */
  async forgetTab(tabId: number): Promise<void> {
    this.tabChecks.delete(tabId);
    if (String(tabId) in this.tabs) await this.setTabState(tabId, null);
    await this.endOpenSessions(tabId);
  }

  /** The frame that owns a session; a session whose frame is unknown is taken to be the top frame. */
  private frameOf(sid: string): number {
    return this.sessionFrames[sid] ?? 0;
  }

  /**
   * `tabs.onUpdated` said `status: "loading"`. That is not proof the document was replaced: Chrome
   * raises it for same-document navigations too (Meet rewrites its URL mid-call) and while frames
   * load. So nothing ends here; once the tab settles (`complete`, or `TAB_SETTLE_MS`) its relay is
   * asked which session it owns, and only what it no longer owns is ended (`checkTab`).
   */
  tabLoading(tabId: number): void {
    const key = String(tabId);
    if (!(key in this.tabs) && !this.openSessions[key]) return; // nothing to lose
    const check = ++this.tabCheckCounter;
    this.tabChecks.set(tabId, check);
    this.schedule(() => {
      if (this.tabChecks.get(tabId) === check) void this.checkTab(tabId);
    }, TAB_SETTLE_MS);
  }

  /** `tabs.onUpdated` said `status: "complete"`: a pending check runs now. */
  async tabComplete(tabId: number): Promise<void> {
    if (!this.tabChecks.has(tabId)) return;
    this.tabChecks.delete(tabId);
    await this.checkTab(tabId);
  }

  /** Asks the relay of every frame that owns an open session of the tab what it owns (the top frame
   *  when the tab has none). A frame with no relay (the tab left the call page, or the extension was
   *  reloaded under it), or one that does not answer sensibly, loses its sessions; when no frame
   *  answers, the tab's badge state goes too. A relay that answers keeps its own session; the badge
   *  takes the state the answering frames report. */
  private async checkTab(tabId: number): Promise<void> {
    const open = this.openSessions[String(tabId)] ?? [];
    const frames = [...new Set(open.map((sid) => this.frameOf(sid)))];
    if (frames.length === 0) frames.push(0);
    const replies = await Promise.all(
      frames.map(async (frame) => {
        try {
          return { frame, reply: this.deps.askTab ? await this.deps.askTab(tabId, frame) : null };
        } catch {
          return { frame, reply: null };
        }
      }),
    );
    const answers = replies.flatMap(({ frame, reply }) => (isPageSessionReply(reply) ? [{ frame, reply }] : []));
    if (answers.length === 0) return this.forgetTab(tabId);
    const states = answers.map(({ reply }) => reply.tabState);
    const state = (["blocked", "recording", "consent"] as const).find((s) => states.includes(s)) ?? null;
    if ((this.tabs[String(tabId)] ?? null) !== state) await this.setTabState(tabId, state);
    const kept = new Set(answers.flatMap(({ reply }) => (reply.session === null ? [] : [reply.session])));
    // A session ends unless the frame that owns it answered and still owns it.
    const answered = new Set(answers.map(({ frame }) => frame));
    await this.endSessions(
      tabId,
      open.filter((sid) => !(answered.has(this.frameOf(sid)) && kept.has(sid))),
    );
  }

  /** Ends every open session of the tab with `session_end page_closed`. */
  private async endOpenSessions(tabId: number): Promise<void> {
    await this.endSessions(tabId, this.openSessions[String(tabId)] ?? []);
  }

  /** Ends these open sessions of the tab with `session_end page_closed`. */
  private async endSessions(tabId: number, sessions: string[]): Promise<void> {
    const key = String(tabId);
    const open = this.openSessions[key];
    if (!open) return;
    const ending = open.filter((sid) => sessions.includes(sid));
    if (ending.length === 0) return;
    const rest = open.filter((sid) => !ending.includes(sid));
    if (rest.length > 0) this.openSessions[key] = rest;
    else delete this.openSessions[key];
    for (const sid of ending) delete this.sessionFrames[sid];
    this.endedSessions = [...this.endedSessions, ...ending.filter((sid) => !this.endedSessions.includes(sid))].slice(
      -ENDED_SESSIONS_MAX,
    );
    await this.deps.session.set({
      [OPEN_SESSIONS]: this.openSessions,
      [ENDED_SESSIONS]: this.endedSessions,
      [SESSION_FRAMES]: this.sessionFrames,
    });
    for (const sid of ending) {
      await this.deps.outbox.enqueueEvents(sid, [{ type: "session_end", t: this.now(), reason: "page_closed" }]);
    }
    void this.kick();
  }

  /** Which sessions a tab has open and in which frame (persisted: the service worker may restart
   *  mid-call). A session that ended is remembered and never tracked again. A frame's page owns one
   *  session at a time, so a new session ends the older ones of the same frame (the new document's
   *  relay never ends them); a session in another frame of the tab is left alone. The frame is set
   *  once, when the session opens, and never changes. */
  private async trackSession(tabId: number, sid: string, ended: boolean, frameId?: number): Promise<void> {
    const key = String(tabId);
    if (ended && !this.endedSessions.includes(sid)) {
      this.endedSessions = [...this.endedSessions, sid].slice(-ENDED_SESSIONS_MAX);
      await this.deps.session.set({ [ENDED_SESSIONS]: this.endedSessions });
    }
    if (!ended && this.endedSessions.includes(sid)) return; // a late delivery of an ended session
    if (!ended && !(this.openSessions[key] ?? []).includes(sid)) {
      const frame = frameId ?? 0;
      await this.endSessions(tabId, (this.openSessions[key] ?? []).filter((other) => this.frameOf(other) === frame));
    }
    const open = this.openSessions[key] ?? [];
    const has = open.includes(sid);
    if (!ended && has && frameId !== undefined && !(sid in this.sessionFrames)) {
      this.sessionFrames[sid] = frameId; // an older caller's session learns its frame
      await this.deps.session.set({ [SESSION_FRAMES]: this.sessionFrames });
    }
    if (ended === !has) return; // nothing changes
    const next = ended ? open.filter((s) => s !== sid) : [...open, sid];
    if (next.length > 0) this.openSessions[key] = next;
    else delete this.openSessions[key];
    if (ended) delete this.sessionFrames[sid];
    else if (frameId !== undefined) this.sessionFrames[sid] = frameId;
    await this.deps.session.set({ [OPEN_SESSIONS]: this.openSessions, [SESSION_FRAMES]: this.sessionFrames });
  }

  private async setDaemon(state: DaemonState): Promise<void> {
    this.daemon = state;
    await this.deps.session.set({ [DAEMON_STATE]: state });
    await this.render();
  }

  private async render(): Promise<void> {
    const states = Object.values(this.tabs);
    const { stored, starting } = this.recordingTabs();
    await this.deps.render(
      badgeFor(
        {
          daemon: this.daemon,
          lostAudio: this.deps.outbox.lostAudioSessions().length > 0,
          recording: stored,
          starting,
          blocked: states.includes("blocked"),
          waitingConsent: states.includes("consent"),
          permissionsMissing: this.missing.length > 0,
          allDisabled: enabledPlatforms(this.config).length === 0,
        },
        this.deps.lang,
      ),
    );
  }
}
