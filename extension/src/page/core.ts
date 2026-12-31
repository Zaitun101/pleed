/**
 * Page core (MAIN world): hooks `RTCPeerConnection`, runs the platform adapters, owns the session
 * id and the per-track recorders, and talks to the relay (`shared/bridge.ts`). It holds no
 * platform knowledge and no consent logic: the relay decides whether recording may happen, the
 * core only obeys (`allow` / `stop`) and never records before it is allowed.
 */

import {
  PROTOCOL_VERSION,
  newSessionId,
  type Activity,
  type Directory,
  type EndReason,
  type MixedSpec,
  type ProtocolEvent,
  type StreamKind,
  type Title,
} from "../shared/protocol";
import { parseRelayMessage, toRelay, type PageToRelay, type RelayToPage } from "../shared/bridge";
import type { Adapter, AdapterContext, SessionMeta } from "./adapters/types";
import type { Chunk, RecordingEnd, Recorders, StartInfo, TrackRecording } from "./recorder";
import { installAudioTap, type AudioTap, type TapWindow } from "./tap";
import { browserOf } from "../shared/browser";

export { browserOf };

/** The window features the core needs (the real `window`, or a fake in tests). */
export interface CoreWindow extends TapWindow {
  RTCPeerConnection?: typeof RTCPeerConnection;
  webkitRTCPeerConnection?: typeof RTCPeerConnection;
  location: Location;
  navigator: { userAgent: string };
  postMessage(message: unknown, targetOrigin: string): void;
  addEventListener(type: "message", listener: (event: MessageEvent) => void): void;
}

export interface CoreOptions {
  win: CoreWindow;
  adapters: readonly Adapter[];
  /** Creates the recorders; called on first use. */
  recorders: () => Recorders;
  now?: () => number;
  random?: () => number;
  log?: (...args: unknown[]) => void;
}

type PeerCallback = (pc: RTCPeerConnection) => void;

/** A window is hooked once, however many cores run on it. */
const peerCallbacks = new WeakMap<object, Set<PeerCallback>>();

type Phase = "asking" | "live" | "stopping" | "stopped";

interface ActiveTrack {
  track: MediaStreamTrack;
  kind: StreamKind;
  participant?: string;
  mixed?: MixedSpec;
  recording?: TrackRecording;
  /** `stream_added` was sent; the stream's chunks wait for that. */
  announced: boolean;
  held: Chunk[];
  /** Stopped or removed: nothing new is announced or held for it. */
  gone: boolean;
}

interface Session {
  id: string;
  platform: string;
  /** `asking`: waiting for the relay's answer; tracks are only remembered. `stopped`: «no», a
   *  user stop, excluded, disabled: nothing is recorded or sent any more. `stopping`: the recorders
   *  are finishing, only their last chunks are still sent. */
  phase: Phase;
  tracks: Map<string, ActiveTrack>;
  /** Every stream name that was accepted in this session: names are never reused. */
  used: Set<string>;
  /** The adapter ended the call while the recorders were finishing a stop. */
  endRequested?: boolean;
  /** What the adapter has said so far, to be said again by a session that takes over (`restart`). */
  meta: SessionMeta;
  directory: Map<string, DirectoryEntry>;
  activity: Map<string, string[]>;
}

type DirectoryEntry = Directory["entries"][number];


export class Core {
  private readonly win: CoreWindow;
  private readonly now: () => number;
  private readonly random: () => number;
  private readonly log: (...args: unknown[]) => void;
  private readonly recorders: () => Recorders;
  private recorderInstance: Recorders | null = null;
  private session: Session | null = null;
  private platform: string | null = null;
  private adapter: Adapter | null = null;
  private audioTap: AudioTap | null = null;
  private readonly callbacks: Set<PeerCallback>;

  constructor(private readonly options: CoreOptions) {
    this.win = options.win;
    this.now = options.now ?? Date.now;
    this.random = options.random ?? Math.random;
    this.log = options.log ?? ((...args) => console.warn("[pleed]", ...args));
    this.recorders = () => (this.recorderInstance ??= options.recorders());
    let callbacks = peerCallbacks.get(this.win);
    if (!callbacks) peerCallbacks.set(this.win, (callbacks = new Set()));
    this.callbacks = callbacks;
  }

  /** Hook the page and attach the adapter that matches it. Never throws. */
  start(): void {
    this.win.addEventListener("message", (event) => this.onMessage(event));
    const adapter = this.options.adapters.find((candidate) => {
      try {
        return candidate.matches(this.win.location);
      } catch (error) {
        this.log("adapter.matches failed", error);
        return false;
      }
    });
    if (!adapter) return;
    this.adapter = adapter;
    this.platform = adapter.platform;
    this.hookPeerConnection();
    // Next to the hook, before the page script runs: Meet takes a receiver's encoded audio right
    // when the receiver appears, so the wrapper must already be on the prototype. Only for an
    // adapter that asks: elsewhere the wrapper would sit between the page and its own frames.
    this.audioTap = adapter.encodedTap ? installAudioTap(this.win, this.log) : null;
    try {
      adapter.attach(this.contextFor(adapter));
    } catch (error) {
      // The adapter is lost for this page; the page itself keeps working: the hook only calls
      // callbacks inside try/catch and otherwise behaves like the native constructor.
      this.log(`adapter ${adapter.platform} failed to attach`, error);
    }
    this.hello(adapter.platform);
  }

  private hello(platform: string): void {
    const session = this.session;
    const recording = session?.phase === "asking" || session?.phase === "live";
    this.send({ type: "hello", platform, ...(session && recording ? { session: session.id } : {}) });
  }

  // ---- RTCPeerConnection hook ----------------------------------------------------------

  private hookPeerConnection(): void {
    // On a Firefox extension reload the old content scripts stay in open pages and new ones are
    // injected next to them: the already hooked class (marked `__pleed`) is kept, so its
    // callbacks are the old core's. The new core still talks to its own relay; an orphaned old
    // relay stops its page (see `Relay.die`), and a reload of the page picks up the new code.
    const Native = this.win.RTCPeerConnection;
    if (!Native || (Native as { __pleed?: true }).__pleed) return;
    const callbacks = this.callbacks;
    const log = this.log;
    class HookedPeerConnection extends Native {
      static readonly __pleed = true;
      constructor(...args: ConstructorParameters<typeof RTCPeerConnection>) {
        super(...args);
        for (const callback of callbacks) {
          try {
            callback(this);
          } catch (error) {
            log("peer connection callback failed", error);
          }
        }
      }
    }
    Object.defineProperty(HookedPeerConnection, "name", { value: "RTCPeerConnection" });
    this.win.RTCPeerConnection = HookedPeerConnection;
    if (this.win.webkitRTCPeerConnection) this.win.webkitRTCPeerConnection = HookedPeerConnection;
  }

  // ---- adapter API ---------------------------------------------------------------------

  private contextFor(adapter: Adapter): AdapterContext {
    return {
      emit: (event) => this.emit(event),
      recordTrack: (stream, kind, track, participant, mixed) => this.recordTrack(stream, kind, track, participant, mixed),
      stopTrack: (stream) => void this.stopTrack(stream),
      audioTap: this.audioTap,
      onPeerConnection: (callback) => void this.callbacks.add(callback),
      now: this.now,
      sessionId: () => this.session?.id ?? null,
      startSession: (meta) => this.startSession(adapter.platform, meta),
      endSession: (reason) => void this.endSession(reason),
      notice: (kind, code) => this.send(code === undefined ? { type: "notice", kind } : { type: "notice", kind, code }),
      soundMissing: (missing, meetingCode = "") => this.send({ type: "sound", missing, meeting_code: meetingCode }),
    };
  }

  private startSession(platform: string, meta: SessionMeta, continues?: string): string {
    if (this.session) return this.session.id;
    const startedAt = this.now();
    const id = newSessionId(platform, startedAt, this.random);
    this.session = { id, platform, phase: "asking", tracks: new Map(), used: new Set(), meta, directory: new Map(), activity: new Map() };
    this.send({
      type: "event",
      event: {
        type: "session_start",
        protocol: PROTOCOL_VERSION,
        session: id,
        platform,
        meeting_code: meta.meeting_code,
        title: meta.title ?? "",
        url: meta.url ?? this.win.location.href,
        started_at: startedAt,
        // The relay stamps the real version (the page has no extension API).
        ext_version: "",
        browser: browserOf(this.win.navigator.userAgent),
        ...(continues === undefined ? {} : { continues }),
      },
    });
    return id;
  }

  private emit(event: ProtocolEvent): void {
    if (!this.session || (this.session.phase !== "asking" && this.session.phase !== "live")) return;
    this.remember(this.session, event);
    this.send({ type: "event", event });
  }

  private remember(session: Session, event: ProtocolEvent): void {
    if (event.type === "title") {
      const { title, meeting_code } = event as Title;
      session.meta = { ...session.meta, title, meeting_code: session.meta.meeting_code || (meeting_code ?? "") };
    } else if (event.type === "activity") {
      for (const { stream, sources } of (event as Activity).changes) session.activity.set(stream, sources);
    } else if (event.type === "directory") {
      for (const entry of (event as Directory).entries) {
        const known = session.directory.get(entry.participant);
        const sources = [...new Set([...(known?.sources ?? []), ...(entry.sources ?? [])])];
        session.directory.set(entry.participant, { ...known, ...entry, ...(sources.length > 0 ? { sources } : {}) });
      }
    }
  }

  /** The relay that took this session is gone (the extension was reloaded mid-call), and a new one
   *  asks for it: the same tracks go on under a new session, which needs a WebM header of its own and
   *  chunk numbers from 0. The daemon joins the two (`continues`). The adapter notices nothing. */
  private restart(old: Session): void {
    this.session = null; // from here on nothing of the old session is sent
    if (old.phase === "live") this.notifyRecordingState(false); // until the new relay allows it
    const tracks = [...old.tracks];
    void this.stopAll(old);
    this.startSession(old.platform, old.meta, old.id);
    const t = this.now();
    if (old.directory.size > 0) this.emit({ type: "directory", t, entries: [...old.directory.values()] });
    for (const [stream, { kind, track, participant, mixed }] of tracks) this.recordTrack(stream, kind, track, participant, mixed);
    const changes = tracks.flatMap(([stream]) => {
      const sources = old.activity.get(stream);
      return sources?.length ? [{ stream, sources }] : [];
    });
    if (changes.length > 0) this.emit({ type: "activity", t, changes });
  }

  private recordTrack(stream: string, kind: StreamKind, track: MediaStreamTrack, participant?: string, mixed?: MixedSpec): void {
    const session = this.session;
    if (!session || (session.phase !== "asking" && session.phase !== "live")) return;
    if (session.used.has(stream)) {
      // A second recorder under the same name would restart at seq 0 with a new WebM header, and
      // the daemon would answer «duplicate» for every chunk it has already seen: silent loss.
      this.log(`stream ${stream} is already used in this session; stream ids are unique per session`);
      return;
    }
    session.used.add(stream);
    if (mixed && kind !== "lane") {
      // The daemon refuses the whole event; the stream would never be announced.
      this.log(`stream ${stream}: mixed is only for lanes, ignored`);
      mixed = undefined;
    }
    const entry: ActiveTrack = { track, kind, participant, mixed, announced: false, held: [], gone: false };
    session.tracks.set(stream, entry);
    if (session.phase === "live") this.startRecording(session, stream, entry);
  }

  private startRecording(session: Session, stream: string, entry: ActiveTrack): void {
    let recording: TrackRecording;
    try {
      recording = this.recorders().start(
        entry.track,
        (chunk) => this.onChunk(session, stream, entry, chunk),
        (reason) => void this.onRecorderEnded(session, stream, entry, reason),
      );
    } catch (error) {
      session.tracks.delete(stream);
      session.used.delete(stream); // nothing was announced: the name may be tried again
      this.log(`cannot record ${stream}`, error);
      return;
    }
    entry.recording = recording;
    // The stream is announced when audio really flows (the recorder's own start event, the audio
    // context running), not when we asked for it.
    void recording.started.then((info) => this.announce(session, stream, entry, info));
  }

  private announce(session: Session, stream: string, entry: ActiveTrack, info: StartInfo): void {
    if (entry.gone || this.session !== session || session.phase !== "live") return;
    entry.announced = true;
    this.emit({
      type: "stream_added",
      t: this.now(),
      stream,
      kind: entry.kind,
      ...(entry.participant === undefined ? {} : { participant: entry.participant }),
      ...(entry.mixed === undefined ? {} : { mixed: entry.mixed }),
      recorder_start: info.at,
    });
    if (!info.running) {
      // Silence is expected until the user clicks in the page; leave a trace for diagnostics.
      this.emit({ type: "raw", t: this.now(), kind: "audio_context_suspended", data: { stream } });
    }
    const held = entry.held;
    entry.held = [];
    for (const chunk of held) this.sendChunk(session, stream, chunk);
  }

  private onChunk(session: Session, stream: string, entry: ActiveTrack, chunk: Chunk): void {
    if (entry.announced) this.sendChunk(session, stream, chunk);
    else if (!entry.gone) entry.held.push(chunk); // the relay must see `stream_added` first
  }

  private sendChunk(session: Session, stream: string, chunk: Chunk): void {
    // A chunk of a session that was stopped meanwhile is dropped here; the relay checks again.
    if (this.session !== session || session.phase === "stopped") return;
    this.send({ type: "chunk", session: session.id, stream, ...chunk });
  }

  private async stopTrack(stream: string): Promise<void> {
    const session = this.session;
    const entry = session?.tracks.get(stream);
    if (!session || !entry) return;
    session.tracks.delete(stream);
    entry.gone = true;
    entry.held = [];
    const t = this.now();
    if (!entry.recording) return; // never started (waiting for the relay): nothing was announced
    await this.stopRecording(entry.recording);
    if (entry.announced) this.emit({ type: "stream_removed", t, stream });
  }

  /** The recording stopped by itself (a recorder error, the track ended). */
  private async onRecorderEnded(session: Session, stream: string, entry: ActiveTrack, reason: RecordingEnd): Promise<void> {
    if (session.tracks.get(stream) !== entry) return; // already removed
    this.log(`recording of ${stream} ended: ${reason}`);
    session.tracks.delete(stream);
    entry.gone = true;
    const t = this.now();
    if (entry.recording) await this.stopRecording(entry.recording); // idempotent: makes sure it is down
    if (entry.announced && this.session === session) this.emit({ type: "stream_removed", t, stream });
  }

  private async stopRecording(recording: TrackRecording): Promise<void> {
    try {
      await recording.stop();
    } catch (error) {
      this.log("recorder did not stop cleanly", error);
    }
  }

  private async endSession(reason: EndReason): Promise<void> {
    const session = this.session;
    if (!session) return;
    const t = this.now();
    if (session.phase === "stopped") {
      this.session = null; // the relay already closed it; the call is over, a new one may start
      return;
    }
    if (session.phase === "stopping") {
      session.endRequested = true;
      return;
    }
    session.phase = "stopping"; // a final chunk is still sent, nothing else
    this.notifyRecordingState(false);
    await this.stopAll(session);
    if (this.session !== session) return;
    this.send({ type: "event", event: { type: "session_end", t, reason } });
    this.session = null;
  }

  /** Stops every recorder (the last chunks are still posted) and forgets the tracks. */
  private async stopAll(session: Session): Promise<void> {
    const entries = [...session.tracks.values()];
    const recordings = entries.flatMap((entry) => (entry.recording ? [entry.recording] : []));
    session.tracks.clear();
    for (const entry of entries) {
      entry.gone = true; // an unannounced stream is not announced any more: nothing of it is sent
      entry.held = [];
    }
    await Promise.all(recordings.map((recording) => this.stopRecording(recording)));
  }

  // ---- relay ---------------------------------------------------------------------------

  /** Never throws into adapter code: a message that cannot be posted (DataCloneError...) is logged. */
  private send(message: PageToRelay): void {
    try {
      this.win.postMessage(toRelay(message), "*");
    } catch (error) {
      this.log("could not post to the relay", error);
    }
  }

  private onMessage(event: MessageEvent): void {
    if (event.source !== this.win) return;
    const command = parseRelayMessage(event.data);
    if (command) void this.onCommand(command);
  }

  private async onCommand(command: RelayToPage): Promise<void> {
    if (command.cmd === "probe") {
      if (this.platform) this.hello(this.platform);
      return;
    }
    const session = this.session;
    if (!session || session.id !== command.session) return;
    if (command.cmd === "restart") {
      if (session.phase === "asking" || session.phase === "live") this.restart(session);
      return;
    }
    if (command.cmd === "allow") {
      if (session.phase !== "asking") return;
      if (!command.allow) {
        session.phase = "stopped";
        session.tracks.clear();
        return;
      }
      session.phase = "live";
      for (const [stream, entry] of [...session.tracks]) this.startRecording(session, stream, entry);
      this.notifyRecordingState(true);
      return;
    }
    // stop: recorders end, their last chunks go out, then the relay is told.
    if (session.phase === "stopped" || session.phase === "stopping") return;
    session.phase = "stopping";
    this.notifyRecordingState(false);
    await this.stopAll(session);
    session.phase = "stopped";
    this.send({ type: "stopped", session: session.id });
    if (session.endRequested && this.session === session) this.session = null;
  }

  private notifyRecordingState(recording: boolean): void {
    try {
      this.adapter?.recordingStateChanged?.(recording);
    } catch (error) {
      this.log("adapter recording state callback failed", error);
    }
  }
}
