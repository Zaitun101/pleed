// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  CONTINUE_MS,
  NO_SIGNAL_MS,
  NO_SOUND_MS,
  STAY_MS,
  ZOOM_ASN_MIX,
  ZOOM_DOM_MIX,
  createZoomAdapter,
  type ZoomWindow,
} from "../../src/page/adapters/zoom";
import { ZOOM_GATE_HOLD_MS } from "../../src/page/adapters/zoom/gate";
import type { AdapterContext } from "../../src/page/adapters/types";
import { Core } from "../../src/page/core";
import { adapters } from "../../src/page/main";
import { Relay } from "../../src/content/relay";
import { FakeRecorders, FakeRuntime, FakeWindow } from "../page-helpers";
import { Emitter, FakeChannel, FakePC, FakeTrack, FakeWebSocket, fakeAudioGraph, fakeCtx } from "../fakes";
import fixture from "../fixtures/zoom/rwg.json";

const T0 = 1_796_292_930_000;
const MEETING = "12345678901";
const PATH = `/wc/${MEETING}/join`;
const RWG_URL = `wss://zoomsg01.zoom.us/wc/api/${MEETING}?type=r`;
// Users of the fixture roster (id → node key): Anna Test, Борис (renamed to «Анна Тестова»), Ведущий.
const ANNA_UID = 16778241;
const BORIS_UID = 16779265;
const ANNA = "16778240";
const BORIS = "16779264";
const VED = "16780288";
const LOUD = 0.1;

beforeEach(() => {
  vi.useFakeTimers({ now: T0, toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval", "Date"] });
});
afterEach(() => {
  vi.useRealTimers();
  document.body.replaceChildren();
});

const frames = fixture as unknown as Record<string, unknown>;
const frame = (name: string): string => JSON.stringify(frames[name]);
const speakers = (asn1: number, asn2 = 0, asn3 = 0) => JSON.stringify({ evt: 12033, seq: 1, body: { asn1, asn2, asn3 } });
const page = (html: string): HTMLElement => {
  const el = document.createElement("div");
  el.innerHTML = html;
  document.body.append(el);
  return el;
};
const activeTile = (name: string) =>
  `<div class="speaker-active-container__wrap"><div class="video-avatar__avatar-footer">${name}</div></div>`;
/** The footer audio button: its label offers the opposite action («Mute» = the mic is on). */
const micButton = (label: string): HTMLElement => page(`<div class="footer__inner"><button aria-label="${label}">mic</button></div>`);

function rig(wrap?: (ctx: AdapterContext) => AdapterContext) {
  const nowRef = {
    get t() {
      return Date.now();
    },
  };
  const graph = fakeAudioGraph();
  class RigPC extends FakePC {} // its own prototype: the data-channel hook of this rig stays here
  const gumTracks: FakeTrack[] = [];
  class FakeMediaDevices {
    getUserMedia(_constraints: unknown): Promise<{ getAudioTracks(): FakeTrack[] }> {
      const track = new FakeTrack(`gum-${gumTracks.length}`);
      gumTracks.push(track);
      return Promise.resolve({ getAudioTracks: () => [track] });
    }
  }
  const win = Object.assign(new Emitter(), {
    location: { pathname: PATH },
    WebSocket: FakeWebSocket as unknown as typeof WebSocket,
    RTCPeerConnection: RigPC,
    navigator: { mediaDevices: new FakeMediaDevices() },
    ...graph.win,
  });
  const logs: unknown[][] = [];
  const fake = fakeCtx(nowRef);
  const peerCallbacks: ((pc: RTCPeerConnection) => void)[] = [];
  const base: AdapterContext = { ...fake.ctx, onPeerConnection: (callback) => void peerCallbacks.push(callback) };
  const adapter = createZoomAdapter({ win: win as unknown as ZoomWindow, document, log: (...args) => void logs.push(args) });
  adapter.attach(wrap ? wrap(base) : base);

  const newPC = (): RigPC => {
    const pc = new RigPC();
    for (const callback of peerCallbacks) callback(pc as unknown as RTCPeerConnection);
    return pc;
  };
  const open = (url = RWG_URL) => new (win.WebSocket as unknown as new (url: string) => FakeWebSocket)(url);
  /** The conference socket with the roster delivered. */
  const joined = () => {
    const socket = open();
    socket.deliver(frame("rosterAdd"));
    return socket;
  };
  const advance = (ms: number) => vi.advanceTimersByTimeAsync(ms);
  /** A WebRTC 1.0 per-user track: stream id `<userId>+…`. */
  const userTrack = (pc: FakePC, uid: number, id = `t-${uid}`) => pc.addRemoteTrack(id, "1", "audio", [`${uid}+${id}`]).track;
  /** A WebRTC 2.0 track: a recvonly transceiver with a mid, no parseable stream id. */
  const laneTrack = (pc: FakePC, mid: string, id = `lane-${mid}`) => {
    const track = new FakeTrack(id);
    pc.dispatch("track", { track, receiver: {}, transceiver: { mid, direction: "recvonly" }, streams: [{ id: "{wmsc-stream}" }] });
    return track;
  };
  /** Zoom's WASM playout: an AudioWorkletNode connected to the destination. */
  const playback = () => {
    const actx = graph.context();
    const worklet = new graph.classes.Worklet(actx);
    worklet.connect(actx.destination);
    return { actx, worklet, track: actx.streamDestinations[0]!.track };
  };
  /** Evidence of the WASM stack: its audio DataChannel. */
  const wasmChannel = (pc = newPC()) => pc.createDataChannel("ZoomWebclientAudioDataChannel");
  const sound = (level: number) => void (graph.state.sample = level);
  const records = () => fake.calls.filter((c) => c.op === "record");
  const participants = () => records().filter((c) => c.kind === "participant");
  const lanes = () => records().filter((c) => c.kind === "lane");
  const mics = () => records().filter((c) => c.kind === "mic");
  const stops = () => fake.calls.filter((c) => c.op === "stop").map((c) => c.stream);
  const starts = () => fake.calls.filter((c) => c.op === "start");
  const ends = () => fake.calls.filter((c) => c.op === "end");
  const activity = () => fake.ofType<{ t: number; changes: { stream: string; sources: string[] }[] }>("activity");
  const changesOf = (stream: string) => activity().flatMap((a) => a.changes.filter((c) => c.stream === stream).map((c) => c.sources));
  const raws = (kind: string) => fake.ofType<{ kind: string; data: unknown }>("raw").filter((r) => r.kind === kind);
  const entries = () => fake.ofType<{ entries: Record<string, unknown>[] }>("directory").flatMap((d) => d.entries);
  return {
    ...fake,
    win,
    graph,
    logs,
    adapter,
    gumTracks,
    newPC,
    open,
    joined,
    advance,
    userTrack,
    laneTrack,
    playback,
    wasmChannel,
    sound,
    records,
    participants,
    lanes,
    mics,
    stops,
    starts,
    ends,
    activity,
    changesOf,
    raws,
    entries,
  };
}

describe("zoom adapter: matching and registration", () => {
  const adapter = () => createZoomAdapter({ win: new Emitter() as unknown as ZoomWindow, document });

  it("matches the web client's call frame on zoom.us hosts, never the PWA shell", () => {
    expect(adapter().platform).toBe("zoom");
    const at = (hostname: string, pathname: string) => adapter().matches({ hostname, pathname } as Location);
    expect(at("app.zoom.us", `/wc/${MEETING}/join`)).toBe(true);
    expect(at("app.zoom.us", `/wc/${MEETING}/join?fromPWA=1`)).toBe(true);
    expect(at("us05web.zoom.us", `/wc/join/${MEETING}`)).toBe(true);
    expect(at("acme.zoom.us", `/wc/${MEETING}/join`)).toBe(true); // vanity host
    expect(at("app.zoom.us", "/wc/home")).toBe(false); // the PWA shell: the call runs in its iframe
    expect(at("app.zoom.us", "/wc/home/meetings")).toBe(false);
    expect(at("app.zoom.us", `/j/${MEETING}`)).toBe(false);
    expect(at("zoom.us.example", `/wc/${MEETING}/join`)).toBe(false);
    expect(at("evilzoom.us", `/wc/${MEETING}/join`)).toBe(false);
  });

  it("is registered in the page entry after Discord", () => {
    expect(adapters.map((a) => a.platform)).toEqual(["meet", "telemost", "discord", "zoom"]);
    expect(adapters[3]!.matches({ hostname: "app.zoom.us", pathname: PATH } as Location)).toBe(true);
  });

  it("does not use the encoded-frame tap", () => {
    expect(adapter().encodedTap).toBeUndefined();
  });
});

describe("zoom adapter: WebRTC 1.0 (one track per user)", () => {
  it("webrtc1: each user's track is a participant stream keyed by node id", () => {
    const r = rig();
    const pc = r.newPC();
    r.userTrack(pc, ANNA_UID);
    expect(r.starts()).toEqual([{ op: "start", meta: { meeting_code: MEETING, title: "" } }]);
    r.userTrack(pc, BORIS_UID);
    expect(r.participants().map((c) => `${c.stream}:${c.participant}`)).toEqual([`p0:${ANNA}`, `p1:${BORIS}`]);
    expect(r.participants().every((c) => c.mixed === undefined)).toBe(true);
    expect(r.lanes()).toEqual([]);
    expect(r.raws("zoom.mode").map((e) => e.data)).toEqual([{ mode: "webrtc1" }]);
  });

  it("share audio is not recorded", () => {
    const r = rig();
    r.joined();
    const pc = r.newPC();
    const share = ANNA_UID + 512;
    r.userTrack(pc, share, "s1");
    r.userTrack(pc, share, "s2");
    expect(r.participants()).toEqual([]);
    expect(r.raws("zoom.share_audio")).toHaveLength(1);
  });

  it("a new track for the same user replaces the stream; mute keeps it; ended stops it", () => {
    const r = rig();
    const pc = r.newPC();
    const first = r.userTrack(pc, ANNA_UID, "a1");
    first.muted = true;
    first.dispatch("mute");
    first.muted = false;
    first.dispatch("unmute");
    expect(r.stops()).toEqual([]);
    const second = r.userTrack(pc, ANNA_UID, "a2");
    expect(r.participants().map((c) => c.stream)).toEqual(["p0", "p1"]);
    expect(r.stops()).toEqual(["p0"]);
    first.end(); // the replaced track ending changes nothing
    expect(r.stops()).toEqual(["p0"]);
    second.end();
    expect(r.stops()).toEqual(["p0", "p1"]);
  });

  it("the ended event stops the stream exactly once, the poll after it changes nothing", async () => {
    const r = rig();
    r.joined();
    const pc = r.newPC();
    r.userTrack(pc, ANNA_UID).end();
    expect(r.stops()).toEqual(["p0"]);
    pc.close();
    await r.advance(3000);
    expect(r.stops()).toEqual(["p0"]);
    expect(r.participants()).toHaveLength(1);
  });

  it("roster names the participants and follows renames", () => {
    const r = rig();
    const socket = r.joined();
    expect(r.starts()).toHaveLength(1); // the first roster message starts the session
    expect(r.entries()).toEqual([
      { participant: ANNA, name: "Anna Test", sources: [ANNA] },
      { participant: BORIS, name: "Борис", sources: [BORIS] },
      { participant: VED, name: "Ведущий", sources: [VED] },
    ]);
    socket.deliver(frame("rosterUpdateName"));
    expect(r.entries().slice(3)).toEqual([{ participant: BORIS, name: "Анна Тестова", sources: [BORIS] }]);
    socket.deliver(frame("rosterUpdateNoName")); // no dn2: the name stays
    socket.deliver(frame("rosterRemove")); // leaving keeps the name for the transcript
    expect(r.entries()).toHaveLength(4);
  });

  it("the roster entry with the page's own name is self", async () => {
    const r = rig();
    page(`<div class="video-avatar__avatar-footer">Ведущий (You)</div>`);
    r.joined();
    await r.advance(1000);
    expect(r.entries().filter((e) => e.is_self)).toEqual([{ participant: VED, name: "Ведущий", sources: [VED], is_self: true }]);
  });
});

describe("zoom adapter: WebRTC 2.0 (lanes bound to users)", () => {
  it("webrtc2: mids are lanes and associations are activity", () => {
    const r = rig();
    const socket = r.joined();
    const pc = r.newPC();
    r.laneTrack(pc, "3");
    r.laneTrack(pc, "4");
    expect(r.lanes().map((c) => `${c.stream}:${c.mixed === undefined}`)).toEqual(["m0:true", "m1:true"]);
    socket.deliver(frame("associate"));
    expect(r.changesOf("m0")).toEqual([[ANNA]]);
    expect(r.changesOf("m1")).toEqual([[BORIS]]);
    expect(r.raws("zoom.mode").map((e) => e.data)).toEqual([{ mode: "webrtc2" }]);
    expect(r.participants()).toEqual([]);
  });

  it("a mid re-bound to another user emits new activity on the same lane", () => {
    const r = rig();
    const socket = r.joined();
    const pc = r.newPC();
    r.laneTrack(pc, "3");
    socket.deliver(frame("associate"));
    socket.deliver(frame("associateNested")); // mid 3 → Борис
    socket.deliver(frame("associateNested")); // the same again: nothing new
    expect(r.changesOf("m0")).toEqual([[ANNA], [BORIS]]);
    socket.deliver(frame("associateDetach"));
    expect(r.changesOf("m0")).toEqual([[ANNA], [BORIS], []]);
    expect(r.lanes()).toHaveLength(1);
  });

  it("an association before its track is emitted when the lane starts", () => {
    const r = rig();
    const pc = r.newPC();
    const rt = pc.createDataChannel("rt_channel") as FakeChannel;
    rt.dispatch("message", { data: frame("associate") }); // via the rt_channel, before any session
    expect(r.starts()).toEqual([]);
    r.laneTrack(pc, "4");
    expect(r.starts()).toHaveLength(1);
    expect(r.changesOf("m0")).toEqual([[BORIS]]);
  });
});

describe("zoom adapter: WASM (one mix + active speaker)", () => {
  /** Roster seen, WASM evidence, the playout running and loud. */
  async function wasmCall() {
    const r = rig();
    const socket = r.joined();
    r.wasmChannel();
    const play = r.playback();
    r.sound(LOUD);
    await r.advance(100);
    return { r, socket, play };
  }

  it("wasm: records a single mixed lane with the ASN spec when the roster is visible", async () => {
    const { r, play } = await wasmCall();
    expect(r.lanes()).toEqual([{ op: "record", stream: "mix", kind: "lane", track: play.track, participant: undefined, mixed: ZOOM_ASN_MIX }]);
    expect(ZOOM_ASN_MIX).toEqual({ signal: "single", on_lag_ms: 500, off_lag_ms: ZOOM_GATE_HOLD_MS });
    expect(r.participants()).toEqual([]);
    expect(r.raws("zoom.mode").map((e) => e.data)).toEqual([{ mode: "wasm" }]);
    expect(r.starts()).toHaveLength(1);
  });

  it("asn1 drives activity while the gate is open", async () => {
    const { r, socket } = await wasmCall();
    socket.deliver(speakers(ANNA_UID));
    socket.deliver(frame("speakersThree")); // asn1 = Борис; asn2/asn3 are kept in raw only
    socket.deliver(frame("speakersThree"));
    expect(r.changesOf("mix")).toEqual([[ANNA], [BORIS]]);
    expect(r.raws("zoom.active_speakers").map((e) => e.data)).toContainEqual({ asn1: BORIS, asn2: ANNA, asn3: VED });
  });

  it("sticky speaker in silence emits no activity", async () => {
    const { r, socket } = await wasmCall();
    socket.deliver(speakers(ANNA_UID));
    r.sound(0);
    await r.advance(600);
    expect(r.changesOf("mix")).toEqual([[ANNA]]); // within the hold
    await r.advance(200);
    expect(r.changesOf("mix")).toEqual([[ANNA], []]); // asn1 unchanged, the mix silent for > 700 ms
    r.sound(LOUD);
    await r.advance(100);
    expect(r.changesOf("mix")).toEqual([[ANNA], [], [ANNA]]);
  });

  it("wasm without a conference socket uses the DOM flag and the DOM spec", async () => {
    const r = rig();
    page(activeTile("Борис"));
    r.wasmChannel();
    r.playback();
    expect(r.starts()).toHaveLength(1); // the mix lane start starts the session
    expect(r.lanes()[0]?.mixed).toEqual(ZOOM_DOM_MIX);
    expect(ZOOM_DOM_MIX).toEqual({ signal: "single", on_lag_ms: 800, off_lag_ms: ZOOM_GATE_HOLD_MS });
    r.sound(LOUD);
    await r.advance(250);
    expect(r.changesOf("mix")).toEqual([["name:Борис"]]);
    expect(r.entries()).toContainEqual({ participant: "name:Борис", name: "Борис", sources: ["name:Борис"] });
  });

  it("the DOM flag naming the owner marks that entry as self, so the daemon treats it as silence on the mix", async () => {
    const r = rig();
    page(activeTile("Ведущий (You)"));
    r.wasmChannel();
    r.playback();
    r.sound(LOUD);
    await r.advance(250);
    expect(r.changesOf("mix")).toEqual([["name:Ведущий"]]);
    expect(r.entries()).toContainEqual({ participant: "name:Ведущий", name: "Ведущий", sources: ["name:Ведущий"], is_self: true });
  });

  it("flag flipping during overlap is passed through as is", async () => {
    const r = rig();
    const tile = page(activeTile("Анна"));
    r.wasmChannel();
    r.playback();
    r.sound(LOUD);
    await r.advance(250);
    tile.innerHTML = activeTile("Борис");
    await r.advance(250);
    tile.innerHTML = activeTile("Анна");
    await r.advance(250);
    expect(r.changesOf("mix")).toEqual([["name:Анна"], ["name:Борис"], ["name:Анна"]]);
  });

  it("missing speaker signal leaves speech unattributed and reports once", async () => {
    const { r } = await wasmCall(); // roster seen: the ASN source, but no 12033 ever comes; no active tile either
    await r.advance(NO_SIGNAL_MS - 200);
    expect(r.raws("zoom.no_speaker_signal")).toEqual([]);
    await r.advance(200);
    expect(r.raws("zoom.no_speaker_signal").map((e) => e.data)).toEqual([{ source: "asn" }]);
    await r.advance(NO_SIGNAL_MS);
    await r.advance(NO_SIGNAL_MS * 2);
    expect(r.raws("zoom.no_speaker_signal").map((e) => e.data)).toEqual([{ source: "asn" }, { source: "dom" }]);
    expect(r.activity()).toEqual([]);
  });

  it("after the ASN fallback a DOM name maps to its roster id when exactly one entry has it", async () => {
    const { r } = await wasmCall();
    await r.advance(NO_SIGNAL_MS);
    const tile = page(activeTile("Ведущий"));
    await r.advance(250);
    expect(r.changesOf("mix")).toEqual([[VED]]);
    tile.innerHTML = activeTile("Незнакомец");
    await r.advance(250);
    expect(r.changesOf("mix")).toEqual([[VED], ["name:Незнакомец"]]);
  });

  it("speech while the ASN source works never reports a missing signal", async () => {
    const { r, socket } = await wasmCall();
    socket.deliver(speakers(ANNA_UID));
    await r.advance(NO_SIGNAL_MS * 3);
    expect(r.raws("zoom.no_speaker_signal")).toEqual([]);
  });

  it("failover: per-user tracks end and wasm evidence arrives → mix lane starts in the same session", async () => {
    const r = rig();
    r.joined();
    const pc = r.newPC();
    const anna = r.userTrack(pc, ANNA_UID);
    r.playback(); // a playout exists in the WebRTC stack too: not recorded
    r.sound(LOUD);
    await r.advance(5000);
    expect(r.lanes()).toEqual([]);
    anna.end();
    expect(r.stops()).toEqual(["p0"]);
    await r.advance(2900);
    expect(r.lanes()).toEqual([]); // a gap in the tracks alone is not a switch
    await r.advance(200);
    expect(r.lanes().map((c) => c.stream)).toEqual(["mix"]);
    expect(r.starts()).toHaveLength(1);
    expect(r.ends()).toEqual([]);
    expect(r.raws("zoom.mode").map((e) => e.data)).toEqual([{ mode: "webrtc1" }, { mode: "wasm" }]);
  });

  it.each([
    ["its peer connection closes", (pc: FakePC, _track: FakeTrack) => void (pc.connectionState = "closed")],
    ["it turns ended", (_pc: FakePC, track: FakeTrack) => void (track.readyState = "ended")],
  ])("failover without an ended event (%s): the poll drops the track, the mix starts in the same session", async (_name, gone) => {
    const r = rig();
    r.joined();
    const pc = r.newPC();
    const anna = r.userTrack(pc, ANNA_UID);
    r.playback();
    r.sound(LOUD);
    await r.advance(2000);
    gone(pc, anna); // what a closed connection does to its remote tracks: no event
    r.wasmChannel(); // Zoom's WASM stack takes over
    expect(r.lanes()).toEqual([]);
    await r.advance(1000);
    expect(r.stops()).toEqual(["p0"]);
    expect(r.lanes().map((c) => c.stream)).toEqual(["mix"]);
    expect(r.starts()).toHaveLength(1);
    expect(r.ends()).toEqual([]);
    expect(r.raws("zoom.mode").map((e) => e.data)).toEqual([{ mode: "webrtc1" }, { mode: "wasm" }]);
    await r.advance(3000);
    expect(r.stops()).toEqual(["p0"]); // stopped once
  });

  it("a per-user track going live stops the mix lane", async () => {
    const { r } = await wasmCall();
    expect(r.lanes().map((c) => c.stream)).toEqual(["mix"]);
    r.userTrack(r.newPC(), ANNA_UID);
    expect(r.stops()).toEqual(["mix"]);
    expect(r.participants().map((c) => c.stream)).toEqual(["p0"]);
    expect(r.raws("zoom.mode").map((e) => e.data)).toEqual([{ mode: "wasm" }, { mode: "webrtc1" }]);
  });

  it("a second playout takes the mix while live; when it goes, the earlier live one is recorded again", async () => {
    const { r, socket, play } = await wasmCall();
    r.sound(0);
    await r.advance(ZOOM_GATE_HOLD_MS + 100); // the first one is silent: nothing is lost by trying the new one
    const second = r.playback();
    expect(r.lanes().map((c) => c.stream)).toEqual(["mix", "mix2"]);
    expect(r.lanes()[1]?.track).toBe(second.track);
    expect(r.stops()).toEqual(["mix"]);
    expect(r.raws("zoom.playouts").map((e) => e.data)).toEqual([{ count: 2 }]);
    second.worklet.disconnect();
    expect(r.stops()).toEqual(["mix", "mix2"]);
    expect(r.lanes().map((c) => c.stream)).toEqual(["mix", "mix2", "mix3"]);
    expect(r.lanes()[2]?.track).toBe(play.track);
    // the earlier playout's level drives the gate again (the gone one's tap is closed and reads silence)
    r.sound(LOUD);
    socket.deliver(speakers(ANNA_UID));
    await r.advance(100);
    expect(r.changesOf("mix3")).toEqual([[ANNA]]);
    // never two at once: the first playout going too leaves no mix
    play.worklet.disconnect();
    expect(r.stops()).toEqual(["mix", "mix2", "mix3"]);
    expect(r.lanes()).toHaveLength(3);
  });

  it("a second, silent playout does not take the mix from one that has sound; the one with sound is recorded", async () => {
    const { r, play } = await wasmCall();
    play.actx.sample = LOUD;
    r.sound(0);
    const second = r.playback();
    await r.advance(2000);
    expect(r.lanes().map((c) => c.stream)).toEqual(["mix"]);
    // both have sound: no hopping between them
    second.actx.sample = LOUD;
    await r.advance(2000);
    expect(r.lanes().map((c) => c.stream)).toEqual(["mix"]);
    // only the second has: it is the call now, and never both at once
    play.actx.sample = 0;
    await r.advance(ZOOM_GATE_HOLD_MS + 200);
    expect(r.lanes().map((c) => [c.stream, c.track])).toEqual([["mix", play.track], ["mix2", second.track]]);
    expect(r.stops()).toEqual(["mix"]);
  });

  it("Zoom 7.3.0: the playout through a gain is the mix; leaving and joining the call's audio makes a new one", async () => {
    const r = rig();
    r.joined();
    r.wasmChannel();
    const actx = r.graph.context();
    const worklet = new r.graph.classes.Worklet(actx);
    const gain = new r.graph.classes.Gain(actx);
    const sink = new r.graph.classes.StreamSink(actx);
    worklet.connect(gain);
    gain.connect(sink);
    expect(r.lanes().map((c) => c.stream)).toEqual(["mix"]);
    gain.disconnect(sink);
    expect(r.stops()).toEqual(["mix"]);
    gain.connect(new r.graph.classes.StreamSink(actx));
    expect(r.lanes().map((c) => c.stream)).toEqual(["mix", "mix2"]);
    expect(r.starts()).toHaveLength(1);
  });

  it("the call's audio left and joined again with no conference socket is one recording, however long the pause", async () => {
    const r = rig();
    r.wasmChannel();
    const people = page(`<div id="participant"><button aria-label="open the participants list pane, 2 participants">p</button></div>`);
    r.playback().worklet.disconnect();
    await r.advance(STAY_MS - 5000);
    r.playback();
    expect(r.starts()).toHaveLength(1);
    expect(r.ends()).toEqual([]);
    expect(r.lanes().map((c) => c.stream)).toEqual(["mix", "mix2"]);
    people.remove();
  });

  it("a session with no sound ends: soon once the meeting is gone from the page, in STAY_MS if the page never says", async () => {
    for (const gone of [true, false]) {
      const r = rig();
      r.wasmChannel();
      const people = page(`<div id="participant"><button aria-label="open the participants list pane, 2 participants">p</button></div>`);
      r.playback().worklet.disconnect();
      await r.advance(60_000);
      expect(r.ends()).toEqual([]);
      if (gone) people.remove();
      await r.advance(gone ? 2000 : STAY_MS - 60_000 + 2000);
      expect(r.ends()).toMatchObject([{ reason: "left" }]);
      people.remove();
    }
  });

  it("a new playout after a gap is mix2", async () => {
    const { r, play } = await wasmCall();
    play.worklet.disconnect();
    expect(r.stops()).toEqual(["mix"]);
    r.playback();
    expect(r.lanes().map((c) => c.stream)).toEqual(["mix", "mix2"]);
  });
});

describe("zoom adapter: the microphone", () => {
  it("mic recorded only while zoom shows unmuted; unknown state records nothing (WebRTC)", async () => {
    const r = rig();
    r.joined();
    const pc = r.newPC();
    r.userTrack(pc, ANNA_UID);
    pc.senders.push({ track: new FakeTrack("mic-1") });
    await r.advance(2000);
    expect(r.mics()).toEqual([]); // no button: unknown
    const button = micButton("Unmute");
    await r.advance(1000);
    expect(r.mics()).toEqual([]); // muted
    button.innerHTML = `<div class="footer__inner"><button aria-label="Mute">mic</button></div>`;
    await r.advance(1000);
    expect(r.mics().map((c) => `${c.stream}:${(c.track as FakeTrack).id}`)).toEqual(["mic:mic-1"]);
    button.innerHTML = `<div class="footer__inner"><button aria-label="Unmute">mic</button></div>`;
    await r.advance(1000);
    expect(r.stops()).toEqual(["mic"]);
  });

  it("mic recorded only while zoom shows unmuted; unknown state records nothing (WASM, the page's own mic only)", async () => {
    const r = rig();
    r.joined();
    r.wasmChannel();
    const play = r.playback();
    // Zoom's mic: getUserMedia, then a MediaStreamAudioSourceNode into its graph.
    const stream = await (r.win.navigator.mediaDevices as unknown as { getUserMedia(c: unknown): Promise<{ getAudioTracks(): FakeTrack[] }> }).getUserMedia({
      audio: true,
    });
    const actx = r.graph.context();
    new r.graph.classes.MicSource(actx, stream).connect(new r.graph.classes.Compressor(actx));
    // A source of another track (our recorder of the mix, say) is not the mic.
    new r.graph.classes.MicSource(actx, { getAudioTracks: () => [play.track] }).connect(new r.graph.classes.Compressor(actx));
    await r.advance(2000);
    expect(r.mics()).toEqual([]); // unknown state
    const button = micButton("Mute");
    await r.advance(1000);
    expect(r.mics().map((c) => c.track)).toEqual([r.gumTracks[0]]);
    button.innerHTML = `<div class="footer__inner"><button aria-label="Unmute">mic</button></div>`;
    await r.advance(1000);
    expect(r.stops()).toContain("mic");
  });

  it("a host's «Mute All» in the participants panel never reads as our mic on while our button says Unmute", async () => {
    const r = rig();
    r.joined();
    const pc = r.newPC();
    r.userTrack(pc, ANNA_UID);
    pc.senders.push({ track: new FakeTrack("mic-1") });
    page(`<div class="participants-section-container__participants-footer"><button aria-label="Mute All">all</button></div>`);
    page(`<div class="footer__inner"><button class="join-audio-container__btn" aria-label="Unmute">mic</button></div>`);
    await r.advance(3000);
    expect(r.mics()).toEqual([]);
  });

  it("our own recorders' sources never evict the page's mic source (WASM)", async () => {
    const r = rig();
    r.joined();
    r.wasmChannel();
    r.playback();
    const stream = await (r.win.navigator.mediaDevices as unknown as { getUserMedia(c: unknown): Promise<{ getAudioTracks(): FakeTrack[] }> }).getUserMedia({
      audio: true,
    });
    const actx = r.graph.context();
    new r.graph.classes.MicSource(actx, stream).connect(new r.graph.classes.Compressor(actx));
    for (let i = 0; i < 12; i++) {
      const other = new FakeTrack(`rec-${i}`);
      new r.graph.classes.MicSource(actx, { getAudioTracks: () => [other] }).connect(new r.graph.classes.Compressor(actx));
    }
    micButton("Mute");
    await r.advance(1000);
    expect(r.mics().map((c) => c.track)).toEqual([r.gumTracks[0]]);
  });

  it("a mic that was on before the session is recorded at its start, not before", async () => {
    const r = rig();
    micButton("Mute");
    const pc = r.newPC();
    pc.senders.push({ track: new FakeTrack("mic-1") });
    await r.advance(3000);
    expect(r.records()).toEqual([]);
    r.joined();
    expect(r.mics().map((c) => c.stream)).toEqual(["mic"]);
  });
});

describe("zoom adapter: bot wall", () => {
  it("bot wall posts zoom_blocked once and starts no session", async () => {
    const r = rig();
    page(`<p>Automated bots aren't allowed to join this meeting.</p>`);
    await r.advance(5000);
    expect(r.notices).toEqual([{ kind: "zoom_blocked" }]);
    expect(r.starts()).toEqual([]);
  });

  it("no wall, no notice", async () => {
    const r = rig();
    page(`<p>Waiting for the host to start this meeting.</p>`);
    await r.advance(3000);
    expect(r.notices).toEqual([]);
  });
});

describe("zoom adapter: the call's lifetime", () => {
  it("socket closed ends with left after 3 s; a new socket within 3 s continues", async () => {
    const r = rig();
    const first = r.joined();
    r.userTrack(r.newPC(), ANNA_UID);
    first.serverClose(1006, "");
    await r.advance(1000);
    const second = r.open(); // a reconnect (breakout, failover): same page, same session
    second.deliver(frame("rosterAdd"));
    await r.advance(CONTINUE_MS * 2);
    expect(r.ends()).toEqual([]);
    second.close(1000, "");
    await r.advance(CONTINUE_MS - 100);
    expect(r.ends()).toEqual([]);
    await r.advance(200);
    expect(r.ends()).toEqual([{ op: "end", reason: "left" }]);
    expect(r.starts()).toHaveLength(1);
  });

  it("other sockets (media, binary) are not the conference socket", async () => {
    const r = rig();
    r.joined();
    r.userTrack(r.newPC(), ANNA_UID);
    const media = r.open(`wss://zoomwm01.zoom.us/wc/media/${MEETING}`);
    media.deliver(new ArrayBuffer(16));
    media.close(1000, "");
    await r.advance(CONTINUE_MS * 2);
    expect(r.ends()).toEqual([]);
  });

  it("pagehide ends with page_closed", () => {
    const r = rig();
    r.joined();
    r.win.dispatch("pagehide");
    r.win.dispatch("pagehide");
    expect(r.ends()).toEqual([{ op: "end", reason: "page_closed" }]);
  });

  it("without a conference socket: no live track and no playout for 3 s ends with left", async () => {
    const r = rig();
    r.wasmChannel();
    const play = r.playback();
    await r.advance(5000);
    expect(r.ends()).toEqual([]);
    play.worklet.disconnect();
    await r.advance(CONTINUE_MS + 1000);
    expect(r.ends()).toEqual([{ op: "end", reason: "left" }]);
    await r.advance(5000);
    expect(r.starts()).toHaveLength(1);
  });

  it("a playout still running after the end does not start a new session; a new one does", async () => {
    const r = rig();
    const socket = r.joined();
    r.wasmChannel();
    r.playback();
    socket.close(1000, "");
    await r.advance(CONTINUE_MS + 100);
    expect(r.ends()).toHaveLength(1);
    await r.advance(5000);
    expect(r.starts()).toHaveLength(1);
    r.playback();
    expect(r.starts()).toHaveLength(2);
  });

  it("waits for the core to finish closing the previous session, then starts the new one", async () => {
    let held = false;
    const r = rig((ctx) => ({
      ...ctx,
      sessionId: () => (held ? "zoom-previous" : ctx.sessionId()),
      endSession: (reason) => {
        held = true; // the core is still stopping recorders
        ctx.endSession(reason);
      },
    }));
    const first = r.joined();
    first.close(1000, "");
    await r.advance(CONTINUE_MS + 100);
    expect(r.ends()).toHaveLength(1);
    r.joined(); // a second call in the same frame
    await r.advance(300);
    expect(r.starts()).toHaveLength(1); // the old session would have been handed back
    held = false;
    await r.advance(150);
    expect(r.starts()).toHaveLength(2);
  });
});

describe("zoom adapter: keys and safety", () => {
  it("the media key appears in no event and no log line", async () => {
    const r = rig();
    const socket = r.joined();
    const pc = r.newPC();
    const rt = pc.createDataChannel("rt_channel") as FakeChannel;
    r.userTrack(pc, ANNA_UID);
    socket.deliver(frame("mediaKey"));
    rt.dispatch("message", { data: frame("rtChannelKey") });
    socket.deliver(frame("unknown"));
    r.wasmChannel();
    r.playback();
    r.sound(LOUD);
    await r.advance(NO_SIGNAL_MS * 3);
    socket.deliver(frame("mediaKey"));
    r.win.dispatch("pagehide");
    const all = JSON.stringify([r.events, r.calls.map((c) => c.meta), r.logs, r.notices]);
    expect(all).not.toContain("KEY-NOT-REAL");
    expect(all).not.toContain("encryptKey");
  });

  it("malformed frames never throw into the page and emit nothing", () => {
    const r = rig();
    const socket = r.joined();
    const before = r.events.length;
    for (const data of ["not json", "[]", "5", "null", '{"evt":7937,"body":5}', new ArrayBuffer(8), 42, undefined, frame("badJson")]) {
      expect(() => socket.deliver(data)).not.toThrow();
    }
    expect(r.events).toHaveLength(before);
  });

  it("a context that throws never throws into the page, and is logged once per kind", () => {
    const r = rig((ctx) => ({
      ...ctx,
      emit: () => {
        throw new Error("emit broke");
      },
    }));
    const socket = r.open();
    expect(() => socket.deliver(frame("rosterAdd"))).not.toThrow();
    expect(() => socket.deliver(frame("rosterUpdateName"))).not.toThrow();
    expect(r.logs.length).toBeGreaterThan(0);
    expect(r.logs.length).toBeLessThanOrEqual(2);
  });

  it("defines no globals and leaves the page's getUserMedia result alone", async () => {
    const before = new Set(Object.getOwnPropertyNames(globalThis));
    const r = rig();
    r.joined();
    r.userTrack(r.newPC(), ANNA_UID);
    const added = Object.getOwnPropertyNames(globalThis).filter((name) => !before.has(name));
    expect(added).toEqual([]);
    const devices = r.win.navigator.mediaDevices as unknown as { getUserMedia(c: unknown): Promise<{ getAudioTracks(): FakeTrack[] }> };
    const stream = await devices.getUserMedia({ audio: true });
    expect(stream.getAudioTracks()).toEqual([r.gumTracks[0]]);
  });
});

describe("zoom adapter with the real core and relay", () => {
  function setup() {
    const graph = fakeAudioGraph();
    const win = new FakeWindow();
    Object.assign(win, {
      location: { hostname: "app.zoom.us", pathname: PATH, href: `https://app.zoom.us${PATH}?fromPWA=1` },
      WebSocket: FakeWebSocket,
      ...graph.win,
    });
    win.RTCPeerConnection = FakePC as unknown as typeof RTCPeerConnection; // the core hooks this class
    const runtime = new FakeRuntime();
    runtime.config = { paired: true, platforms: { zoom: { enabled: true, start: "always" } }, exclude: [] };
    const relay = new Relay({ win, runtime, log: () => undefined });
    const recorders = new FakeRecorders();
    const core = new Core({
      win,
      adapters: [createZoomAdapter({ win: win as never, document, log: () => undefined })],
      recorders: () => recorders,
      log: () => undefined,
    });
    relay.start();
    core.start();
    const Socket = (win as unknown as { WebSocket: new (url: string) => FakeWebSocket }).WebSocket;
    const newPC = () => new win.RTCPeerConnection() as unknown as FakePC;
    const events = () => runtime.forwarded.flatMap((m) => (m.kind === "events" ? m.events : []));
    return { win, graph, runtime, recorders, Socket, newPC, events };
  }

  it("through Core and Relay (WebRTC 1.0): per-user streams with their node ids, names, chunks, end", async () => {
    const s = setup();
    const socket = new s.Socket(RWG_URL);
    socket.deliver(frame("rosterAdd"));
    const pc = s.newPC();
    pc.addRemoteTrack("a1", "1", "audio", [`${ANNA_UID}+a1`]);
    socket.deliver(frame("mediaKey"));
    await vi.advanceTimersByTimeAsync(0);
    s.recorders.chunk(0);
    await vi.advanceTimersByTimeAsync(0); // Zoom has no title: the relay does not wait for one

    const events = s.events();
    expect(events.find((e) => e.type === "session_start")).toMatchObject({ platform: "zoom", meeting_code: MEETING });
    expect(events.find((e) => e.type === "stream_added")).toMatchObject({ stream: "p0", kind: "participant", participant: ANNA });
    const entries = events.flatMap((e) => (e.type === "directory" ? e.entries : []));
    expect(entries).toContainEqual({ participant: ANNA, name: "Anna Test", sources: [ANNA] });
    expect(s.runtime.forwarded.some((m) => m.kind === "chunk")).toBe(true);
    expect(JSON.stringify(s.runtime.forwarded)).not.toContain("KEY-NOT-REAL");

    s.win.fire("pagehide");
    await vi.advanceTimersByTimeAsync(2000);
    expect(s.runtime.eventTypes.filter((t) => t === "session_end")).toEqual(["session_end"]);
  });

  it("through Core and Relay (WASM): one mixed lane with the ASN spec and asn1 activity", async () => {
    const s = setup();
    const socket = new s.Socket(RWG_URL);
    socket.deliver(frame("rosterAdd"));
    s.newPC().createDataChannel("ZoomWebclientAudioDataChannel");
    const actx = s.graph.context();
    new s.graph.classes.Worklet(actx).connect(actx.destination);
    s.graph.state.sample = LOUD;
    await vi.advanceTimersByTimeAsync(100);
    socket.deliver(speakers(BORIS_UID));
    s.recorders.chunk(0);
    await vi.advanceTimersByTimeAsync(0); // Zoom has no title: the relay does not wait for one

    const events = s.events();
    expect(events.filter((e) => e.type === "stream_added")).toEqual([
      expect.objectContaining({ stream: "mix", kind: "lane", mixed: ZOOM_ASN_MIX }),
    ]);
    expect(events.filter((e) => e.type === "activity")).toContainEqual(
      expect.objectContaining({ changes: [{ stream: "mix", sources: [BORIS] }] }),
    );
    expect(events.filter((e) => e.type === "raw" && e.kind === "zoom.mode")).toEqual([
      expect.objectContaining({ data: { mode: "wasm" } }),
    ]);
  });
});

describe("zoom adapter: a call that cannot be heard", () => {
  const people = (n: number) => page(`<div id="participant"><button aria-label="open the participants list pane, ${n} participants">p</button></div>`);
  const relabel = (el: HTMLElement, label: string) => el.querySelector("button")!.setAttribute("aria-label", label);

  it("in the call's sound with no playout for 12 s: said once, with the meeting's number", async () => {
    const r = rig();
    r.wasmChannel();
    micButton("unmute my microphone");
    await r.advance(NO_SOUND_MS - 1000);
    expect(r.soundMissing).toEqual([]);
    await r.advance(3000);
    expect(r.soundMissing).toEqual([{ missing: true, code: MEETING }]);
    await r.advance(60_000);
    expect(r.soundMissing).toHaveLength(1);
    expect(NO_SOUND_MS).toBeGreaterThanOrEqual(10_000);
    expect(NO_SOUND_MS).toBeLessThanOrEqual(15_000);
  });

  it("is taken back when the sound is found, and the session starts", async () => {
    const r = rig();
    r.wasmChannel();
    micButton("mute my microphone");
    await r.advance(15_000);
    r.playback();
    await r.advance(1000);
    expect(r.soundMissing.map((m) => m.missing)).toEqual([true, false]);
    expect(r.starts()).toHaveLength(1);
  });

  it("a session that has only the roster is not a recording: said as well", async () => {
    const r = rig();
    r.joined();
    r.wasmChannel();
    micButton("mute my microphone");
    await r.advance(15_000);
    expect(r.starts()).toHaveLength(1);
    expect(r.soundMissing.map((m) => m.missing)).toEqual([true]);
  });

  it("the sound lost in the middle of a call is said; leaving the call takes it back", async () => {
    const r = rig();
    r.wasmChannel();
    const button = micButton("mute my microphone");
    const play = r.playback();
    await r.advance(60_000);
    expect(r.soundMissing).toEqual([]);
    play.worklet.disconnect();
    await r.advance(15_000);
    expect(r.soundMissing.map((m) => m.missing)).toEqual([true]);
    button.remove();
    await r.advance(5000);
    expect(r.soundMissing.map((m) => m.missing)).toEqual([true, false]);
  });

  it("a toolbar redrawn for a moment neither hides nor delays it", async () => {
    const r = rig();
    r.wasmChannel();
    let button = micButton("mute my microphone");
    for (let i = 0; i < 4; i++) {
      await r.advance(4000);
      button.remove();
      await r.advance(1000);
      button = micButton("mute my microphone");
    }
    expect(r.soundMissing.map((m) => m.missing)).toEqual([true]);
  });

  it.each<[string, (r: ReturnType<typeof rig>) => void]>([
    ["everybody is silent (the playout is there)", (r) => (micButton("mute my microphone"), void r.playback())],
    ["the join page or a waiting room: no audio button", () => undefined],
    ["the sound is not joined yet", () => void micButton("join audio")],
    ["the meeting is full or over: nobody in it", () => (micButton("mute my microphone"), void people(0))],
  ])("no false alarm: %s", async (_name, set) => {
    const r = rig();
    r.wasmChannel(); // Zoom opens it on the join page already
    set(r);
    await r.advance(120_000);
    expect(r.soundMissing).toEqual([]);
  });

  it("no false alarm after the user left the call's audio on purpose", async () => {
    const r = rig();
    r.wasmChannel();
    const button = micButton("mute my microphone");
    const play = r.playback();
    await r.advance(5000);
    play.worklet.disconnect();
    relabel(button, "join audio");
    await r.advance(60_000);
    expect(r.soundMissing).toEqual([]);
  });

  it("no false alarm in a WebRTC stack with nobody talking: tracks may come with a voice", async () => {
    const r = rig();
    micButton("mute my microphone");
    people(5);
    r.newPC().createDataChannel("rt_channel");
    await r.advance(60_000);
    expect(r.soundMissing).toEqual([]);
    const other = rig(); // no mode evidence, but a peer connection that receives audio
    other.newPC().receivers.push({ track: new FakeTrack("remote") });
    await other.advance(60_000);
    expect(other.soundMissing).toEqual([]);
  });

  it("an audio stack the adapter does not know: said once there is somebody to hear", async () => {
    const r = rig();
    micButton("mute my microphone");
    const button = people(1);
    await r.advance(60_000);
    expect(r.soundMissing).toEqual([]);
    relabel(button, "open the participants list pane, 2 participants");
    await r.advance(15_000);
    expect(r.soundMissing.map((m) => m.missing)).toEqual([true]);
  });

  it("a laptop that slept is not a call without sound", async () => {
    const r = rig();
    r.wasmChannel();
    micButton("mute my microphone");
    await r.advance(3000);
    vi.setSystemTime(Date.now() + 3_600_000);
    await r.advance(3000);
    expect(r.soundMissing).toEqual([]);
  });
});
