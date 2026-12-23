/** Instantaneous signal levels for choosing one of Telemost's incoming audio receivers.
 *  No audio is sent to the speakers or encoded here. The samples are only used for RMS. */
export interface MixLevels {
  sample(tracks: readonly MediaStreamTrack[]): ReadonlyMap<MediaStreamTrack, number>;
  close(): void;
}

const FFT_SIZE = 8192; // about 170 ms at 48 kHz

type LevelWindow = Pick<typeof window, "AudioContext" | "Audio" | "MediaStream">;

interface Probe {
  source: MediaStreamAudioSourceNode;
  analyser: AnalyserNode;
  sink: HTMLAudioElement | null;
}

export function createMixLevels(win: LevelWindow): MixLevels {
  const context = new win.AudioContext();
  // The browser may keep the context suspended until the user acts on the page: ask again on every sample.
  const resume = () => {
    if (context.state === "suspended") void context.resume().catch(() => undefined);
  };
  resume();
  const probes = new Map<MediaStreamTrack, Probe>();
  const unavailable = new Set<MediaStreamTrack>();
  const samples = new Float32Array(FFT_SIZE);

  const remove = (track: MediaStreamTrack, probe: Probe) => {
    probes.delete(track);
    probe.source.disconnect();
    if (probe.sink) {
      probe.sink.pause();
      probe.sink.srcObject = null;
    }
  };

  const add = (track: MediaStreamTrack): void => {
    const stream = new win.MediaStream([track]);
    const source = context.createMediaStreamSource(stream);
    let sink: HTMLAudioElement | null = null;
    try {
      const analyser = context.createAnalyser();
      analyser.fftSize = FFT_SIZE;
      source.connect(analyser);
      // As with the recorder, a muted element keeps remote WebRTC receivers decoding even if the
      // meeting page isn't playing this candidate at the moment.
      sink = win.Audio ? new win.Audio() : null;
      if (sink) {
        sink.muted = true;
        sink.srcObject = stream;
        void sink.play().catch(() => undefined);
      }
      probes.set(track, { source, analyser, sink });
    } catch (error) {
      source.disconnect();
      if (sink) {
        sink.pause();
        sink.srcObject = null;
      }
      throw error;
    }
  };

  return {
    sample(tracks) {
      resume();
      const live = new Set(tracks);
      for (const [track, probe] of probes) if (!live.has(track)) remove(track, probe);
      for (const track of unavailable) if (!live.has(track)) unavailable.delete(track);
      for (const track of live) {
        if (probes.has(track) || unavailable.has(track)) continue;
        try {
          add(track);
        } catch {
          unavailable.add(track); // one unusable receiver must not invalidate the other probes
        }
      }
      const levels = new Map<MediaStreamTrack, number>();
      if (context.state !== "running") return levels;
      try {
        for (const [track, probe] of probes) {
          probe.analyser.getFloatTimeDomainData(samples);
          let energy = 0;
          for (const sample of samples) energy += sample * sample;
          levels.set(track, Math.sqrt(energy / samples.length));
        }
      } finally {
        samples.fill(0);
      }
      return levels;
    },
    close() {
      for (const [track, probe] of probes) remove(track, probe);
      void context.close().catch(() => undefined);
    },
  };
}
