// node build.mjs --target chrome|firefox  ->  dist/<target>/ (a loadable, unpacked extension)
import { build } from "esbuild";
import { createHash } from "node:crypto";
import { copyFile, mkdir, readdir, readFile, rm, writeFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const root = dirname(fileURLToPath(import.meta.url));
const TARGETS = {
  chrome: { esbuild: "chrome116" },
  firefox: { esbuild: "firefox128" },
};
// Files shared with the daemon, copied as they are: name in dist/<target>/ -> source path. The design
// tokens are one file for the settings page, the popup and the onboarding page; the favicon is the settings page's.
export const SHARED_FILES = {
  "tokens.css": join(root, "..", "daemon", "src", "pleed", "web", "tokens.css"),
  "favicon.svg": join(root, "..", "daemon", "src", "pleed", "web", "favicon.svg"),
};
const ENTRIES = {
  background: "src/background/index.ts",
  popup: "src/popup/main.ts",
  onboarding: "src/onboarding/main.ts",
  page: "src/page/main.ts",
  relay: "src/content/relay.ts",
};
// Pages, their styles and the icons, copied as they are: name in dist/<target>/ -> source in src/.
export const STATIC_FILES = {
  "popup.html": "src/popup/popup.html",
  "recorder.html": "src/recorder.html",
  "popup.css": "src/popup/popup.css",
  "onboarding.html": "src/onboarding/onboarding.html",
  "onboarding.css": "src/onboarding/onboarding.css",
  "ui.css": "src/ui/ui.css",
  "icon-16.png": "src/icons/icon-16.png",
  "icon-32.png": "src/icons/icon-32.png",
  "icon-48.png": "src/icons/icon-48.png",
  "icon-96.png": "src/icons/icon-96.png",
  "icon-128.png": "src/icons/icon-128.png",
};

// The build id (`src/shared/build.ts`): esbuild writes this placeholder, then `stampBuildId` replaces it
// with `<target>-<12 hex>`, a sha256 over every built file (name and bytes, placeholder in place), and
// writes the id to dist/<target>/BUILD for the daemon. Deterministic: same sources, same id.
export const BUILD_ID_PLACEHOLDER = "@@PLEED_BUILD_ID@@";
export const BUILD_FILE = "BUILD";

/** Hashes the finished dist/<target>/ folder, stamps the id into its scripts and writes BUILD; returns the id. */
export async function stampBuildId(out, target) {
  const names = (await readdir(out)).filter((name) => name !== BUILD_FILE).sort();
  const hash = createHash("sha256");
  const contents = new Map();
  for (const name of names) {
    const bytes = await readFile(join(out, name));
    contents.set(name, bytes);
    hash.update(name).update("\0").update(bytes).update("\0");
  }
  const id = `${target}-${hash.digest("hex").slice(0, 12)}`;
  for (const name of names) {
    if (!name.endsWith(".js")) continue;
    const code = contents.get(name).toString("utf8");
    if (code.includes(BUILD_ID_PLACEHOLDER)) await writeFile(join(out, name), code.split(BUILD_ID_PLACEHOLDER).join(id));
  }
  await writeFile(join(out, BUILD_FILE), `${id}\n`);
  return id;
}

function parseTarget(argv) {
  const at = argv.indexOf("--target");
  const target = at === -1 ? undefined : argv[at + 1];
  if (!target || !(target in TARGETS)) {
    console.error("usage: node build.mjs --target chrome|firefox");
    process.exit(2);
  }
  return target;
}

/** The target's manifest: the shared base plus what only that browser understands. */
export function manifestFor(target, base, version, publicKey) {
  const manifest = { ...base, version };
  if (target === "chrome") {
    // The key pins the extension id, which the daemon's CORS check expects.
    manifest.key = publicKey;
    manifest.minimum_chrome_version = "116";
    manifest.background = { service_worker: "background.js" };
  } else {
    manifest.background = { scripts: ["background.js"] };
    manifest.browser_specific_settings = {
      // data_collection_permissions: AMO refuses new add-ons without it. "none": the audio goes only
      // to the daemon on this computer, nothing to the developer or any other server.
      gecko: { id: "extension@pleed", strict_min_version: "128.0", data_collection_permissions: { required: ["none"] } },
    };
  }
  return manifest;
}

async function main() {
  const target = parseTarget(process.argv.slice(2));
  const out = join(root, "dist", target);
  await rm(out, { recursive: true, force: true });
  await mkdir(out, { recursive: true });

  await build({
    entryPoints: Object.fromEntries(Object.entries(ENTRIES).map(([name, file]) => [name, join(root, file)])),
    outdir: out,
    bundle: true,
    format: "iife",
    target: TARGETS[target].esbuild,
    legalComments: "none",
    logLevel: "warning",
    define: { __PLEED_BUILD_ID__: JSON.stringify(BUILD_ID_PLACEHOLDER) },
  });
  for (const [name, source] of Object.entries(STATIC_FILES)) await copyFile(join(root, source), join(out, name));
  for (const [name, source] of Object.entries(SHARED_FILES)) await copyFile(source, join(out, name));

  const base = JSON.parse(await readFile(join(root, "manifest.base.json"), "utf8"));
  const { version } = JSON.parse(await readFile(join(root, "package.json"), "utf8"));
  const publicKey = (await readFile(join(root, "key.pub.txt"), "utf8")).trim();
  const manifest = manifestFor(target, base, version, publicKey);
  await writeFile(join(out, "manifest.json"), `${JSON.stringify(manifest, null, 2)}\n`);
  const id = await stampBuildId(out, target);
  console.log(`built dist/${target} (${id})`);
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) await main();
