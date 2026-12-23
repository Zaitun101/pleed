import { describe, expect, it, vi } from "vitest";
import { createMixLevels } from "../../src/page/adapters/telemost/levels";

function rig(state: AudioContextState) {
  const context = {
    state,
    resume: vi.fn(async () => undefined),
    close: vi.fn(async () => undefined),
    createMediaStreamSource: () => ({ connect: () => undefined, disconnect: () => undefined }),
    createAnalyser: () => ({ fftSize: 0, getFloatTimeDomainData: (out: Float32Array) => void out.fill(0.1) }),
  };
  const win = {
    AudioContext: function () { return context; },
    Audio: function () { return { play: async () => undefined, pause: () => undefined }; },
    MediaStream: function () { return {}; },
  };
  const levels = createMixLevels(win as unknown as Parameters<typeof createMixLevels>[0]);
  return { context, levels, track: {} as MediaStreamTrack };
}

describe("telemost mix levels", () => {
  it("asks a suspended context to resume on every sample and measures once it runs", () => {
    const { context, levels, track } = rig("suspended");
    expect(levels.sample([track]).size).toBe(0);
    expect(levels.sample([track]).size).toBe(0);
    expect(context.resume).toHaveBeenCalledTimes(3); // at creation and on both samples
    context.state = "running";
    expect(levels.sample([track]).get(track)).toBeCloseTo(0.1);
    expect(context.resume).toHaveBeenCalledTimes(3);
  });

  it("does not wake a closed context", () => {
    const { context, levels, track } = rig("closed");
    levels.sample([track]);
    expect(context.resume).not.toHaveBeenCalled();
  });
});
