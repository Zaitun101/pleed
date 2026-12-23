// Injected into a locally fulfilled page before pleed, never into a real call.
const NativePC = RTCPeerConnection;
const NativeAudioContext = AudioContext;
const contexts = [];
window.AudioContext = class extends NativeAudioContext {
  constructor(...args) { super(...args); contexts.push(this); }
};
window.WebSocket = class extends EventTarget {
  send() {}
  message(data) { this.dispatchEvent(new MessageEvent("message", { data: JSON.stringify(data) })); }
};
const trace = [];
window.addEventListener("message", ({ data }) => {
  if (data?.__ct === "pleed/1" && data.from === "page") trace.push(data);
});

window.syntheticMix = async () => {
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  const socket = new WebSocket("wss://goloom.strm.yandex.net/ws");
  socket.send(JSON.stringify({ hello: { participantId: "me", participantMeta: { name: "Synthetic Me" } } }));
  socket.message({ updateDescription: { description: [
    { id: "alice", meta: { name: "Synthetic A" } }, { id: "bob", meta: { name: "Synthetic B" } },
  ] } });
  const activity = (...ids) => socket.message({ slotsConfig: { slots: ids.map(participantId => ({ participant: { participantId }, vad: true })) } });
  const source = new AudioContext();
  await source.resume();
  const toneBus = () => {
    const destination = source.createMediaStreamDestination();
    const gains = [443, 701].map(frequency => {
      const tone = source.createOscillator(), gain = source.createGain();
      tone.frequency.value = frequency; gain.gain.value = 0;
      tone.connect(gain).connect(destination); tone.start(); return gain;
    });
    return { track: destination.stream.getAudioTracks()[0], levels: (...values) => values.forEach((v, i) => gains[i].gain.value = v) };
  };
  const a = toneBus(), b = toneBus();
  const sender = new NativePC({ iceServers: [] });
  const receiver = new RTCPeerConnection({ iceServers: [] });
  const primary = sender.addTransceiver(a.track, { direction: "sendonly" });
  sender.addTransceiver(b.track, { direction: "sendonly" });
  const tracks = [];
  receiver.addEventListener("track", e => { if (!tracks.some(t => t.track === e.track)) tracks.push(e); });
  // Change mids before setting the sender's local description, so the RTP mids really match too.
  const mids = sdp => sdp.split("\r\n").map(line => {
    const name = mid => ({ 0: "audio_AA", 1: "audio_AB" })[mid] ?? mid;
    if (line.startsWith("a=mid:")) return "a=mid:" + name(line.slice(6));
    if (line.startsWith("a=group:BUNDLE ")) return "a=group:BUNDLE " + line.slice(15).split(" ").map(name).join(" ");
    return line;
  }).join("\r\n");
  const gathered = pc => pc.iceGatheringState === "complete" ? Promise.resolve() : new Promise(resolve => {
    pc.addEventListener("icegatheringstatechange", () => { if (pc.iceGatheringState === "complete") resolve(); });
  });
  async function negotiate() {
    const offer = await sender.createOffer();
    await sender.setLocalDescription({ type: "offer", sdp: mids(offer.sdp) }); await gathered(sender);
    await receiver.setRemoteDescription(sender.localDescription);
    await receiver.setLocalDescription(await receiver.createAnswer()); await gathered(receiver);
    await sender.setRemoteDescription(receiver.localDescription);
  }
  a.levels(.2, 0); b.levels(0, 0); activity("alice");
  await negotiate();
  for (let i = 0; i < 80 && (tracks.length !== 2 || receiver.connectionState !== "connected"); i++) await sleep(100);
  if (tracks.length !== 2 || receiver.connectionState !== "connected") throw Error("Synthetic WebRTC negotiation failed");
  tracks.sort((left, right) => left.transceiver.mid.localeCompare(right.transceiver.mid));
  // Independent measurements of the actual incoming tracks, with muted playback as on a call page.
  const observers = tracks.map(({ track, transceiver }) => {
    const stream = new MediaStream([track]), audio = new Audio(), analyser = source.createAnalyser();
    audio.muted = true; audio.srcObject = stream; void audio.play();
    source.createMediaStreamSource(stream).connect(analyser);
    const samples = new Float32Array(analyser.fftSize);
    return { track, transceiver, audio, level: () => { analyser.getFloatTimeDomainData(samples); return Math.sqrt(samples.reduce((s, v) => s + v*v, 0) / samples.length); } };
  });
  await sleep(800);
  const session = trace.find(x => x.event?.type === "session_start")?.event.session;
  if (!session) throw Error("Telemost adapter did not start");
  const failures = [];
  if (contexts.length !== 1 || trace.some(x => x.type === "chunk" || x.event?.type === "stream_added")) failures.push("early capture");
  const command = (cmd, extra = {}) => window.postMessage({ __ct: "pleed/1", from: "relay", cmd, session, ...extra }, "*");
  command("allow", { allow: true });
  const phases = [];
  // `settle`: how long the change may take. A move to the extra receiver waits out the VAD hangover (2 s).
  const TO_EXTRA = 3400;
  async function phase(name, configure, expected, direct, settle = 1400) {
    const start = Date.now(); await configure(); await sleep(settle + 1500);
    phases.push({ name, start, settle, end: Date.now() + 300, expected, direct, levels: observers.map(o => o.level()) });
    await sleep(300);
  }
  await phase("primary", () => {}, [1, 0], [1, 0]);
  await phase("overlap", () => { a.levels(.13, .13); activity("alice", "bob"); }, [1, 1], [1, 0]);
  await phase("handover", () => { a.levels(0, 0); b.levels(0, .2); activity("bob"); }, [0, 1], [0, 1], TO_EXTRA);
  await phase("pause", () => { b.levels(0, 0); activity(); }, [0, 0], [0, 0]);
  await phase("return", () => { a.levels(.2, 0); activity("alice"); }, [1, 0], [1, 0]);
  await phase("duplicate", () => { b.levels(.2, 0); }, [1, 0], [1, 1]);
  await phase("independent", () => { b.levels(0, .2); activity("alice", "bob"); }, [1, 0], [1, 1]);
  await phase("direction-off", async () => { a.levels(0, 0); activity("bob"); primary.direction = "inactive"; await negotiate(); }, [0, 1], [0, 1], TO_EXTRA);
  await phase("direction-return", async () => { primary.direction = "sendonly"; await negotiate(); a.levels(.2, 0); b.levels(0, 0); activity("alice"); }, [1, 0], [1, 0]);
  await phase("disabled", () => { observers[0].track.enabled = false; a.levels(0, 0); b.levels(0, .2); activity("bob"); }, [0, 1], [0, 1], TO_EXTRA);
  await phase("enabled-over-extra", () => { observers[0].track.enabled = true; a.levels(.2, 0); activity("alice"); }, [1, 0], [1, 1]);
  await phase("enabled", () => { b.levels(0, 0); }, [1, 0], [1, 0]);
  // The extra receiver as shared-screen audio: it starts inside the VAD hangover of the last phrase and never replaces speech.
  await phase("share-only", () => { a.levels(0, 0); b.levels(0, .2); setTimeout(() => activity(), 1500); }, [0, 0], [0, 1]);
  await phase("speech-over-share", () => { a.levels(.2, 0); activity("alice"); }, [1, 0], [1, 1]);
  if (trace.some(x => x.event?.kind === "telemost.mix_silent")) failures.push("false silent mix event");
  await phase("silent-mix", () => { a.levels(0, 0); b.levels(0, 0); }, [0, 0], [0, 0], 2400);
  if (trace.filter(x => x.event?.kind === "telemost.mix_silent").length !== 1) failures.push("silent mix event");
  activity();
  command("stop");
  for (let i = 0; i < 30 && !trace.some(x => x.type === "stopped"); i++) await sleep(100);
  if (!trace.some(x => x.type === "stopped")) failures.push("stop acknowledgement");
  const count = trace.filter(x => x.type === "chunk").length;
  await sleep(400);
  if (contexts.filter(c => c.state !== "closed").length !== 1 || trace.filter(x => x.type === "chunk").length !== count) failures.push("probe or recorder after stop");
  sender.close(); receiver.close(); await source.close();

  const decoder = new NativeAudioContext(), recordings = [];
  const events = trace.flatMap(x => x.event ? [x.event] : []);
  const added = events.filter(e => e.type === "stream_added");
  for (const e of added) {
    const chunks = trace.filter(x => x.type === "chunk" && x.stream === e.stream);
    if (chunks.some((x, i) => x.seq !== i)) failures.push("chunk sequence");
    const parts = chunks.map(x => Uint8Array.from(atob(x.data), c => c.charCodeAt(0)));
    const bytes = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
    let offset = 0; for (const part of parts) { bytes.set(part, offset); offset += part.length; }
    const buffer = await decoder.decodeAudioData(bytes.buffer);
    recordings.push({ stream: e.stream, start: e.recorder_start, rate: buffer.sampleRate, samples: buffer.getChannelData(0) });
  }
  await decoder.close();
  for (const removed of events.filter(e => e.type === "stream_removed")) {
    if (events.some(e => e.type === "activity" && Math.abs(e.t - removed.t) <= 3 &&
      e.changes.some(c => c.stream === removed.stream && c.sources.length === 0))) failures.push("synthetic VAD-off on removal");
  }
  function amplitude(samples, rate, frequency) {
    let cos = 0, sin = 0;
    for (let i = 0; i < samples.length; i++) {
      const angle = 2 * Math.PI * frequency * i / rate;
      cos += samples[i] * Math.cos(angle); sin += samples[i] * Math.sin(angle);
    }
    return 2 * Math.hypot(cos, sin) / samples.length;
  }
  const results = phases.map(p => {
    const pieces = recordings.flatMap(r => {
      const first = Math.max(0, Math.round((p.start + p.settle - r.start) * r.rate / 1000));
      const last = Math.min(r.samples.length, Math.round((p.end - 250 - r.start) * r.rate / 1000));
      if (last - first < r.rate / 2) return [];
      const data = r.samples.subarray(first, last);
      return [{ stream: r.stream, tones: [443, 701].map(f => amplitude(data, r.rate, f)) }];
    });
    if (p.levels.some((v, i) => p.direct[i] ? v < .04 : v > .01)) failures.push(p.name + " receiver levels");
    if (pieces.length !== 1 || pieces[0].tones.some((v, i) => p.expected[i] ? v < .06 : v > .01)) failures.push(p.name + " recorded tones");
    // Both independent and duplicate inputs must leave the primary tone at its single-source level.
    if (["duplicate", "independent"].includes(p.name) && pieces[0]?.tones[0] > .3) failures.push(p.name + " double audio");
    if (pieces.length === 1) {
      const expectedSources = ["overlap", "independent"].includes(p.name) ? ["alice", "bob"] : p.name === "silent-mix" ? ["alice"] :
        ["alice", "bob"].filter((_, i) => p.expected[i]);
      const changes = events.filter(e => e.type === "activity" && e.t <= p.start + p.settle + 1000)
        .flatMap(e => e.changes.filter(c => c.stream === pieces[0].stream));
      if (JSON.stringify(changes.at(-1)?.sources ?? []) !== JSON.stringify(expectedSources)) failures.push(p.name + " speaking set");
    }
    return { name: p.name, receivers: p.levels, pieces };
  });
  return { failures, recordings: recordings.length, phases: results };
};
