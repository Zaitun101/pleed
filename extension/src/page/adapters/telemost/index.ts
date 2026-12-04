/**
 * Yandex Telemost adapter (the call frame `/private-join/<room>` only). Telemost's web client gets
 * one server-side mix of every remote voice (`audio_AA`); who is audible comes from the goloom
 * signalling socket: the roster (`updateDescription`/`upsertDescription`) names the participants and
 * `slotsConfig` carries each slot's server voice-activity flag. So the remote mix is recorded as one
 * `mixed` lane with the VAD as its activity signal, and the daemon attributes speech after the call
 * (compensating the VAD's lag); what the signal does not name stays unattributed. Your own
 * microphone is recorded separately, as on Meet.
 *
 * Participant id = goloom participant id; its `sources` = that same id (what `activity` lists).
 * Nothing here may throw into the page: every hook is guarded and each kind of failure is logged
 * once. The `hello` frame (credentials, session secret) is read only through `selfOf`, which keeps
 * the id and the display name; nothing else of it is stored or emitted.
 */

import type { Adapter, AdapterContext } from "../types";
import type { Directory, EndReason } from "../../../shared/protocol";
import { MicFollower, senderAudioTrack } from "../common/mic";
import { hookWebSockets, type WsWindow } from "../../ws";
import {
  TELEMOST_HOSTS,
  TELEMOST_MIX,
  isGoloomUrl,
  isLeave,
  parseGoloom,
  roomOf,
  rosterOf,
  selfOf,
  slotCountOf,
  speakingOf,
} from "./goloom";

export const MIC_POLL_MS = 1000;
/** The mix is gone and no peer connection is (being) connected for this long: the call is over. */
export const NO_MEDIA_MS = 5000;
/** How long a new call waits for the core to finish closing the previous one. */
const END_WAIT_MS = 5000;
/** The server's extra audio sections (`audio_AB`…): never carry a voice, seen silent in the probe. */
const EXTRA_AUDIO_MID = /^audio_A[B-Z]$/;
/** Raw diagnostics seen before the session starts wait for it, within this bound. */
const BACKLOG_MAX = 50;

export interface TelemostWindow extends WsWindow {
  location: Pick<Location, "pathname">;
  addEventListener(type: "pagehide", listener: () => void): void;
}

export interface TelemostEnv {
  win: TelemostWindow;
  log?: (...args: unknown[]) => void;
}

export function createTelemostAdapter(env?: TelemostEnv): Adapter {
  let session: TelemostSession | null = null;
  return {
    platform: "telemost",
    matches: (loc) => (TELEMOST_HOSTS as readonly string[]).includes(loc.hostname) && loc.pathname.startsWith("/private-join/"),
    attach: (ctx) => {
      session = new TelemostSession(env ?? { win: window as unknown as TelemostWindow }, ctx);
      session.attach();
    },
    prepareAgain: () => session?.prepareAgain(),
  };
}

type DirectoryEntry = Directory["entries"][number];

/** The adapter's state on one page (one call at a time; a new call is a new session). */
class TelemostSession {
  private readonly win: TelemostWindow;
  private readonly log: (...args: unknown[]) => void;
  private readonly logged = new Set<string>();
  private readonly pcs = new Set<RTCPeerConnection>();
  private readonly mic: MicFollower;
  private readonly report = (kind: string, error: unknown) => {
    if (this.logged.has(kind)) return;
    this.logged.add(kind);
    this.log(`telemost: ${kind} failed`, error);
  };

  private active = false;
  /** The room the roster below belongs to. */
  private room = "";
  /** Participant id → display name (kept after `removeDescription`: the transcript needs names). */
  private readonly roster = new Map<string, string | undefined>();
  private self: { id: string; name?: string } | null = null;
  /** What the daemon was last sent per participant (JSON), so a directory event carries changes only. */
  private readonly sent = new Map<string, string>();
  /** The server's latest idea of who is speaking, and what the current mix lane was told. */
  private speaking: string[] = [];
  private told: string[] = [];
  private slotCount: number | null = null;
  private slotsReported: number | null = null;

  private mix: { stream: string; track: MediaStreamTrack } | null = null;
  private mixCount = 0;
  /** A live remote audio track that arrived while the mix was live: it takes over if the mix ends. */
  private standby: MediaStreamTrack | null = null;
  private readonly extraSeen = new Set<string>();
  private backlog: { t: number; kind: string; data: unknown }[] = [];
  private quietSince: number | null = null;
  /** Set when this adapter ended a call, until the core has closed it. */
  private waitingSince: number | null = null;
  private waiting: MediaStreamTrack[] = [];
  private waitTimer: ReturnType<typeof setInterval> | null = null;

  constructor(
    env: TelemostEnv,
    private readonly ctx: AdapterContext,
  ) {
    this.win = env.win;
    this.log = env.log ?? ((...args) => console.warn("[pleed]", ...args));
    this.mic = new MicFollower(ctx);
  }

  attach(): void {
    this.ctx.onPeerConnection((pc) => this.guard("peer connection", () => this.watch(pc)));
    hookWebSockets(this.win, (url) => (isGoloomUrl(url) ? this.openSocket() : null), this.log);
    this.win.addEventListener("pagehide", () => this.guard("pagehide", () => this.end("page_closed")));
    setInterval(() => this.guard("poll", () => this.everySecond()), MIC_POLL_MS);
  }

  private guard(kind: string, fn: () => void): void {
    try {
      fn();
    } catch (error) {
      this.report(kind, error);
    }
  }

  // ---- signalling socket ---------------------------------------------------------------

  /** A goloom socket opened: a new call (or a new room) starts from an empty roster; a reconnect
   *  during a call keeps what it knows (the server sends the snapshot again). A socket for another room while a
   *  call runs ends that call with `left`; the new room becomes a new session. */
  private openSocket() {
    const room = roomOf(this.win.location.pathname);
    if (this.active && room !== this.room) this.end("left"); // another room without a leaveRoom: the old call is over
    if (!this.active || room !== this.room) this.forgetCall(room);
    return {
      onMessage: (data: unknown) => this.guard("message", () => this.onMessage(data)),
      onSend: (data: unknown) => this.guard("send", () => this.onSend(data)),
    };
  }

  private forgetCall(room: string): void {
    this.room = room;
    this.roster.clear();
    this.self = null;
    this.sent.clear();
    this.speaking = [];
    this.told = [];
    this.slotCount = null;
    this.backlog = [];
  }

  private onMessage(data: unknown): void {
    const m = parseGoloom(data);
    if (!m) return;
    const roster = rosterOf(m);
    if (roster) {
      for (const entry of roster.upsert) this.roster.set(entry.id, entry.name ?? this.roster.get(entry.id));
      this.flushDirectory();
      return;
    }
    const speaking = speakingOf(m);
    if (speaking) {
      this.speaking = speaking;
      this.slotCount = slotCountOf(m);
      this.reportSlots();
      this.publishActivity();
    }
  }

  private onSend(data: unknown): void {
    const m = parseGoloom(data);
    if (!m) return;
    const self = selfOf(m);
    if (self) {
      this.self = self;
      this.flushDirectory();
    } else if (isLeave(m)) this.end("left");
  }

  // ---- peer connections ----------------------------------------------------------------

  private watch(pc: RTCPeerConnection): void {
    this.pcs.add(pc);
    pc.addEventListener("track", (event) =>
      this.guard("track", () => {
        if (event.track?.kind === "audio") this.onRemoteAudio(event.track, event.transceiver?.mid ?? null);
      }),
    );
  }

  private onRemoteAudio(track: MediaStreamTrack, mid: string | null): void {
    if (mid !== null && EXTRA_AUDIO_MID.test(mid)) {
      if (!this.extraSeen.has(mid)) {
        this.extraSeen.add(mid);
        this.raw("telemost.extra_audio", { mid });
      }
      return;
    }
    if (!this.active) {
      if (this.ctx.sessionId() !== null && this.waitingSince !== null) {
        // The previous call is still finishing its recorders: the core would hand back its session.
        this.waiting.push(track);
        this.waitForCore();
        return;
      }
      this.begin(track);
      return;
    }
    if (this.mix?.track === track) return;
    if (this.mix && this.mix.track.readyState !== "live") this.replaceMix(track);
    else this.standby = track;
  }

  /** Starts the new call once the core has closed the previous one (or after a bound). */
  private waitForCore(): void {
    if (this.waitTimer !== null) return;
    this.waitTimer = setInterval(
      () =>
        this.guard("track", () => {
          if (this.ctx.sessionId() !== null && this.ctx.now() - (this.waitingSince ?? 0) < END_WAIT_MS) return;
          if (this.waitTimer !== null) clearInterval(this.waitTimer);
          this.waitTimer = null;
          this.waitingSince = null;
          const tracks = this.waiting;
          this.waiting = [];
          for (const track of tracks) if (track.readyState === "live") this.onRemoteAudio(track, null);
        }),
      100,
    );
  }

  // ---- session -------------------------------------------------------------------------

  private begin(track: MediaStreamTrack): void {
    this.active = true;
    this.quietSince = null;
    this.waitingSince = null;
    this.mic.reset();
    this.mix = null;
    this.mixCount = 0;
    this.standby = null;
    this.told = [];
    this.slotsReported = null;
    this.sent.clear();
    this.ctx.startSession({ meeting_code: roomOf(this.win.location.pathname), title: "" });
    this.startMix(track);
    this.flushDirectory();
    for (const raw of this.backlog) this.ctx.emit({ type: "raw", t: raw.t, kind: raw.kind, data: raw.data });
    this.backlog = [];
    this.reportSlots();
    this.publishActivity();
    this.followMic();
  }

  prepareAgain(): void {
    if (this.active && this.mix?.track.readyState === "live") this.begin(this.mix.track);
  }

  private end(reason: EndReason): void {
    if (!this.active) return;
    this.active = false;
    this.mic.reset();
    this.mix = null;
    this.standby = null;
    this.speaking = [];
    this.told = [];
    this.extraSeen.clear();
    this.waitingSince = this.ctx.now();
    this.ctx.endSession(reason);
  }

  // ---- the mix lane --------------------------------------------------------------------

  private startMix(track: MediaStreamTrack): void {
    this.mixCount++;
    const stream = this.mixCount === 1 ? "mix" : `mix${this.mixCount}`;
    this.mix = { stream, track };
    this.ctx.recordTrack(stream, "lane", track, undefined, TELEMOST_MIX);
    track.addEventListener("ended", () => this.guard("mix", () => this.adoptStandby()));
  }

  /** The mix track ended and the page already has another one: record that as the next mix. */
  private adoptStandby(): void {
    const standby = this.standby;
    if (!this.active || !this.mix || this.mix.track.readyState === "live" || !standby || standby.readyState !== "live") return;
    this.standby = null;
    this.replaceMix(standby);
  }

  private replaceMix(track: MediaStreamTrack): void {
    const old = this.mix;
    if (old) this.ctx.stopTrack(old.stream);
    const changes = old && this.told.length > 0 ? [{ stream: old.stream, sources: [] as string[] }] : [];
    this.told = [];
    this.startMix(track);
    if (changes.length) this.ctx.emit({ type: "activity", t: this.ctx.now(), changes });
    this.publishActivity();
  }

  /** The speaking set the mix lane has not been told yet (only on change, stamped on arrival). */
  private publishActivity(): void {
    if (!this.active || !this.mix) return;
    const same = this.speaking.length === this.told.length && this.speaking.every((id, i) => id === this.told[i]);
    if (same) return;
    this.told = this.speaking;
    this.ctx.emit({ type: "activity", t: this.ctx.now(), changes: [{ stream: this.mix.stream, sources: [...this.speaking] }] });
  }

  /** Raw `telemost.slots {count}` when the number of slots changes: diagnoses the 12-slot limit. */
  private reportSlots(): void {
    if (!this.active || this.slotCount === null || this.slotCount === this.slotsReported) return;
    this.slotsReported = this.slotCount;
    this.ctx.emit({ type: "raw", t: this.ctx.now(), kind: "telemost.slots", data: { count: this.slotCount } });
  }

  // ---- participants --------------------------------------------------------------------

  private entryOf(id: string): DirectoryEntry {
    const isSelf = this.self?.id === id;
    const name = this.roster.get(id) ?? (isSelf ? this.self?.name : undefined);
    const base = name === undefined ? { participant: id } : { participant: id, name };
    // Self keeps its source: the server mix never carries our voice, and the daemon treats self in a mix as silence.
    return isSelf ? { ...base, sources: [id], is_self: true } : { ...base, sources: [id] };
  }

  /** Sends the participants that are new or changed since the last directory event. */
  private flushDirectory(): void {
    if (!this.active) return; // kept; the session sends a snapshot when it starts
    const ids = new Set(this.roster.keys());
    if (this.self) ids.add(this.self.id);
    const entries: DirectoryEntry[] = [];
    for (const id of ids) {
      const entry = this.entryOf(id);
      const json = JSON.stringify(entry);
      if (this.sent.get(id) === json) continue;
      this.sent.set(id, json);
      entries.push(entry);
    }
    if (entries.length) this.ctx.emit({ type: "directory", t: this.ctx.now(), entries });
  }

  /** A diagnostic payload: sent at once during a call, kept (bounded) for the session otherwise. */
  private raw(kind: string, data: unknown): void {
    const t = this.ctx.now();
    if (this.active) {
      this.ctx.emit({ type: "raw", t, kind, data });
      return;
    }
    this.backlog.push({ t, kind, data });
    if (this.backlog.length > BACKLOG_MAX) this.backlog.shift();
  }

  // ---- pollers -------------------------------------------------------------------------

  private everySecond(): void {
    for (const pc of this.pcs) if (pc.connectionState === "closed") this.pcs.delete(pc);
    if (!this.active) return;
    this.adoptStandby();
    this.followMic();
    this.checkMedia();
  }

  private followMic(): void {
    if (!this.ctx.remoteOnly?.()) {
      this.mic.follow(senderAudioTrack(this.pcs, this.report));
      return;
    }
    this.mic.reset();
    for (const pc of this.pcs) {
      if (pc.getSenders().some(({ track }) => track?.readyState === "live")) {
        this.ctx.notice("guest_outgoing");
        this.end("left");
        return;
      }
    }
  }

  /** Over when the mix is gone and no peer connection is (being) connected for a few seconds. */
  private checkMedia(): void {
    const alive = (state: RTCPeerConnectionState) => state === "connected" || state === "connecting";
    if (this.mix?.track.readyState === "live" || [...this.pcs].some((pc) => alive(pc.connectionState))) {
      this.quietSince = null;
      return;
    }
    const now = this.ctx.now();
    this.quietSince ??= now;
    if (now - this.quietSince >= NO_MEDIA_MS) this.end("no_media");
  }
}
