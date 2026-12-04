/**
 * Which build of the extension this is: `<target>-<12 hex>` (`chrome-…` or `firefox-…`), a content hash
 * of the built files that `build.mjs` stamps into the scripts and writes to `BUILD` next to them. The
 * daemon's bundled copy carries the same file, so a browser that still runs an older build (the
 * extension was not reloaded after an upgrade) can be told. `dev` where the code was not built by
 * `build.mjs` (tests): never compared.
 */

declare const __PLEED_BUILD_ID__: string | undefined; // replaced by esbuild's `define`; never a runtime global

export const DEV_BUILD = "dev";
export const BUILD_ID: string = typeof __PLEED_BUILD_ID__ === "string" ? __PLEED_BUILD_ID__ : DEV_BUILD;

const BUILD_RE = /^(chrome|firefox)-[0-9a-f]{12}$/;

/** `chrome` / `firefox` of a build id, null for `dev` or anything else. */
export function buildTarget(build: string): string | null {
  return BUILD_RE.exec(build)?.[1] ?? null;
}

/** True when the daemon's bundled builds name a different build for this one's target (an older or newer
 *  extension than the daemon carries). Unknown on either side (dev build, older daemon) is never stale. */
export function buildStale(build: string, bundled: Readonly<Record<string, unknown>> | undefined): boolean {
  const target = buildTarget(build);
  const theirs = target === null ? undefined : bundled?.[target];
  return typeof theirs === "string" && buildTarget(theirs) === target && theirs !== build;
}

/** True when dotted version `a` is higher than `b` ("0.1.10" > "0.1.9"). Anything that is not plain
 *  dotted numbers on either side (null, "dev", a pre-release tag) is never newer. */
export function versionNewer(a: string | null | undefined, b: string | null | undefined): boolean {
  const parse = (v: string | null | undefined) => (v && /^\d+(\.\d+)*$/.test(v) ? v.split(".").map(Number) : null);
  const x = parse(a);
  const y = parse(b);
  if (!x || !y) return false;
  for (let i = 0; i < Math.max(x.length, y.length); i++) {
    const d = (x[i] ?? 0) - (y[i] ?? 0);
    if (d !== 0) return d > 0;
  }
  return false;
}
