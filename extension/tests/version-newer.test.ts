import { describe, expect, it } from "vitest";
import { versionNewer } from "../src/shared/build";

describe("versionNewer", () => {
  it("compares dotted numbers, not strings", () => {
    expect(versionNewer("0.1.10", "0.1.9")).toBe(true);
    expect(versionNewer("0.2", "0.1.9")).toBe(true);
    expect(versionNewer("0.1.1", "0.1.1")).toBe(false);
    expect(versionNewer("0.1.0", "0.1")).toBe(false);
    expect(versionNewer("0.1.0", "0.2.0")).toBe(false);
  });

  it("anything else is never newer", () => {
    expect(versionNewer("0.2.0", null)).toBe(false);
    expect(versionNewer(undefined, "0.1.0")).toBe(false);
    expect(versionNewer("dev", "0.1.0")).toBe(false);
    expect(versionNewer("0.2.0-beta", "0.1.0")).toBe(false);
  });
});
