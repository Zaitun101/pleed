// Packs the committed bundle (daemon/src/pleed/extension_dist/) into the release files:
//   release/pleed-chrome-<version>.zip   the Chrome Web Store upload (the manifest without `key`)
//   release/pleed-source-<version>.zip   the source code AMO asks for, since the build is bundled
// The Firefox build is signed from the bundle folder itself (web-ext sign), so the signed file
// carries exactly the BUILD id the daemon expects. Run from anywhere:
//   node extension/scripts/release-packages.mjs [--out <dir>]
// Needs `zip` and `git` on PATH (both are on GitHub's runners and on macOS).
import { execFileSync } from "node:child_process";
import { cp, mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { DEFAULT_OUT as BUNDLE } from "./bundle.mjs";

const extensionRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const repoRoot = resolve(extensionRoot, "..");
export const DEFAULT_RELEASE_OUT = join(repoRoot, "release");

/** The manifest the Chrome Web Store gets: the store assigns its own id and key, so `key` goes. */
export function storeManifest(manifest) {
  const { key: _key, ...rest } = manifest;
  return rest;
}

function zipFolder(folder, file) {
  // -X: no extra file attributes, -r: recursive, -q: quiet. Run inside the folder: paths are relative.
  execFileSync("zip", ["-qrX", file, "."], { cwd: folder, stdio: "inherit" });
}

/** Write the release files into `out`; returns their paths. */
export async function releasePackages(out = DEFAULT_RELEASE_OUT, bundle = BUNDLE) {
  const version = (await readFile(join(bundle, "VERSION"), "utf8")).trim();
  await mkdir(out, { recursive: true });

  const work = await mkdtemp(join(tmpdir(), "pleed-release-"));
  try {
    const chrome = join(work, "chrome");
    await cp(join(bundle, "chrome"), chrome, { recursive: true });
    const manifestPath = join(chrome, "manifest.json");
    const manifest = JSON.parse(await readFile(manifestPath, "utf8"));
    await writeFile(manifestPath, `${JSON.stringify(storeManifest(manifest), null, 2)}\n`);
    const chromeZip = join(out, `pleed-chrome-${version}.zip`);
    await rm(chromeZip, { force: true });
    zipFolder(chrome, chromeZip);

    const sourceZip = join(out, `pleed-source-${version}.zip`);
    await rm(sourceZip, { force: true });
    execFileSync("git", ["archive", "--format=zip", "--prefix=pleed/", "-o", sourceZip, "HEAD"], {
      cwd: repoRoot,
      stdio: "inherit",
    });
    return { version, chromeZip, sourceZip };
  } finally {
    await rm(work, { recursive: true, force: true });
  }
}

async function main() {
  const argv = process.argv.slice(2);
  const at = argv.indexOf("--out");
  if (at !== -1 && !argv[at + 1]) {
    console.error("usage: node extension/scripts/release-packages.mjs [--out <dir>]");
    process.exit(2);
  }
  const out = at === -1 ? DEFAULT_RELEASE_OUT : resolve(argv[at + 1]);
  const done = await releasePackages(out);
  console.log(`${done.chromeZip}\n${done.sourceZip}`);
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? "").href) await main();
