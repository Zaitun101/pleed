/**
 * Zoom web client adapter (the call frame `/wc/<id>/join` on `*.zoom.us`; the PWA shell `/wc/home` runs the meeting
 * in an iframe, which gets the scripts). Zoom picks one of three audio stacks per meeting and user (`mode.ts`), and
 * this adapter records from exactly one of them, so the same voices are never recorded twice:
 *
 * - **WebRTC 1.0**: one remote track per user (stream id `<userId>+…`) → a participant stream per user.
 * - **WebRTC 2.0**: recvonly transceivers whose mids Zoom binds to users (`associate`) → a lane per mid, the
 *   bindings as its activity.
 * - **WASM**: one mixed playout, tapped by fan-out (`audio.ts`) → one `mixed` lane; who speaks comes from `asn1` of
 *   the conference socket when that is visible on the main thread, else from the DOM active-speaker flag, and is
 *   only believed while the mix has sound (`gate.ts`). What neither names stays unattributed.
 *
 * Names come from the conference socket's roster (participant id = Zoom's node key, its `sources` = that key).
 * The conference socket also carries the media key (evt 12039): frames go through the whitelist parser (`rwg.ts`)
 * only, and nothing here logs, keeps or emits a frame body. Nothing here may throw into the page: every hook is
 * guarded and each kind of failure is logged once. Nothing is defined on `window`.
 */

import type { Adapter, AdapterContext } from "../types";
import type { Directory, EndReason, MixedSpec } from "../../../shared/protocol";
import { MicFollower, senderAudioTrack } from "../common/mic";
import { hookWebSockets, type WsWindow } from "../../ws";
import { activeSpeakersOf, associationsOf, nodeKey, parseRtChannel, parseRwg, rosterOf, userOfStreamId, type RwgMessage } from "./rwg";
import { ModeTracker, RT_CHANNEL, hookDataChannels, type DataChannelWindow, type ZoomMode } from "./mode";
import { hookAudioGraph, type AudioGraphWindow, type PlaybackTap } from "./audio";
import { EnergyGate, ZOOM_GATE_HOLD_MS } from "./gate";
import { activeSpeakerName, botWall, meetingId, micMuted, participantCount, selfName, soundJoined } from "./dom";

/** The mix lane's spec when `asn1` is the speaker signal. on_lag_ms provisional (never measured); Task 16 calibrates. */
export const ZOOM_ASN_MIX: MixedSpec = { signal: "single", on_lag_ms: 500, off_lag_ms: ZOOM_GATE_HOLD_MS };
/** The mix lane's spec when the DOM flag is the speaker signal. on_lag_ms provisional (never measured); Task 16 calibrates. */
export const ZOOM_DOM_MIX: MixedSpec = { signal: "single", on_lag_ms: 800, off_lag_ms: ZOOM_GATE_HOLD_MS };

export const POLL_MS = 1000;
/** How often the playout's energy is sampled (the gate, the mode's WASM evidence). */
export const GATE_MS = 100;
/** How often the DOM active-speaker flag is read while it is the speaker signal. */
export const FLAG_MS = 250;
/** After the conference socket closes (or, without one, after the media is gone): how long before the call is over. */
export const CONTINUE_MS = 3000;
/** Open-gate time without any speaker signal before it is reported (and `asn` gives way to the DOM flag). */
export const NO_SIGNAL_MS = 10_000;
/** The user has joined the call's sound and nothing of it can be recorded for this long: say so. */
export const NO_SOUND_MS = 12_000;
/** How long a session outlives its last sound while the page still shows the user in the meeting (they left the
 *  call's audio, or it is being reconnected). Bounded: whether that page goes away when the host ends the
 *  meeting has not been seen live. */
export const STAY_MS = 10 * 60_000;
/** The audio button must be missing this long before «in the call» is taken back (Zoom redraws its toolbar). */
const BUTTON_GONE_MS = 3000;
/** How long a new call waits for the core to finish closing the previous one. */
const END_WAIT_MS = 5000;
/** Raw diagnostics seen before the session starts wait for it, within this bound. */
const BACKLOG_MAX = 50;
/** A gate sample counts for at most this long (a throttled timer must not count a whole gap as open). */
const MAX_SAMPLE_MS = 1000;
/** Microphone sources remembered (the latest live one of the page's own getUserMedia tracks is the mic). */
const MIC_SOURCES_MAX = 8;

export interface ZoomWindow extends WsWindow, DataChannelWindow, AudioGraphWindow {
  location: Pick<Location, "pathname">;
  navigator?: { mediaDevices?: object };
  addEventListener(type: "pagehide", listener: () => void): void;
}

export interface ZoomEnv {
  win: ZoomWindow;
  /** Where the speaker flag, own name, mute state and bot wall are read (default: the page's document). */
  document?: ParentNode;
  log?: (...args: unknown[]) => void;
}

const isZoomHost = (hostname: string): boolean => hostname === "zoom.us" || hostname.endsWith(".zoom.us");

function isZoomSocket(url: string): boolean {
  try {
    return isZoomHost(new URL(url).hostname);
  } catch {
    return false;
  }
}

export function createZoomAdapter(env?: ZoomEnv): Adapter {
  let session: ZoomSession | null = null;
  return {
    platform: "zoom",
    matches: (loc) => isZoomHost(loc.hostname) && loc.pathname.startsWith("/wc/") && !loc.pathname.startsWith("/wc/home"),
    attach: (ctx) => {
      session = new ZoomSession(env ?? { win: window as unknown as ZoomWindow, document }, ctx);
      session.attach();
    },
  };
}

type DirectoryEntry = Directory["entries"][number];
type SpeakerSource = "asn" | "dom";

/** A watched zoom.us socket; `conference` once it delivered a whitelisted conference frame. */
interface SocketRef {
  conference: boolean;
}

/** The WASM mix lane of the session. */
interface MixLane {
  stream: string;
  track: MediaStreamTrack;
  source: SpeakerSource;
  /** The activity the lane was last told. */
  told: string[];
  /** Open-gate milliseconds without a speaker signal from `source`. */
  silentMs: number;
  /** The DOM flag named someone while it was this lane's source. */
  flagSeen: boolean;
}

/** `asn1`..`asn3` of a 12033 frame as node keys (0 and missing = nobody). */
function asnKey(value: unknown): string | null {
  const key = nodeKey(value);
  return key === null || key === "0" ? null : key;
}

const isLive = (track: MediaStreamTrack): boolean => track.readyState === "live";
const sameList = (a: readonly string[], b: readonly string[]): boolean => a.length === b.length && a.every((x, i) => x === b[i]);

/** The adapter's state in one call frame (one call at a time; a new call is a new session). */
class ZoomSession {
  private readonly win: ZoomWindow;
  private readonly doc: ParentNode;
  private readonly log: (...args: unknown[]) => void;
  private readonly logged = new Set<string>();
  private readonly mic: MicFollower;
  private readonly modes = new ModeTracker();
  private readonly pcs = new Set<RTCPeerConnection>();
  private readonly report = (kind: string, error: unknown) => {
    if (this.logged.has(kind)) return;
    this.logged.add(kind);
    this.log(`zoom: ${kind} failed`, error);
  };

  // ---- what the frame knows (kept across sessions) --------------------------------------
  private mode: ZoomMode = "unknown";
  /** WebRTC 1.0: each user's latest remote track. */
  private readonly userTracks = new Map<string, MediaStreamTrack>();
  /** WebRTC 2.0: each mid's latest remote track. */
  private readonly midTracks = new Map<string, MediaStreamTrack>();
  /** WebRTC 2.0: mid → user (null: unbound). */
  private readonly midUsers = new Map<string, string | null>();
  /** The peer connection each per-user track came from. */
  private readonly trackPcs = new WeakMap<MediaStreamTrack, RTCPeerConnection>();
  /** Node key → display name (kept after removal: the transcript needs names). */
  private readonly roster = new Map<string, string | undefined>();
  private rosterSeen = false;
  /** Users seen on the wire (tracks, bindings) that the roster may not name. */
  private readonly seen = new Set<string>();
  /** DOM names no single roster entry has: `name:<name>` → name. */
  private readonly domNames = new Map<string, string>();
  private readonly conferenceSockets = new Set<SocketRef>();
  /** Playouts (one per audio context) that are live, oldest first, each with its own energy gate. */
  private taps: PlaybackTap[] = [];
  private readonly gates = new Map<PlaybackTap, EnergyGate>();
  /** The playout that is recorded and gated. */
  private tap: PlaybackTap | null = null;
  private playoutsSaid = false;
  private open = false;
  private lastSample = 0;
  /** The latest `asn1` (node key) and whether any 12033 arrived in this frame. */
  private asn1: string | null = null;
  private asnSeen = false;
  private flagSpeaker: string | null = null;
  /** The page's own getUserMedia audio tracks, and the microphone sources Zoom connected into its graph. */
  private readonly userMedia = new WeakSet<object>();
  private micSources: MediaStreamTrack[] = [];
  private wallSaid = false;
  /** Milliseconds the user has been in the call's sound with nothing to record. */
  private unheardMs = 0;
  private buttonGoneMs = 0;
  private lastSoundCheck = 0;
  private soundMissing = false;
  private backlog: { t: number; kind: string; data: unknown }[] = [];

  // ---- the session ----------------------------------------------------------------------
  private active = false;
  private readonly userStreams = new Map<string, { stream: string; track: MediaStreamTrack }>();
  private readonly laneStreams = new Map<string, { stream: string; track: MediaStreamTrack; told?: string }>();
  private streamCount = 0;
  private laneCount = 0;
  private mix: MixLane | null = null;
  private mixCount = 0;
  private selfId: string | null = null;
  /** What the daemon was last sent per participant (JSON), so a directory event carries changes only. */
  private readonly sent = new Map<string, string>();
  private shareSaid = false;
  private readonly noSignalSaid = new Set<SpeakerSource>();
  /** The playouts that were live when the last session ended: they do not start a new one. */
  private endedTaps = new Set<PlaybackTap>();
  private quietSince: number | null = null;
  private continueTimer: ReturnType<typeof setTimeout> | null = null;
  /** Set when this adapter ended a call, until the core has closed it. */
  private waitingSince: number | null = null;
  private waitTimer: ReturnType<typeof setInterval> | null = null;

  constructor(
    env: ZoomEnv,
    private readonly ctx: AdapterContext,
  ) {
    this.win = env.win;
    this.doc = env.document ?? document;
    this.log = env.log ?? ((...args) => console.warn("[pleed]", ...args));
    this.mic = new MicFollower(ctx);
  }

  attach(): void {
    this.ctx.onPeerConnection((pc) => this.guard("peer connection", () => this.watch(pc)));
    hookWebSockets(this.win, (url) => (isZoomSocket(url) ? this.openSocket() : null), this.log);
    hookDataChannels(this.win, (label, channel) => this.guard("datachannel", () => this.onDataChannel(label, channel)), this.log);
    hookAudioGraph(
      this.win,
      {
        onPlayback: (tap) => this.guard("playback", () => this.onPlayback(tap)),
        onPlaybackGone: (tap) => this.guard("playback", () => this.onPlaybackGone(tap)),
        onMicSource: (track) => this.guard("mic source", () => this.onMicSource(track)),
      },
      this.log,
    );
    hookUserMedia(this.win, (track) => this.userMedia.add(track), this.log);
    this.win.addEventListener("pagehide", () => this.guard("pagehide", () => this.end("page_closed")));
    this.lastSoundCheck = this.ctx.now();
    setInterval(() => this.guard("gate", () => this.sampleGate()), GATE_MS);
    setInterval(() => this.guard("flag", () => this.readFlag()), FLAG_MS);
    setInterval(() => this.guard("poll", () => this.everySecond()), POLL_MS);
  }

  private guard(kind: string, fn: () => void): void {
    try {
      fn();
    } catch (error) {
      this.report(kind, error);
    }
  }

  // ---- conference socket and rt_channel -------------------------------------------------

  private openSocket() {
    const socket: SocketRef = { conference: false };
    return {
      onMessage: (data: unknown) => this.guard("message", () => this.onSocketMessage(socket, data)),
      onClose: () => this.guard("close", () => this.onSocketClose(socket)),
    };
  }

  private onSocketMessage(socket: SocketRef, data: unknown): void {
    const m = parseRwg(data);
    if (!m) return;
    if (!socket.conference) {
      socket.conference = true;
      this.conferenceSockets.add(socket);
      this.cancelContinue(); // a reconnect (breakout, failover) continues the call
    }
    this.onConference(m);
  }

  /** The conference socket closed: the call goes on only if a new one shows up soon. */
  private onSocketClose(socket: SocketRef): void {
    if (!this.conferenceSockets.delete(socket)) return;
    if (this.conferenceSockets.size > 0 || !this.active || this.continueTimer !== null) return;
    this.continueTimer = setTimeout(
      () =>
        this.guard("end", () => {
          this.continueTimer = null;
          if (this.conferenceSockets.size === 0) this.end("left");
        }),
      CONTINUE_MS,
    );
  }

  private cancelContinue(): void {
    if (this.continueTimer !== null) clearTimeout(this.continueTimer);
    this.continueTimer = null;
  }

  private onDataChannel(label: string, channel: RTCDataChannel): void {
    this.modes.dataChannel(label, this.ctx.now());
    this.updateMode();
    if (label !== RT_CHANNEL) return;
    channel.addEventListener("message", (event) =>
      this.guard("rt_channel", () => {
        const m = parseRtChannel((event as MessageEvent).data);
        if (m) this.onConference(m);
      }),
    );
  }

  /** A whitelisted frame (roster, active speakers, mid bindings); its body is read through the parser's helpers only. */
  private onConference(m: RwgMessage): void {
    const roster = rosterOf(m);
    if (roster) {
      for (const entry of roster.upsert) this.roster.set(entry.id, entry.name ?? this.roster.get(entry.id));
      this.rosterSeen = true;
      if (this.active) this.flushDirectory();
      else this.begin();
      return;
    }
    if (activeSpeakersOf(m)) {
      this.asnSeen = true;
      this.asn1 = asnKey(m.body.asn1);
      this.raw("zoom.active_speakers", { asn1: this.asn1, asn2: asnKey(m.body.asn2), asn3: asnKey(m.body.asn3) });
      this.publishMix();
      return;
    }
    const bindings = associationsOf(m);
    if (!bindings) return;
    for (const { mid, user } of bindings) {
      this.midUsers.set(mid, user);
      if (user !== null) this.seen.add(user);
    }
    this.flushDirectory();
    this.publishLanes();
  }

  // ---- peer connections -----------------------------------------------------------------

  private watch(pc: RTCPeerConnection): void {
    this.pcs.add(pc);
    pc.addEventListener("track", (event) => this.guard("track", () => this.onTrack(pc, event)));
  }

  private onTrack(pc: RTCPeerConnection, event: RTCTrackEvent): void {
    const track = event.track;
    if (track?.kind !== "audio" || !isLive(track)) return;
    const owner = userOfStreamId(event.streams?.[0]?.id ?? "");
    if (owner?.shareAudio) {
      if (!this.shareSaid) {
        this.shareSaid = true;
        this.raw("zoom.share_audio", {});
      }
      return;
    }
    let registry: Map<string, MediaStreamTrack>;
    let key: string;
    if (owner) {
      registry = this.userTracks;
      key = owner.user;
      this.seen.add(key);
    } else {
      const transceiver = event.transceiver;
      const mid = transceiver?.mid;
      const recvonly = transceiver?.direction === "recvonly" || transceiver?.currentDirection === "recvonly";
      if (mid === null || mid === undefined || !recvonly) return;
      registry = this.midTracks;
      key = mid;
    }
    registry.set(key, track);
    this.trackPcs.set(track, pc);
    track.addEventListener("ended", () =>
      this.guard("track end", () => {
        if (registry.get(key) !== track) return;
        registry.delete(key);
        this.tracksChanged();
      }),
    );
    this.tracksChanged();
    if (!this.active) this.begin();
  }

  /** Tracks that are gone without an `ended` event: a closed or failed peer connection (or a stopped transceiver)
   *  ends its remote tracks silently. Dropped like the `ended` handler does; true when any was. */
  private pruneTracks(): boolean {
    let pruned = false;
    for (const registry of [this.userTracks, this.midTracks]) {
      for (const [key, track] of registry) {
        const state = this.trackPcs.get(track)?.connectionState;
        if (isLive(track) && state !== "closed" && state !== "failed") continue;
        registry.delete(key);
        pruned = true;
      }
    }
    return pruned;
  }

  /** A per-user track came or went: the mode, then the streams, follow. */
  private tracksChanged(): void {
    const live = (registry: Map<string, MediaStreamTrack>) => [...registry.values()].filter(isLive).length;
    this.modes.userTracks({ webrtc1: live(this.userTracks), webrtc2: live(this.midTracks) }, this.ctx.now());
    this.updateMode();
    this.syncStreams();
    this.flushDirectory();
  }

  /** The recorded per-user streams and lanes follow the live tracks: a new track replaces its stream, a gone one stops it. */
  private syncStreams(): void {
    if (!this.active) return;
    for (const [user, track] of this.userTracks) {
      const current = this.userStreams.get(user);
      if (current?.track === track || !isLive(track)) continue;
      if (current) this.ctx.stopTrack(current.stream);
      const stream = `p${this.streamCount++}`;
      this.userStreams.set(user, { stream, track });
      this.ctx.recordTrack(stream, "participant", track, user);
    }
    for (const [user, { stream, track }] of this.userStreams) {
      if (this.userTracks.get(user) === track) continue;
      this.userStreams.delete(user);
      this.ctx.stopTrack(stream);
    }
    for (const [mid, track] of this.midTracks) {
      const current = this.laneStreams.get(mid);
      if (current?.track === track || !isLive(track)) continue;
      if (current) this.ctx.stopTrack(current.stream);
      const stream = `m${this.laneCount++}`; // a mid is not a valid stream name
      this.laneStreams.set(mid, { stream, track });
      this.ctx.recordTrack(stream, "lane", track);
    }
    for (const [mid, { stream, track }] of this.laneStreams) {
      if (this.midTracks.get(mid) === track) continue;
      this.laneStreams.delete(mid);
      this.ctx.stopTrack(stream);
    }
    this.publishLanes();
  }

  /** Each lane's binding as its activity, on change (a re-bound mid is new activity on the same lane). */
  private publishLanes(): void {
    if (!this.active) return;
    const changes: { stream: string; sources: string[] }[] = [];
    for (const [mid, lane] of this.laneStreams) {
      if (!this.midUsers.has(mid)) continue;
      const user = this.midUsers.get(mid) ?? null;
      if (lane.told === (user ?? "")) continue;
      lane.told = user ?? "";
      changes.push({ stream: lane.stream, sources: user === null ? [] : [user] });
    }
    if (changes.length) this.ctx.emit({ type: "activity", t: this.ctx.now(), changes });
  }

  // ---- mode -----------------------------------------------------------------------------

  private updateMode(): void {
    const mode = this.modes.mode;
    if (mode !== this.mode) {
      this.mode = mode;
      if (this.active) this.ctx.emit({ type: "raw", t: this.ctx.now(), kind: "zoom.mode", data: { mode } });
    }
    this.syncMix();
  }

  // ---- WASM: the playout, the gate, the mix lane ----------------------------------------

  /** A new playout takes over the mix (one mix at a time, never two), unless the recorded one has sound right now:
   *  then the new one has to earn it (`sampleGate`). */
  private onPlayback(tap: PlaybackTap): void {
    this.taps = [...this.taps.filter((t) => t !== tap), tap];
    this.gates.set(tap, new EnergyGate());
    if (this.taps.length > 1 && !this.playoutsSaid) {
      this.playoutsSaid = true;
      this.raw("zoom.playouts", { count: this.taps.length });
    }
    if (this.tap === null || !this.open) this.useTap(tap);
    this.updateMode();
  }

  /** A playout went: if it was the recorded one, the latest still-live playout is recorded instead. */
  private onPlaybackGone(tap: PlaybackTap): void {
    this.taps = this.taps.filter((t) => t !== tap);
    this.gates.delete(tap);
    if (this.tap !== tap) return;
    this.useTap(this.taps[this.taps.length - 1] ?? null);
    this.syncMix();
  }

  private useTap(tap: PlaybackTap | null): void {
    this.tap = tap;
    this.open = false;
    this.lastSample = this.ctx.now();
  }

  /** Records the playout as the mix lane only in WASM mode; never next to per-user tracks. */
  private syncMix(): void {
    const tap = this.tap;
    const wanted = this.mode === "wasm" && tap !== null;
    if (this.mix && (!wanted || this.mix.track !== tap?.track)) {
      this.ctx.stopTrack(this.mix.stream);
      this.mix = null;
    }
    if (!wanted || this.mix) return;
    if (!this.active) {
      if (!this.endedTaps.has(tap)) this.begin(); // begin starts the mix
      return;
    }
    this.startMix(tap);
  }

  private startMix(tap: PlaybackTap): void {
    this.mixCount++;
    const stream = this.mixCount === 1 ? "mix" : `mix${this.mixCount}`;
    const source: SpeakerSource = this.rosterSeen ? "asn" : "dom";
    this.mix = { stream, track: tap.track, source, told: [], silentMs: 0, flagSeen: false };
    this.ctx.recordTrack(stream, "lane", tap.track, undefined, source === "asn" ? ZOOM_ASN_MIX : ZOOM_DOM_MIX);
    if (source === "dom") this.readFlag();
    else this.publishMix();
  }

  /** Every GATE_MS while a playout is live: its energy feeds the mode (WASM evidence) and gates the speaker signal.
   *  With several playouts the recorded one is left only when it is silent and another has sound. */
  private sampleGate(): void {
    if (!this.tap) return;
    const now = this.ctx.now();
    const loud = this.taps.filter((t) => this.gates.get(t)?.update(t.level(), now));
    if (loud.length > 0 && !loud.includes(this.tap)) this.useTap(loud[loud.length - 1]!);
    const elapsed = Math.min(Math.max(now - this.lastSample, 0), MAX_SAMPLE_MS);
    this.lastSample = now;
    this.open = loud.includes(this.tap);
    this.modes.playbackEnergy(this.open, now);
    this.updateMode();
    if (!this.active || !this.mix) return;
    if (this.open) this.countMissingSignal(this.mix, elapsed);
    this.publishMix();
  }

  /** Speech without a speaker signal: `asn` gives way to the DOM flag after NO_SIGNAL_MS; each source is reported once. */
  private countMissingSignal(lane: MixLane, elapsed: number): void {
    if (lane.source === "asn" ? this.asnSeen : lane.flagSeen) return;
    lane.silentMs += elapsed;
    if (lane.silentMs < NO_SIGNAL_MS) return;
    this.reportNoSignal(lane.source);
    if (lane.source !== "asn") return;
    lane.source = "dom";
    lane.silentMs = 0;
    this.readFlag();
  }

  private reportNoSignal(source: SpeakerSource): void {
    if (this.noSignalSaid.has(source)) return;
    this.noSignalSaid.add(source);
    this.ctx.emit({ type: "raw", t: this.ctx.now(), kind: "zoom.no_speaker_signal", data: { source } });
  }

  /** The DOM active-speaker flag, while it is the mix lane's speaker signal. */
  private readFlag(): void {
    const lane = this.mix;
    if (!this.active || !lane || lane.source !== "dom") return;
    const name = activeSpeakerName(this.doc);
    if (name !== null) lane.flagSeen = true;
    this.flagSpeaker = name === null ? null : this.idOfName(name);
    this.publishMix();
  }

  /** A DOM name → the roster id when exactly one entry has that name, else `name:<name>` with its own entry. */
  private idOfName(name: string): string {
    const ids = [...this.roster].filter(([, n]) => n === name).map(([id]) => id);
    if (ids.length === 1) return ids[0]!;
    const id = `name:${name}`;
    if (!this.domNames.has(id)) {
      this.domNames.set(id, name);
      this.flushDirectory();
    }
    return id;
  }

  /** The mix lane's activity: the speaker while the gate is open, nobody otherwise; on change only. */
  private publishMix(): void {
    const lane = this.mix;
    if (!this.active || !lane) return;
    const speaker = lane.source === "asn" ? this.asn1 : this.flagSpeaker;
    const sources = this.open && speaker !== null ? [speaker] : [];
    if (sameList(sources, lane.told)) return;
    lane.told = sources;
    this.ctx.emit({ type: "activity", t: this.ctx.now(), changes: [{ stream: lane.stream, sources }] });
  }

  // ---- microphone -----------------------------------------------------------------------

  private onMicSource(track: MediaStreamTrack): void {
    if (!this.userMedia.has(track)) return; // our own recorders connect sources too; only the page's own gUM tracks count
    this.micSources = [...this.micSources.filter((t) => t !== track && isLive(t)), track].slice(-MIC_SOURCES_MAX);
  }

  /** WebRTC: the track a peer connection sends. WASM: the page's own getUserMedia track that Zoom connected into its
   *  graph (our recorders connect sources too: those are never the page's getUserMedia tracks). */
  private micCandidate(): MediaStreamTrack | null {
    if (this.mode !== "wasm") return senderAudioTrack(this.pcs, this.report);
    for (let i = this.micSources.length - 1; i >= 0; i--) {
      const track = this.micSources[i]!;
      if (isLive(track) && this.userMedia.has(track)) return track;
    }
    return null;
  }

  /** Only while Zoom shows the mic on: Zoom keeps the microphone open while muted, and unknown records nothing. */
  private followMic(): void {
    this.mic.follow(micMuted(this.doc) === false ? this.micCandidate() : null);
  }

  // ---- session --------------------------------------------------------------------------

  private begin(): void {
    if (this.active) return;
    if (this.ctx.sessionId() !== null && this.waitingSince !== null) {
      this.waitForCore(); // the previous call is still finishing its recorders: the core would hand back its session
      return;
    }
    this.active = true;
    this.waitingSince = null;
    this.quietSince = null;
    this.mic.reset();
    this.userStreams.clear();
    this.laneStreams.clear();
    this.streamCount = 0;
    this.laneCount = 0;
    this.mix = null;
    this.mixCount = 0;
    this.selfId = null;
    this.sent.clear();
    this.endedTaps = new Set();
    this.ctx.startSession({ meeting_code: meetingId(this.win.location.pathname), title: "" });
    if (this.mode !== "unknown") this.ctx.emit({ type: "raw", t: this.ctx.now(), kind: "zoom.mode", data: { mode: this.mode } });
    for (const raw of this.backlog) this.ctx.emit({ type: "raw", t: raw.t, kind: raw.kind, data: raw.data });
    this.backlog = [];
    this.flushDirectory();
    this.syncStreams();
    this.syncMix();
    this.followMic(); // a mic that is already on is recorded from the start
  }

  /** Starts the new call once the core has closed the previous one (or after a bound). */
  private waitForCore(): void {
    if (this.waitTimer !== null) return;
    this.waitTimer = setInterval(
      () =>
        this.guard("start", () => {
          if (this.ctx.sessionId() !== null && this.ctx.now() - (this.waitingSince ?? 0) < END_WAIT_MS) return;
          if (this.waitTimer !== null) clearInterval(this.waitTimer);
          this.waitTimer = null;
          this.waitingSince = null;
          this.begin();
        }),
      100,
    );
  }

  private end(reason: EndReason): void {
    this.cancelContinue();
    if (!this.active) return;
    this.active = false;
    this.mic.reset();
    this.userStreams.clear();
    this.laneStreams.clear();
    this.mix = null;
    this.endedTaps = new Set(this.taps);
    this.quietSince = null;
    this.shareSaid = false;
    this.noSignalSaid.clear();
    this.waitingSince = this.ctx.now();
    this.ctx.endSession(reason);
  }

  // ---- participants ---------------------------------------------------------------------

  /** The roster entry whose name is the page's own name (only when exactly one has it); kept once found. */
  private findSelf(): string | null {
    if (this.selfId !== null) return this.selfId;
    const name = selfName(this.doc);
    if (name === null) return null;
    const ids = [...this.roster].filter(([, n]) => n === name).map(([id]) => id);
    if (ids.length === 1) this.selfId = ids[0]!;
    return this.selfId;
  }

  private entryOf(id: string, self: string | null): DirectoryEntry {
    const name = this.roster.get(id) ?? this.domNames.get(id);
    const base = name === undefined ? { participant: id } : { participant: id, name };
    // Self keeps its source: Zoom never plays the owner's voice back, and the daemon treats self in a mix as silence.
    return id === self ? { ...base, sources: [id], is_self: true } : { ...base, sources: [id] };
  }

  /** Without a roster entry for self (no conference socket): the DOM-flag entry carrying the page's own name. */
  private domSelf(): string | null {
    const name = selfName(this.doc);
    const id = name === null ? null : `name:${name}`;
    return id !== null && this.domNames.has(id) ? id : null;
  }

  /** Sends the participants that are new or changed since the last directory event. */
  private flushDirectory(): void {
    if (!this.active) return; // kept; the session sends a snapshot when it starts
    const self = this.findSelf() ?? this.domSelf();
    const ids = new Set([...this.roster.keys(), ...this.seen, ...this.domNames.keys()]);
    const entries: DirectoryEntry[] = [];
    for (const id of ids) {
      const entry = this.entryOf(id, self);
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

  // ---- poller ---------------------------------------------------------------------------

  private everySecond(): void {
    for (const pc of this.pcs) if (pc.connectionState === "closed") this.pcs.delete(pc);
    if (this.pruneTracks()) this.tracksChanged();
    this.checkSound();
    if (!this.active) {
      if (this.ctx.sessionId() === null && !this.wallSaid && botWall(this.doc)) {
        this.wallSaid = true;
        this.ctx.notice("zoom_blocked");
      }
      return;
    }
    this.followMic();
    this.flushDirectory();
    this.checkMedia();
  }

  /** Says so when the user has been in the call's sound for NO_SOUND_MS and there is nothing to record. A silent
   *  call has its playout, so silence is never taken for this; nor is a join page, a waiting room or a call whose
   *  sound is not joined (no audio button, or one that offers to join). */
  private checkSound(): void {
    const now = this.ctx.now();
    const elapsed = Math.min(Math.max(now - this.lastSoundCheck, 0), 2 * POLL_MS); // a sleeping laptop is not a call
    this.lastSoundCheck = now;
    const joined = soundJoined(this.doc);
    this.buttonGoneMs = joined === null ? this.buttonGoneMs + elapsed : 0;
    if (joined === false || this.buttonGoneMs >= BUTTON_GONE_MS || !this.soundExpected()) this.unheardMs = 0;
    else if (joined) this.unheardMs += elapsed;
    const missing = this.unheardMs >= NO_SOUND_MS || (this.soundMissing && this.unheardMs > 0);
    if (missing === this.soundMissing) return;
    this.soundMissing = missing;
    this.ctx.soundMissing(missing, meetingId(this.win.location.pathname));
  }

  /** Nothing of the call is being recorded although, by what is known of its audio stack, something should be. */
  private soundExpected(): boolean {
    if (this.active && (this.mix !== null || this.userStreams.size > 0 || this.laneStreams.size > 0)) return false;
    if (participantCount(this.doc) === 0) return false; // not in the call (any more)
    if (this.mode === "wasm") return true; // one playout for the whole call, there even when everybody is silent
    // Per-user tracks may come only with somebody's voice, so in a WebRTC stack their absence proves nothing.
    if (this.mode !== "unknown" || this.hasAudioReceivers()) return false;
    // No WebRTC audio and no known sign of WASM: a stack this adapter does not know, once there is somebody to hear.
    return (participantCount(this.doc) ?? this.roster.size) > 1;
  }

  private hasAudioReceivers(): boolean {
    return [...this.pcs].some((pc) => pc.getReceivers().some((receiver) => receiver.track?.kind === "audio"));
  }

  /** With no conference socket to follow (none seen, or it closed before the session): over when no per-user track
   *  and no playout is live for CONTINUE_MS (STAY_MS while people are still in the meeting around the user: leaving
   *  the call's audio and joining it again is one recording). An open conference socket, or its pending continue, decides instead. */
  private checkMedia(): void {
    const media = this.tap !== null || [...this.userTracks.values(), ...this.midTracks.values()].some(isLive);
    if (this.conferenceSockets.size > 0 || this.continueTimer !== null || media) {
      this.quietSince = null;
      return;
    }
    const now = this.ctx.now();
    this.quietSince ??= now;
    const inMeeting = (participantCount(this.doc) ?? 0) > 0;
    if (now - this.quietSince >= (inMeeting ? STAY_MS : CONTINUE_MS)) this.end("left");
  }
}

/** One entry per wrapped `getUserMedia` owner: the callbacks of every `hookUserMedia` call. */
const userMediaWatchers = new WeakMap<object, Set<(track: MediaStreamTrack) => void>>();

/**
 * Learn the page's own microphone tracks: wraps `getUserMedia` where `navigator.mediaDevices` gets it from (its
 * prototype in a browser). The original runs with the page's `this` and arguments and its promise is returned as it
 * is; we only observe its audio tracks afterwards. Our observer marks the page's promise as handled, so a rejection
 * the page itself never handles no longer reaches `unhandledrejection` (accepted: observing needs a handler). Never throws.
 */
function hookUserMedia(
  win: { navigator?: { mediaDevices?: object } },
  onTrack: (track: MediaStreamTrack) => void,
  log: (...args: unknown[]) => void,
): void {
  try {
    const devices = win.navigator?.mediaDevices;
    let owner: object | null = devices ?? null;
    while (owner !== null && !Object.prototype.hasOwnProperty.call(owner, "getUserMedia")) {
      owner = Object.getPrototypeOf(owner) as object | null;
    }
    const original = (owner as { getUserMedia?: unknown } | null)?.getUserMedia;
    if (owner === null || typeof original !== "function") return;
    const existing = userMediaWatchers.get(owner);
    if (existing) {
      existing.add(onTrack);
      return;
    }
    const callbacks = new Set([onTrack]);
    userMediaWatchers.set(owner, callbacks);
    (owner as { getUserMedia: unknown }).getUserMedia = function (this: unknown, ...args: unknown[]): unknown {
      const result: unknown = original.apply(this, args);
      try {
        if (typeof result === "object" && result !== null && typeof (result as Promise<unknown>).then === "function") {
          (result as Promise<{ getAudioTracks?: () => MediaStreamTrack[] }>).then(
            (stream) => {
              for (const track of stream?.getAudioTracks?.() ?? []) {
                for (const callback of callbacks) {
                  try {
                    callback(track);
                  } catch (error) {
                    log("getUserMedia tap failed", error);
                  }
                }
              }
            },
            () => undefined, // the page's rejection is the page's to handle
          );
        }
      } catch (error) {
        log("getUserMedia tap failed", error);
      }
      return result;
    };
  } catch (error) {
    log("getUserMedia hook not installed", error);
  }
}
