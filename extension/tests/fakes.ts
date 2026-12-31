/** Neutral fakes shared by the adapter tests: peer connections, receivers, tracks, data channels, sockets, a context. */
import type { AdapterContext, SessionMeta } from "../src/page/adapters/types";
import type { PageNoticeKind } from "../src/shared/messages";
import type { EndReason, MixedSpec, ProtocolEvent, StreamKind } from "../src/shared/protocol";

type Listener = (event: any) => void; // eslint-disable-line @typescript-eslint/no-explicit-any

export class Emitter {
  readonly listeners: Record<string, Listener[]> = {};
  addEventListener(type: string, listener: Listener): void {
    (this.listeners[type] ??= []).push(listener);
  }
  dispatch(type: string, event: unknown = {}): void {
    for (const listener of this.listeners[type] ?? []) listener(event);
  }
}

export class FakeTrack extends Emitter {
  readyState: "live" | "ended" = "live";
  enabled = true;
  muted = false;
  constructor(
    public id: string,
    public kind: "audio" | "video" = "audio",
  ) {
    super();
  }
  end(): void {
    this.readyState = "ended";
    this.dispatch("ended");
  }
  stopped = false;
  /** `MediaStreamTrack.stop()`: ends the track without an `ended` event, like the browser. */
  stop(): void {
    this.stopped = true;
    this.readyState = "ended";
  }
}

export class FakeReceiver {
  csrcs: { source: number; timestamp: number; audioLevel?: number }[] = [];
  throwOnCsrc = false;
  readonly transceiver: { mid: string; currentDirection: RTCRtpTransceiverDirection | null };
  constructor(public track: FakeTrack, mid = "") {
    this.transceiver = { mid, currentDirection: "recvonly" };
  }
  getContributingSources() {
    if (this.throwOnCsrc) throw new Error("receiver gone");
    return this.csrcs;
  }
  getSynchronizationSources() {
    return [];
  }
}

export class FakeChannel extends Emitter {
  constructor(public label: string) {
    super();
  }
}

export class FakePC extends Emitter {
  connectionState: RTCPeerConnectionState = "new";
  senders: { track: FakeTrack | null }[] = [];
  channels: FakeChannel[] = [];
  createDataChannel(label: string): FakeChannel {
    const channel = new FakeChannel(label);
    this.channels.push(channel);
    return channel;
  }
  getSenders() {
    return this.senders;
  }
  receivers: { track: FakeTrack | null }[] = [];
  getReceivers() {
    return this.receivers;
  }
  /** Meet receives a remote track. */
  addRemoteTrack(id: string, mid: string, kind: "audio" | "video" = "audio", streamIds: string[] = []): FakeReceiver {
    const track = new FakeTrack(id, kind);
    const receiver = new FakeReceiver(track, mid);
    this.dispatch("track", { track, receiver, transceiver: receiver.transceiver, streams: streamIds.map((streamId) => ({ id: streamId })) });
    return receiver;
  }
  remoteChannel(label: string): FakeChannel {
    const channel = new FakeChannel(label);
    this.dispatch("datachannel", { channel });
    return channel;
  }
  setState(state: RTCPeerConnectionState): void {
    this.connectionState = state;
    this.dispatch("connectionstatechange");
  }
  close(): void {
    this.setState("closed");
  }
}

export interface CtxCall {
  op: "record" | "stop" | "start" | "end";
  stream?: string;
  kind?: StreamKind;
  track?: unknown;
  participant?: string;
  mixed?: MixedSpec;
  meta?: SessionMeta;
  reason?: EndReason;
}

/** An AdapterContext that writes down what the adapter did. */
export function fakeCtx(nowRef: { t: number }) {
  const events: ProtocolEvent[] = [];
  const calls: CtxCall[] = [];
  const notices: { kind: PageNoticeKind; code?: number }[] = [];
  const soundMissing: { missing: boolean; code?: string }[] = [];
  const peerCallbacks: ((pc: RTCPeerConnection) => void)[] = [];
  let session: string | null = null;
  const ctx: AdapterContext = {
    emit: (event) => {
      if (session) events.push(event);
    },
    recordTrack: (stream, kind, track, participant, mixed) =>
      void calls.push({ op: "record", stream, kind, track, participant, ...(mixed === undefined ? {} : { mixed }) }),
    stopTrack: (stream) => void calls.push({ op: "stop", stream }),
    onPeerConnection: (callback) => void peerCallbacks.push(callback),
    now: () => nowRef.t,
    sessionId: () => session,
    notice: (kind, code) => void notices.push(code === undefined ? { kind } : { kind, code }),
    soundMissing: (missing, code) => void soundMissing.push({ missing, code }),
    startSession: (meta) => {
      calls.push({ op: "start", meta });
      session ??= "meet-20261203T101530-k3x7";
      events.push({ type: "session_start", ...meta } as unknown as ProtocolEvent);
      return session;
    },
    endSession: (reason) => {
      calls.push({ op: "end", reason });
      events.push({ type: "session_end", t: nowRef.t, reason });
      session = null;
    },
  };
  const newPC = () => {
    const pc = new FakePC();
    for (const callback of peerCallbacks) callback(pc as unknown as RTCPeerConnection);
    return pc;
  };
  const ofType = <T = Record<string, any>>(type: string) => events.filter((e) => e.type === type) as T[]; // eslint-disable-line @typescript-eslint/no-explicit-any
  return { ctx, events, calls, notices, soundMissing, newPC, ofType };
}

/** A native `WebSocket` stand-in: records what the page sent, delivers server messages and closes. */
export class FakeWebSocket extends Emitter {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSING = 2;
  static readonly CLOSED = 3;
  readonly sent: unknown[] = [];
  readyState = 1;
  onmessage: ((event: { data: unknown }) => void) | null = null;
  /** `send` throws this once (a closed socket, say). */
  throwOnSend: Error | null = null;
  constructor(
    public url: string,
    public protocols?: string | string[],
  ) {
    super();
  }
  send(data: unknown): void {
    if (this.throwOnSend) {
      const error = this.throwOnSend;
      this.throwOnSend = null;
      throw error;
    }
    this.sent.push(data);
  }
  /** `close()` only starts closing; the close event comes at `finishClose()` (the browser's closing handshake). */
  deferClose = false;
  private pendingClose: { code: number; reason: string } | null = null;
  close(code = 1005, reason = ""): void {
    if (this.deferClose) {
      this.readyState = 2;
      this.pendingClose = { code, reason };
      return;
    }
    this.readyState = 3;
    this.dispatch("close", { code, reason, wasClean: true });
  }
  /** The closing handshake is over: the close event of a deferred `close()`. */
  finishClose(): void {
    if (!this.pendingClose) return;
    const { code, reason } = this.pendingClose;
    this.pendingClose = null;
    this.readyState = 3;
    this.dispatch("close", { code, reason, wasClean: true });
  }
  /** The server sent a message. */
  deliver(data: unknown): void {
    this.dispatch("message", { data });
    this.onmessage?.({ data });
  }
  /** The server closed the connection. */
  serverClose(code: number, reason: string): void {
    this.readyState = 3;
    this.dispatch("close", { code, reason, wasClean: false });
  }
}

/**
 * A Web Audio stand-in for the Zoom audio tap: every node class shares one `AudioNode` prototype
 * (like the browser), `connect`/`disconnect` write into `graph.log`, and the context makes the
 * analyser and the media-stream destination the tap asks for.
 */
export function fakeAudioGraph() {
  /** `connect`/`disconnect` calls that reached the "native" implementation, in order. */
  const log: { op: "connect" | "disconnect"; from: FakeAudioNode; to?: unknown }[] = [];
  const state = { connectThrows: null as Error | null, analyserThrows: false, sample: 0 };

  class FakeAudioNode {
    constructor(public context: FakeAudioContext) {}
    connect(destination: unknown, ...rest: unknown[]): unknown {
      if (state.connectThrows) throw state.connectThrows;
      log.push({ op: "connect", from: this, to: destination });
      void rest;
      return destination;
    }
    disconnect(destination?: unknown, ...rest: unknown[]): void {
      void rest;
      log.push({ op: "disconnect", from: this, to: destination });
    }
  }
  class FakeAudioWorkletNode extends FakeAudioNode {}
  class FakeAudioDestinationNode extends FakeAudioNode {}
  class FakeGainNode extends FakeAudioNode {}
  class FakeOscillatorNode extends FakeAudioNode {}
  class FakeCompressorNode extends FakeAudioNode {}
  class FakeMediaStreamAudioSourceNode extends FakeAudioNode {
    constructor(
      context: FakeAudioContext,
      public mediaStream: { getAudioTracks(): FakeTrack[] },
    ) {
      super(context);
    }
  }
  class FakeAnalyserNode extends FakeAudioNode {
    fftSize = 0;
    getFloatTimeDomainData(into: Float32Array): void {
      into.fill(this.context.sample ?? state.sample);
    }
  }
  class FakeMediaStreamDestinationNode extends FakeAudioNode {
    track = new FakeTrack("tap-track");
    stream = { getAudioTracks: () => [this.track] };
  }
  class FakeAudioContext extends Emitter {
    state: "running" | "closed" = "running";
    /** What this context's analysers read, when it differs from the graph's `state.sample`. */
    sample: number | null = null;
    destination = new FakeAudioDestinationNode(this);
    readonly analysers: FakeAnalyserNode[] = [];
    readonly streamDestinations: FakeMediaStreamDestinationNode[] = [];
    createAnalyser(): FakeAnalyserNode {
      if (state.analyserThrows) throw new Error("no analyser");
      const node = new FakeAnalyserNode(this);
      this.analysers.push(node);
      return node;
    }
    createMediaStreamDestination(): FakeMediaStreamDestinationNode {
      const node = new FakeMediaStreamDestinationNode(this);
      this.streamDestinations.push(node);
      return node;
    }
    removeEventListener(type: string, listener: Listener): void {
      const list = this.listeners[type];
      if (list) this.listeners[type] = list.filter((l) => l !== listener);
    }
    close(): void {
      this.state = "closed";
      this.dispatch("statechange");
    }
  }
  const win = {
    AudioNode: FakeAudioNode,
    AudioWorkletNode: FakeAudioWorkletNode,
    GainNode: FakeGainNode,
    AudioDestinationNode: FakeAudioDestinationNode,
    MediaStreamAudioSourceNode: FakeMediaStreamAudioSourceNode,
    MediaStreamAudioDestinationNode: FakeMediaStreamDestinationNode,
  };
  return {
    win,
    log,
    state,
    context: () => new FakeAudioContext(),
    classes: {
      Worklet: FakeAudioWorkletNode,
      Gain: FakeGainNode,
      Oscillator: FakeOscillatorNode,
      Compressor: FakeCompressorNode,
      MicSource: FakeMediaStreamAudioSourceNode,
      StreamSink: FakeMediaStreamDestinationNode,
    },
  };
}
