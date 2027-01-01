/**
 * Zoom's WASM stack plays the whole meeting through one 2-channel `AudioWorkletNode`. Two wirings are known live:
 *
 *   worklet → playback target                (until 2026-12)
 *   worklet → GainNode → playback target     (Zoom web 7.3.0, seen in Zen on 2026-12-31)
 *
 * The playback target is the `AudioDestinationNode` in Chromium, or in Firefox, which has no `AudioContext.setSinkId`,
 * a page-made `MediaStreamAudioDestinationNode` whose stream an off-DOM `<audio>` plays with `setSinkId`.
 *
 * This hook wraps `AudioNode.prototype.connect`/`disconnect`, remembers which worklets and gains feed what, and calls a
 * worklet «playing» while it reaches a playback target directly or through gains only. The order in which the page makes
 * the connections does not matter, and neither does which end it cuts. A playing worklet is tapped by fan-out, at the
 * worklet itself, so the copy is taken before the volume control. Only worklets are sources: a sound the page plays from
 * a buffer or an oscillator, even through the same gain, is never tapped.
 *
 * One tap per `AudioContext`: every playing worklet of a context feeds the same two nodes of ours (a
 * `MediaStreamAudioDestinationNode` for the recorder and an `AnalyserNode` for the energy gate), each worklet once. So
 * several playing worklets are one recording, and a page that swaps one for another does not interrupt it.
 *
 * Nothing of Zoom's graph changes: its own connection is made first with its own arguments, its return value and
 * exceptions are the page's, and we never disconnect or replace anything of Zoom's.
 *
 * The hook also reports Zoom's raw microphone (`MediaStreamAudioSourceNode` connected somewhere): the local mic is
 * in Zoom's graph but never in the playback mix, so the adapter can record it as its own lane.
 *
 * The tap is installed in every Zoom page; the adapter records its track only in `wasm` mode. The page bundle must
 * not contain the worklet-registration API name (the build test checks it): only the `AudioWorkletNode` class is named here.
 * Nothing here reads, logs or sends audio data (the analyser is read for one number, the RMS).
 */

export interface PlaybackTap {
  /** The playback mix as a track (2 channels), for the recorder. */
  readonly track: MediaStreamTrack;
  /** RMS 0..1 of the latest 2048 samples. */
  level(): number;
  /** Release our nodes and track; Zoom's graph is untouched. Idempotent. */
  close(): void;
}

export interface AudioGraphHooks {
  /** An `AudioWorkletNode` reached a playback target (the destination, or a page-made stream sink) in a context that had none. */
  onPlayback(tap: PlaybackTap): void;
  /** The last such node of the context was cut from its playback target (at whichever end), or the context closed. */
  onPlaybackGone(tap: PlaybackTap): void;
  /** A `MediaStreamAudioSourceNode` was connected (Zoom's raw getUserMedia mic); once per node. */
  onMicSource(track: MediaStreamTrack): void;
}

export interface AudioGraphWindow {
  AudioNode?: { prototype: object };
  AudioWorkletNode?: Function; // eslint-disable-line @typescript-eslint/no-unsafe-function-type
  GainNode?: Function; // eslint-disable-line @typescript-eslint/no-unsafe-function-type
  AudioDestinationNode?: Function; // eslint-disable-line @typescript-eslint/no-unsafe-function-type
  MediaStreamAudioSourceNode?: Function; // eslint-disable-line @typescript-eslint/no-unsafe-function-type
  MediaStreamAudioDestinationNode?: Function; // eslint-disable-line @typescript-eslint/no-unsafe-function-type
}

type Log = (...args: unknown[]) => void;
type NativeConnect = (this: AudioNode, ...args: unknown[]) => unknown;
type NativeDisconnect = (this: AudioNode, ...args: unknown[]) => void;

const ANALYSER_FFT = 2048;

/** A connection of the page's from a worklet or a gain to a gain or a playback target. */
interface Edge {
  to: object;
  output: number;
}

interface Installed {
  hooks: Set<AudioGraphHooks>;
  /** Worklet or gain → its connections that can carry playback. */
  edges: WeakMap<object, Edge[]>;
  /** Gain → the worklets and gains connected to it. */
  feeders: WeakMap<object, Set<AudioNode>>;
  /** Playing worklet → the tap it feeds and the output it is taken from. */
  tapped: WeakMap<object, { tap: ContextTap; output: number }>;
  /** Context → its live tap. */
  taps: WeakMap<object, ContextTap>;
  /** Worklets whose tap failed to build; not retried until they stop playing and play again. */
  failed: WeakSet<object>;
  /** Mic source nodes already reported. */
  mics: WeakSet<object>;
  /** Our own nodes: never run through the hooks' logic. */
  own: WeakSet<object>;
  /** Failure kinds already logged. */
  said: Set<string>;
}

const installed = new WeakMap<object, Installed>();

/** Hook `AudioNode.prototype.connect`/`disconnect` of the page; see the file comment. Never throws. */
export function hookAudioGraph(win: AudioGraphWindow, hooks: AudioGraphHooks, log: Log): void {
  try {
    const proto = win.AudioNode?.prototype as { connect?: NativeConnect; disconnect?: NativeDisconnect } | undefined;
    const nativeConnect = proto?.connect;
    const nativeDisconnect = proto?.disconnect;
    if (!proto || typeof nativeConnect !== "function" || typeof nativeDisconnect !== "function") return;
    const existing = installed.get(proto);
    if (existing) {
      existing.hooks.add(hooks);
      return;
    }
    const state: Installed = {
      hooks: new Set([hooks]),
      edges: new WeakMap(),
      feeders: new WeakMap(),
      tapped: new WeakMap(),
      taps: new WeakMap(),
      failed: new WeakSet(),
      mics: new WeakSet(),
      own: new WeakSet(),
      said: new Set(),
    };
    installed.set(proto, state);
    const isA = (value: unknown, ctor: Function | undefined): boolean => // eslint-disable-line @typescript-eslint/no-unsafe-function-type
      typeof ctor === "function" && value instanceof ctor;
    const isWorklet = (value: unknown): boolean => isA(value, win.AudioWorkletNode);
    const isGain = (value: unknown): boolean => isA(value, win.GainNode);

    /** Runs our side of a hook; its failure is logged once per kind and stays out of the page. */
    const guard = (kind: string, fn: () => void): void => {
      try {
        fn();
      } catch (error) {
        if (state.said.has(kind)) return;
        state.said.add(kind);
        try {
          log(`audio tap ${kind} failed`, error);
        } catch {
          // a logger that throws loses the message, not the page
        }
      }
    };
    const each = (kind: string, call: (hooks: AudioGraphHooks) => void): void => {
      for (const h of state.hooks) guard(kind, () => call(h));
    };

    /** Where Zoom's playout goes: the destination, or (Firefox) a stream sink the page made itself, never ours. */
    const isPlaybackTarget = (target: unknown): boolean =>
      isA(target, win.AudioDestinationNode) ||
      (isA(target, win.MediaStreamAudioDestinationNode) && !state.own.has(target as object));

    // ---- the page's graph, as far as playback goes ---------------------------------------

    const addEdge = (from: AudioNode, to: object, output: number): void => {
      const edges = state.edges.get(from) ?? [];
      if (edges.some((e) => e.to === to && e.output === output)) return;
      state.edges.set(from, [...edges, { to, output }]);
      if (!isGain(to)) return;
      const feeders = state.feeders.get(to) ?? new Set();
      state.feeders.set(to, feeders.add(from));
    };

    /** Mirrors `disconnect()`, `disconnect(output)`, `disconnect(node[, output[, input]])`. */
    const dropEdges = (from: AudioNode, args: unknown[]): void => {
      const edges = state.edges.get(from) ?? [];
      const [target, second] = args;
      const gone = (e: Edge): boolean => {
        if (target === undefined) return true;
        if (typeof target === "number") return e.output === target;
        return e.to === target && (typeof second !== "number" || e.output === second);
      };
      const kept = edges.filter((e) => !gone(e));
      state.edges.set(from, kept);
      for (const { to } of edges) if (!kept.some((e) => e.to === to)) state.feeders.get(to)?.delete(from);
    };

    /** The output of `node` that reaches a playback target directly or through gains; null: it plays nowhere. */
    const playingOutput = (node: object, seen = new Set<object>()): number | null => {
      seen.add(node); // gains may form a loop
      for (const { to, output } of state.edges.get(node) ?? []) {
        if (!isGain(to)) return output; // only gains and targets are kept as edges
        if (!seen.has(to) && playingOutput(to, seen) !== null) return output;
      }
      return null;
    };

    /** `node` itself when it is a worklet, else every worklet upstream of this gain. */
    const workletsBehind = (node: AudioNode, seen = new Set<object>()): AudioNode[] => {
      if (seen.has(node)) return [];
      seen.add(node);
      if (isWorklet(node)) return [node];
      return [...(state.feeders.get(node) ?? [])].flatMap((feeder) => workletsBehind(feeder, seen));
    };

    // ---- the taps ------------------------------------------------------------------------

    const newTap = (context: AudioContext): ContextTap =>
      new ContextTap(context, nativeConnect, nativeDisconnect, state.own, (tap, sources) => {
        if (state.taps.get(context) === tap) state.taps.delete(context);
        for (const source of sources) state.tapped.delete(source);
      });

    const attach = (node: AudioNode, output: number): void => {
      try {
        const running = state.taps.get(node.context);
        const tap = running ?? newTap(node.context as AudioContext);
        tap.feed(node, output);
        state.tapped.set(node, { tap, output });
        if (running) return;
        state.taps.set(node.context, tap);
        tap.onGone = () => each("onPlaybackGone", (h) => h.onPlaybackGone(tap));
        each("onPlayback", (h) => h.onPlayback(tap));
      } catch (error) {
        state.failed.add(node);
        throw error;
      }
    };

    /** Brings one worklet's tap in line with the page's graph. */
    const follow = (node: AudioNode): void => {
      const output = playingOutput(node);
      const current = state.tapped.get(node);
      if (output === null) state.failed.delete(node);
      if (output === (current?.output ?? null)) return;
      if (current) {
        state.tapped.delete(node);
        current.tap.unfeed(node);
      }
      if (output !== null && !state.failed.has(node)) attach(node, output);
    };
    const followAll = (worklets: AudioNode[]): void => {
      for (const worklet of worklets) guard("build", () => follow(worklet));
    };

    // ---- the hooks -----------------------------------------------------------------------

    proto.connect = function (this: AudioNode, ...args: unknown[]): unknown {
      const result = nativeConnect.apply(this, args); // Zoom's own connection first; its value and exceptions are the page's
      if (state.own.has(this)) return result;
      const target = args[0];
      if (isWorklet(this) || isGain(this)) {
        guard("connect", () => {
          if (!isGain(target) && !isPlaybackTarget(target)) return;
          addEdge(this, target as object, typeof args[1] === "number" ? args[1] : 0);
          followAll(workletsBehind(this));
        });
      } else if (isA(this, win.MediaStreamAudioSourceNode) && !state.mics.has(this)) {
        state.mics.add(this);
        guard("mic", () => {
          const track = (this as unknown as MediaStreamAudioSourceNode).mediaStream.getAudioTracks()[0];
          if (track) each("onMicSource", (h) => h.onMicSource(track));
        });
      }
      return result;
    };

    proto.disconnect = function (this: AudioNode, ...args: unknown[]): void {
      nativeDisconnect.apply(this, args);
      if (state.own.has(this) || !state.edges.has(this)) return;
      guard("disconnect", () => {
        dropEdges(this, args);
        followAll(workletsBehind(this)); // who feeds this node did not change, only where it leads
      });
    };
  } catch (error) {
    try {
      log("audio hook not installed", error);
    } catch {
      // a logger that throws loses the message, not the page
    }
  }
}

/** The recorder's sink and the gate's analyser of one context, and the playing worklets that feed them. All connections
 *  are made with the saved natives, so our nodes never reach the wrappers. */
class ContextTap implements PlaybackTap {
  readonly track: MediaStreamTrack;
  onGone: () => void = () => undefined;
  private readonly sink: MediaStreamAudioDestinationNode;
  private readonly analyser: AnalyserNode;
  private readonly samples = new Float32Array(ANALYSER_FFT);
  private readonly sources = new Set<AudioNode>();
  private open = true;
  private readonly onState = (): void => {
    if (this.context.state === "closed") this.gone();
  };

  constructor(
    private readonly context: AudioContext,
    private readonly nativeConnect: NativeConnect,
    private readonly nativeDisconnect: NativeDisconnect,
    own: WeakSet<object>,
    private readonly released: (tap: ContextTap, sources: Iterable<AudioNode>) => void,
  ) {
    // An OfflineAudioContext has no media-stream destination: the build throws, is logged, and the page is unaffected.
    this.sink = context.createMediaStreamDestination();
    this.analyser = context.createAnalyser();
    this.analyser.fftSize = ANALYSER_FFT;
    own.add(this.sink);
    own.add(this.analyser);
    const track = this.sink.stream.getAudioTracks()[0];
    if (!track) throw new Error("the tap's stream has no audio track");
    this.track = track;
    context.addEventListener("statechange", this.onState);
  }

  /** Adds a playing worklet. Throws, with nothing of it left connected, when the browser refuses. */
  feed(node: AudioNode, output: number): void {
    this.sources.add(node);
    try {
      this.nativeConnect.call(node, this.sink, output);
      this.nativeConnect.call(node, this.analyser, output);
    } catch (error) {
      this.sources.delete(node);
      this.detach(node);
      if (this.sources.size === 0) this.release();
      throw error;
    }
  }

  /** The worklet stopped playing; with the last one the tap is gone. */
  unfeed(node: AudioNode): void {
    if (!this.sources.delete(node)) return;
    this.detach(node);
    if (this.sources.size === 0) this.gone();
  }

  level(): number {
    if (!this.open) return 0;
    this.analyser.getFloatTimeDomainData(this.samples);
    let sum = 0;
    for (const sample of this.samples) sum += sample * sample;
    return Math.sqrt(sum / this.samples.length);
  }

  close(): void {
    this.release();
  }

  private gone(): void {
    if (this.release()) this.onGone();
  }

  private detach(node: AudioNode): void {
    for (const target of [this.sink, this.analyser]) {
      try {
        this.nativeDisconnect.call(node, target); // ours only: disconnect(destination) removes just that connection
      } catch {
        // the page already cut everything, or the context is gone
      }
    }
  }

  /** Frees our nodes and track and forgets the tap; true the first time. */
  private release(): boolean {
    if (!this.open) return false;
    this.open = false;
    this.context.removeEventListener("statechange", this.onState);
    const sources = [...this.sources];
    this.sources.clear();
    for (const node of sources) this.detach(node);
    try {
      this.track.stop();
    } catch {
      // already stopped
    }
    this.released(this, sources);
    return true;
  }
}
