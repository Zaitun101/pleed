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
import { createMixLevels, type MixLevels } from "./levels";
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
/** Levels are probed only during a permitted recording. */
export const MIX_POLL_MS = 250;
const QUIET_RMS = 0.0005;
const AUDIBLE_RMS = 0.003;
const SWITCH_CONFIRMATIONS = 2;
/** An extra receiver may carry shared-screen audio, and the server VAD stays on for ~1.5 s after a
 *  phrase: the mix must be quiet for longer than that before an extra receiver may take over. */
export const EXTRA_QUIET_MS = 2000;
/** The server reports remote speech and the selected mix stays silent this long: leave a trace. */
export const MIX_SILENT_MS = 3000;
const PROBE_RETRY_MS = 5000;
/** The mix is gone and no peer connection is (being) connected for this long: the call is over. */
export const NO_MEDIA_MS = 5000;
/** How long a new call waits for the core to finish closing the previous one. */
const END_WAIT_MS = 5000;
/** Normally silent extra audio sections: only use one when it has a signal and the mix is quiet. */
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
  mixLevels?: () => MixLevels;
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
    recordingStateChanged: (recording) => session?.recordingStateChanged(recording),
  };
}

type DirectoryEntry = Directory["entries"][number];

interface RemoteAudio {
  track: MediaStreamTrack;
  pc: RTCPeerConnection;
  transceiver?: RTCRtpTransceiver;
}

function extra(candidate: RemoteAudio): boolean {
  return EXTRA_AUDIO_MID.test(candidate.transceiver?.mid ?? "");
}

function available(candidate: RemoteAudio): boolean {
  const { pc, track, transceiver } = candidate;
  const direction = transceiver?.currentDirection;
  return track.readyState === "live" && track.enabled &&
    pc.connectionState !== "closed" && pc.connectionState !== "failed" &&
    direction !== "sendonly" && direction !== "inactive" && direction !== "stopped";
}

const receiving = (candidate: RemoteAudio): boolean => available(candidate) && !candidate.track.muted;

const preferred = (candidates: readonly RemoteAudio[]): RemoteAudio | undefined =>
  candidates.find((candidate) => candidate.transceiver?.mid === "audio_AA") ??
  candidates.find((candidate) => !extra(candidate)) ?? candidates[0];

function audioMid(candidate: RemoteAudio): string {
  const mid = candidate.transceiver?.mid;
  return mid && /^audio_A[A-Z]$/.test(mid) ? mid : "other";
}

/** The adapter's state on one page (one call at a time; a new call is a new session). */
class TelemostSession {
  private readonly win: TelemostWindow;
  private readonly log: (...args: unknown[]) => void;
  private readonly logged = new Set<string>();
  private readonly pcs = new Set<RTCPeerConnection>();
  private readonly mic: MicFollower;
  private readonly makeMixLevels: () => MixLevels;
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

  private mix: { stream: string; candidate: RemoteAudio } | null = null;
  private mixCount = 0;
  private readonly candidates = new Map<MediaStreamTrack, RemoteAudio>();
  private recording = false;
  private mixTimer: ReturnType<typeof setInterval> | null = null;
  private levels: MixLevels | null = null;
  private pendingSwitch: { candidate: RemoteAudio; confirmations: number; since: number } | null = null;
  /** Since when remote speech has been reported over a silent mix, and whether that was noted. */
  private silent: { since: number; noted: boolean } | null = null;
  private probeRetryAt = 0;
  private readonly extraSeen = new Set<string>();
  private backlog: { t: number; kind: string; data: unknown }[] = [];
  private quietSince: number | null = null;
  /** Set when this adapter ended a call, until the core has closed it. */
  private waitingSince: number | null = null;
  private waiting: RemoteAudio[] = [];
  private waitTimer: ReturnType<typeof setInterval> | null = null;

  constructor(
    env: TelemostEnv,
    private readonly ctx: AdapterContext,
  ) {
    this.win = env.win;
    this.log = env.log ?? ((...args) => console.warn("[pleed]", ...args));
    this.mic = new MicFollower(ctx);
    this.makeMixLevels = env.mixLevels ?? (() => createMixLevels(window));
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
    if (this.room && this.room !== room) {
      // An extra receiver may have arrived without a primary in an abandoned room.
      this.candidates.clear();
      this.extraSeen.clear();
    }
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
        if (event.track?.kind === "audio") this.onRemoteAudio({ track: event.track, pc, transceiver: event.transceiver });
      }),
    );
  }

  private onRemoteAudio(candidate: RemoteAudio): void {
    const { track, transceiver } = candidate;
    const mid = transceiver?.mid ?? null;
    if (this.ctx.sessionId() !== null && !this.active && this.waitingSince !== null) {
      // The previous call is still finishing its recorders: the core would hand back its session.
      this.waiting.push(candidate);
      this.waitForCore();
      return;
    }
    const known = this.candidates.get(track);
    if (known) {
      known.transceiver = transceiver;
      known.pc = candidate.pc;
      candidate = known;
    } else {
      this.candidates.set(track, candidate);
      track.addEventListener("ended", () => this.guard("mix", () => this.adoptStandby()));
    }
    if (mid !== null && extra(candidate)) {
      if (!this.extraSeen.has(mid)) {
        this.extraSeen.add(mid);
        this.raw("telemost.extra_audio", { mid });
      }
      return;
    }
    if (!this.active) {
      this.begin(candidate);
      return;
    }
    this.adoptStandby();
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
          for (const candidate of tracks) if (candidate.track.readyState === "live") this.onRemoteAudio(candidate);
        }),
      100,
    );
  }

  // ---- session -------------------------------------------------------------------------

  private begin(candidate: RemoteAudio): void {
    this.active = true;
    this.quietSince = null;
    this.waitingSince = null;
    this.mic.reset();
    this.mix = null;
    this.mixCount = 0;
    this.pendingSwitch = null;
    this.told = [];
    this.slotsReported = null;
    this.sent.clear();
    this.ctx.startSession({ meeting_code: roomOf(this.win.location.pathname), title: "" });
    this.startMix(candidate);
    this.flushDirectory();
    for (const raw of this.backlog) this.ctx.emit({ type: "raw", t: raw.t, kind: raw.kind, data: raw.data });
    this.backlog = [];
    this.reportSlots();
    this.publishActivity();
    this.mic.follow(senderAudioTrack(this.pcs, this.report)); // a mic that is already on is recorded from the start
  }

  recordingStateChanged(recording: boolean): void {
    this.recording = recording;
    this.pendingSwitch = null;
    this.silent = null;
    if (recording) {
      this.probeRetryAt = 0;
      this.mixTimer ??= setInterval(() => this.guard("mix poll", () => this.pollMix()), MIX_POLL_MS);
      return;
    }
    if (this.mixTimer !== null) clearInterval(this.mixTimer);
    this.mixTimer = null;
    this.closeLevels();
  }

  private closeLevels(): void {
    const levels = this.levels;
    this.levels = null;
    if (levels) this.guard("mix probe close", () => levels.close());
  }

  private end(reason: EndReason): void {
    if (!this.active) return;
    this.active = false;
    this.mic.reset();
    this.mix = null;
    this.candidates.clear();
    this.recordingStateChanged(false);
    this.speaking = [];
    this.told = [];
    this.extraSeen.clear();
    this.waitingSince = this.ctx.now();
    this.ctx.endSession(reason);
  }

  // ---- the mix lane --------------------------------------------------------------------

  private startMix(candidate: RemoteAudio): void {
    this.mixCount++;
    const stream = this.mixCount === 1 ? "mix" : `mix${this.mixCount}`;
    this.mix = { stream, candidate };
    this.ctx.recordTrack(stream, "lane", candidate.track, undefined, TELEMOST_MIX);
  }

  /** The mix track ended and the page already has another one: record that as the next mix. */
  private adoptStandby(): void {
    if (!this.active || !this.mix || available(this.mix.candidate)) return;
    const standby = preferred([...this.candidates.values()].filter((candidate) => candidate !== this.mix?.candidate &&
      !extra(candidate) && receiving(candidate)));
    if (standby) this.replaceMix(standby, "receiver_unavailable");
  }

  /** One audible lane at a time: an alternative must be receiving and demonstrably louder than
   *  a quiet incumbent. Keep the incumbent through ordinary pauses and whenever both have signal,
   *  except that a regular mix with sound always wins over an extra receiver.
   *  The measurements are private, instantaneous, and only made while recording is permitted. */
  private pollMix(): void {
    if (!this.active || !this.mix) return;
    this.adoptStandby();
    const current = this.mix.candidate;
    const candidates = [...this.candidates.values()];
    const mixConnections = new Set(candidates.filter((candidate) => !extra(candidate)).map((candidate) => candidate.pc));
    const options = candidates.filter((candidate) => available(candidate) &&
      (!extra(candidate) || candidate.pc === current.pc || mixConnections.has(candidate.pc)));
    if (!this.recording || this.ctx.now() < this.probeRetryAt) {
      this.closeLevels();
      this.pendingSwitch = null;
      this.silent = null;
      return;
    }
    let levels: ReadonlyMap<MediaStreamTrack, number>;
    try {
      this.levels ??= this.makeMixLevels();
      levels = this.levels.sample(options.map((candidate) => candidate.track));
    } catch (error) {
      this.probeRetryAt = this.ctx.now() + PROBE_RETRY_MS;
      this.closeLevels();
      this.report("mix probe", error);
      return;
    }
    const ownLevel = levels.get(current.track);
    const currentQuiet = !receiving(current) || (ownLevel !== undefined && ownLevel <= QUIET_RMS);
    const remoteSpeaking = this.speaking.some((id) => id !== this.self?.id);
    const audible = options.filter((candidate) => candidate !== current && receiving(candidate) && (!extra(candidate) || remoteSpeaking) &&
      (levels.get(candidate.track) ?? 0) >= AUDIBLE_RMS);
    this.noteSilentMix(current, currentQuiet && remoteSpeaking, options.length, audible.length);
    const regular = extra(current) ? preferred(audible.filter((candidate) => !extra(candidate))) : undefined;
    if (regular) {
      this.replaceMix(regular, "mix_returned");
      return;
    }
    const next = currentQuiet ? preferred(audible) : undefined;
    if (!next) {
      this.pendingSwitch = null;
      return;
    }
    if (this.pendingSwitch?.candidate !== next) this.pendingSwitch = { candidate: next, confirmations: 0, since: this.ctx.now() };
    const pending = this.pendingSwitch;
    pending.confirmations++;
    // Time, not a number of polls: a background tab runs its timers less often.
    const quietLongEnough = !extra(next) || this.ctx.now() - pending.since >= EXTRA_QUIET_MS;
    if (pending.confirmations >= SWITCH_CONFIRMATIONS && quietLongEnough) this.replaceMix(next, "quiet_mix");
  }

  /** Raw `telemost.mix_silent`, once per episode: the server says someone else is speaking, but the
   *  selected mix has no sound. Also when there is no receiver to switch to. Technical values only. */
  private noteSilentMix(current: RemoteAudio, silent: boolean, receivers: number, audible: number): void {
    if (!silent || !this.self) {
      this.silent = null;
      return;
    }
    this.silent ??= { since: this.ctx.now(), noted: false };
    if (this.silent.noted || this.ctx.now() - this.silent.since < MIX_SILENT_MS) return;
    this.silent.noted = true;
    this.raw("telemost.mix_silent", { mid: audioMid(current), receiving: receiving(current), receivers, audible });
  }

  private replaceMix(candidate: RemoteAudio, reason: "receiver_unavailable" | "quiet_mix" | "mix_returned"): void {
    const old = this.mix;
    if (old) this.ctx.stopTrack(old.stream);
    // stream_removed already closes the old lane at its actual boundary. A synthetic empty VAD
    // event here would additionally remove the platform's off lag from real speech on that lane.
    this.told = [];
    this.pendingSwitch = null;
    this.silent = null;
    this.startMix(candidate);
    this.publishActivity();
    if (old && this.recording) {
      this.raw("telemost.mix_switch", { from: audioMid(old.candidate), to: audioMid(candidate), reason });
    }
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
    for (const [track, candidate] of this.candidates) {
      if (candidate !== this.mix?.candidate && (track.readyState !== "live" || candidate.pc.connectionState === "closed")) {
        this.candidates.delete(track);
      }
    }
    if (!this.active) return;
    this.adoptStandby();
    this.mic.follow(senderAudioTrack(this.pcs, this.report));
    this.checkMedia();
  }

  /** Over when the mix is gone and no peer connection is (being) connected for a few seconds. */
  private checkMedia(): void {
    const alive = (state: RTCPeerConnectionState) => state === "connected" || state === "connecting";
    if (this.mix?.candidate.track.readyState === "live" || [...this.pcs].some((pc) => alive(pc.connectionState))) {
      this.quietSince = null;
      return;
    }
    const now = this.ctx.now();
    this.quietSince ??= now;
    if (now - this.quietSince >= NO_MEDIA_MS) this.end("no_media");
  }
}
