/** Fakes for the page side: a window with synchronous postMessage, a runtime, recorders, an adapter. */
import { vi } from "vitest";
import type { Adapter, AdapterContext } from "../src/page/adapters/types";
import { Core } from "../src/page/core";
import type { Chunk, RecordingEnd, Recorders, StartInfo, TrackRecording } from "../src/page/recorder";
import { Relay, type RelayRuntime } from "../src/content/relay";
import type { AlertBanner, AlertOptions } from "../src/content/alert";
import type { Banner, BannerOptions } from "../src/content/consent";
import type { ConfigReply, MessageSender, ToBackground } from "../src/shared/messages";

export class FakeRTC {
  static constructed = 0;
  static generateCertificate() {
    return "cert";
  }
  constructor(public config?: unknown) {
    FakeRTC.constructed++;
  }
}

export class FakeWindow {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any -- listeners of several event types
  readonly listeners: Record<string, ((event: any) => void)[]> = {};
  readonly posted: Record<string, unknown>[] = [];
  RTCPeerConnection: typeof RTCPeerConnection = FakeRTC as unknown as typeof RTCPeerConnection;
  webkitRTCPeerConnection: typeof RTCPeerConnection = FakeRTC as unknown as typeof RTCPeerConnection;
  location = { href: "https://meet.example/abc-defg-hij" } as unknown as Location;
  navigator = { userAgent: "Mozilla/5.0 Chrome/120.0.0.0 Safari/537.36", language: "en-US" };
  document = {} as Document;
  /** Make `postMessage` throw once (a DataCloneError, say). */
  throwOnPost: Error | null = null;

  /** Same-window postMessage, delivered synchronously with `source` set like the browser does. */
  postMessage(data: unknown): void {
    if (this.throwOnPost) {
      const error = this.throwOnPost;
      this.throwOnPost = null;
      throw error;
    }
    this.posted.push(data as Record<string, unknown>);
    this.deliver(data, this);
  }
  deliver(data: unknown, source: unknown): void {
    for (const listener of this.listeners.message ?? []) listener({ source, data });
  }
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  addEventListener(type: string, listener: (event: any) => void): void {
    (this.listeners[type] ??= []).push(listener);
  }
  fire(type: string): void {
    for (const listener of this.listeners[type] ?? []) listener({});
  }
  /** What the page posted to the relay / the relay to the page, by `type` / `cmd`. */
  fromPage(type: string): Record<string, unknown>[] {
    return this.posted.filter((m) => m.from === "page" && m.type === type);
  }
  fromRelay(cmd: string): Record<string, unknown>[] {
    return this.posted.filter((m) => m.from === "relay" && m.cmd === cmd);
  }
}

export const ME = "abcdefghijklmnopabcdefghijklmnop";
export const ORIGIN = `chrome-extension://${ME}/`;

export class FakeRuntime implements RelayRuntime {
  id = ME;
  origin = ORIGIN;
  version = "0.1.0";
  sent: ToBackground[] = [];
  /** Like an orphaned content script after an extension reload: `sendMessage` throws at once. */
  throwSync: Error | null = null;
  /** `chrome.runtime?.id` is gone. */
  alive = true;
  isAlive = () => this.alive;
  config: ConfigReply | "hang" | "fail" = { paired: true, platforms: { meet: { enabled: true, start: "always" } }, exclude: [] };
  private listeners: Parameters<RelayRuntime["onMessage"]["addListener"]>[0][] = [];
  onMessage = { addListener: (listener: Parameters<RelayRuntime["onMessage"]["addListener"]>[0]) => void this.listeners.push(listener) };

  sendMessage(message: ToBackground): Promise<unknown> {
    if (this.throwSync) throw this.throwSync;
    this.sent.push(message);
    if (message.kind !== "get_config") return Promise.resolve({ ok: true });
    if (this.config === "hang") return new Promise(() => undefined);
    if (this.config === "fail") return Promise.reject(new Error("no background"));
    return Promise.resolve(this.config);
  }

  /** What the background received, without the config requests. */
  get forwarded(): ToBackground[] {
    return this.sent.filter((m) => m.kind !== "get_config");
  }
  get eventTypes(): string[] {
    return this.forwarded.flatMap((m) => (m.kind === "events" ? m.events.map((e) => e.type) : []));
  }

  /** A command from the popup, or from any sender. */
  command(message: unknown, sender: MessageSender = { id: ME, url: `${ORIGIN}popup.html` }): unknown {
    let response: unknown;
    for (const listener of this.listeners) listener(message, sender, (r) => (response = r));
    return response;
  }
}

/** Recorders that hand out controllable recordings. */
export class FakeRecorders implements Recorders {
  readonly started: {
    track: MediaStreamTrack;
    onChunk: (c: Chunk) => void;
    onEnded: (reason: RecordingEnd) => void;
    seq: number;
    stopped: boolean;
    finalChunkOnStop: boolean;
    announce: (info: StartInfo) => void;
  }[] = [];
  failNext = false;
  /** Do not report `started` until the test calls `announce(index)`. */
  holdStart = false;
  start(track: MediaStreamTrack, onChunk: (chunk: Chunk) => void, onEnded: (reason: RecordingEnd) => void = () => undefined): TrackRecording {
    if (this.failNext) {
      this.failNext = false;
      throw new Error("MediaRecorder unsupported");
    }
    let announce: (info: StartInfo) => void = () => undefined;
    const started = new Promise<StartInfo>((resolve) => (announce = resolve));
    if (!this.holdStart) announce({ at: Date.now(), running: true });
    const entry = { track, onChunk, onEnded, seq: 0, stopped: false, finalChunkOnStop: true, announce };
    this.started.push(entry);
    return {
      started,
      stop: async () => {
        if (entry.stopped) return;
        if (entry.finalChunkOnStop) this.chunk(this.started.indexOf(entry), "final");
        entry.stopped = true;
        announce({ at: Date.now(), running: false });
      },
    };
  }
  chunk(index: number, data = "AAAA"): void {
    const entry = this.started[index]!;
    entry.onChunk({ seq: entry.seq++, t: Date.now(), data });
  }
  announce(index: number, info: StartInfo = { at: Date.now(), running: true }): void {
    this.started[index]!.announce(info);
  }
  /** The browser ended the recording on its own (a recorder error, the track ended). */
  end(index: number, reason: RecordingEnd): void {
    this.started[index]!.onEnded(reason);
  }
}

export const track = (id = "t1") => ({ id, kind: "audio" }) as unknown as MediaStreamTrack;

export function testAdapter(overrides: Partial<Adapter> = {}) {
  const state: { ctx: AdapterContext | null; pcs: unknown[] } = { ctx: null, pcs: [] };
  const adapter: Adapter = {
    platform: "meet",
    matches: () => true,
    attach(ctx) {
      state.ctx = ctx;
      ctx.onPeerConnection((pc) => state.pcs.push(pc));
    },
    ...overrides,
  };
  return { adapter, state, ctx: () => state.ctx! };
}

export interface FakeBanner {
  options: BannerOptions;
  closed: boolean;
}

export interface FakeAlert {
  options: AlertOptions;
  closed: boolean;
}

export function makeRig(
  options: {
    mode?: string;
    enabled?: boolean;
    paired?: boolean;
    exclude?: string[];
    config?: ConfigReply | "hang" | "fail";
    random?: () => number;
  } = {},
) {
  const win = new FakeWindow();
  const runtime = new FakeRuntime();
  runtime.config = options.config ?? {
    paired: options.paired ?? true,
    platforms: { meet: { enabled: options.enabled ?? true, start: options.mode ?? "always" } },
    exclude: options.exclude ?? [],
  };
  const banners: FakeBanner[] = [];
  const alerts: FakeAlert[] = [];
  const logs: unknown[][] = [];
  const log = (...args: unknown[]) => void logs.push(args);
  const relay = new Relay({
    win,
    runtime,
    log,
    showBanner: (opts): Banner => {
      // like the real banner: it closes itself when the user answers
      const banner: FakeBanner = { options: { ...opts, onDecision: (d) => (void (banner.closed = true), opts.onDecision(d)) }, closed: false };
      banners.push(banner);
      return { host: {} as HTMLElement, root: {} as ShadowRoot, close: () => void (banner.closed = true) };
    },
    showAlert: (opts): AlertBanner => {
      const alert: FakeAlert = { options: opts, closed: false };
      alerts.push(alert);
      return { host: {} as HTMLElement, root: {} as ShadowRoot, close: () => void (alert.closed = true) };
    },
  });
  const recorders = new FakeRecorders();
  const page = testAdapter();
  const core = new Core({ win, adapters: [page.adapter], recorders: () => recorders, log, random: options.random });
  relay.start();
  core.start();
  const flush = () => vi.advanceTimersByTimeAsync(0);
  /** Join the call and let the relay answer. */
  const join = async (title = "", code = "abc-defg-hij") => {
    const id = page.ctx().startSession({ meeting_code: code, title });
    await flush();
    return id;
  };
  /** Record a track and let the page announce it (the announcement waits for the recorder's start). */
  const addStream = async (stream = "s0") => {
    page.ctx().recordTrack(stream, "participant", track(stream), `p-${stream}`);
    await flush();
  };
  return { win, runtime, relay, core, recorders, page, banners, alerts, logs, flush, join, addStream };
}
