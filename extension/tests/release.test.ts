import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterAll, describe, expect, it } from "vitest";
import { releasePackages, storeManifest } from "../scripts/release-packages.mjs";

const out = mkdtempSync(join(tmpdir(), "pleed-release-test-"));
afterAll(() => rmSync(out, { recursive: true, force: true }));

function unzipText(zip: string, name: string): string {
  return execFileSync("unzip", ["-p", zip, name], { encoding: "utf8" });
}

describe("release packages", () => {
  it("the store manifest drops only the pinned key", () => {
    expect(storeManifest({ name: "pleed", key: "abc", version: "1.0.0" })).toEqual({ name: "pleed", version: "1.0.0" });
  });

  it("packs the committed Chrome build without `key`, same BUILD id, and the source", async () => {
    const done = await releasePackages(out);
    const bundle = join(__dirname, "..", "..", "daemon", "src", "pleed", "extension_dist");
    expect(done.version).toBe(readFileSync(join(bundle, "VERSION"), "utf8").trim());
    const manifest = JSON.parse(unzipText(done.chromeZip, "manifest.json"));
    expect(manifest.key).toBeUndefined();
    expect(manifest.manifest_version).toBe(3);
    expect(unzipText(done.chromeZip, "BUILD")).toBe(readFileSync(join(bundle, "chrome", "BUILD"), "utf8"));
    expect(unzipText(done.chromeZip, "recorder.html")).toContain("<!doctype html>");
    expect(unzipText(done.sourceZip, "pleed/extension/package.json")).toContain('"name"');
  }, 30_000);

  it("the addons.mozilla.org listing matches the manifest and the license", () => {
    const root = join(__dirname, "..");
    const amo = JSON.parse(readFileSync(join(root, "amo-metadata.json"), "utf8"));
    const base = JSON.parse(readFileSync(join(root, "manifest.base.json"), "utf8"));
    const pkg = JSON.parse(readFileSync(join(root, "package.json"), "utf8"));
    expect(amo.summary["en-US"]).toBe(base.description); // one summary for both stores
    expect(amo.summary["en-US"].length).toBeLessThanOrEqual(250);
    expect(amo.version.license).toBe(pkg.license);
    expect(amo.categories).toEqual(["social-communication"]);
    expect(Object.keys(amo).sort()).toEqual(["categories", "description", "homepage", "summary", "version"]);
    expect(Object.keys(amo.version).sort()).toEqual(["approval_notes", "license"]);
  });
});
