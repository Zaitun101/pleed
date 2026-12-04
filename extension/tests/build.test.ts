import { execFileSync } from "node:child_process";
import { existsSync, readFileSync, statSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { beforeAll, describe, expect, it } from "vitest";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const read = (target: string, file: string) => readFileSync(join(ROOT, "dist", target, file), "utf8");
const manifest = (target: string) => JSON.parse(read(target, "manifest.json")) as Record<string, any>;

beforeAll(() => {
  for (const target of ["chrome", "firefox"]) {
    execFileSync("node", ["build.mjs", "--target", target], { cwd: ROOT, stdio: "pipe" });
  }
}, 60_000);

describe("package", () => {
  it("engines.node is what the dev dependency jsdom needs", () => {
    const pkg = JSON.parse(readFileSync(join(ROOT, "package.json"), "utf8"));
    const jsdom = JSON.parse(readFileSync(join(ROOT, "node_modules/jsdom/package.json"), "utf8"));
    expect(pkg.engines.node).toBe(jsdom.engines.node);
  });
});

describe.each(["chrome", "firefox"])("%s build", (target) => {
  it("ships every file the manifest names", () => {
    const m = manifest(target);
    const files = [
      m.action.default_popup,
      ...m.content_scripts.flatMap((c: { js: string[] }) => c.js),
      ...(m.background.scripts ?? [m.background.service_worker]),
    ];
    for (const file of files) {
      expect(existsSync(join(ROOT, "dist", target, file)), file).toBe(true);
      expect(statSync(join(ROOT, "dist", target, file)).size, file).toBeGreaterThan(0);
    }
    expect(read(target, "popup.html")).toContain('src="popup.js"');
  });

  it("ships the onboarding page and the pages' styles, without inline scripts or styles (MV3 CSP)", () => {
    for (const file of ["onboarding.html", "onboarding.js", "onboarding.css", "popup.css", "ui.css"]) {
      expect(existsSync(join(ROOT, "dist", target, file)), file).toBe(true);
    }
    for (const page of ["popup.html", "onboarding.html"]) {
      const html = read(target, page);
      expect(html, page).toMatch(/href="tokens.css"/);
      expect(html, page).not.toMatch(/<style|style=|<script>|<script(?![^>]*\ssrc=)[^>]*>|\son\w+=/i);
      expect(html, page).not.toMatch(/https?:\/\//); // nothing remote
    }
  });

  it("keeps the page script free of extension APIs and AudioWorklet (Meet's CSP, a hostile page)", () => {
    const page = read(target, "page.js");
    expect(page).not.toMatch(/chrome\.(runtime|storage|tabs)|browser\.runtime/);
    expect(page).not.toContain("audioWorklet");
    expect(read(target, "relay.js")).toContain("pleed/1");
  });

  it("has the shared parts: hosts, permissions, page.js in MAIN and relay.js isolated", () => {
    const m = manifest(target);
    expect(m.manifest_version).toBe(3);
    expect(m.permissions).toEqual(["storage", "alarms", "unlimitedStorage"]); // unlimitedStorage: a 500 MB outbox
    expect(m.host_permissions).toEqual([
      "http://127.0.0.1:47811/*",
      "https://meet.google.com/*",
      "https://telemost.yandex.ru/*",
      "https://telemost.360.yandex.ru/*",
      "https://discord.com/*",
      "https://ptb.discord.com/*",
      "https://canary.discord.com/*",
      "https://*.zoom.us/*",
    ]);
    expect(m.content_scripts).toHaveLength(8);
    const [page, relay] = m.content_scripts;
    expect(page).toMatchObject({ js: ["page.js"], world: "MAIN", run_at: "document_start", matches: ["https://meet.google.com/*"] });
    expect(relay).toMatchObject({ js: ["relay.js"], run_at: "document_start", matches: ["https://meet.google.com/*"] });
    expect(relay.world).toBeUndefined();
    expect(page.all_frames).toBeUndefined(); // Meet's call is the top frame
    expect(m.version).toBe(JSON.parse(readFileSync(join(ROOT, "package.json"), "utf8")).version);
  });

  it("runs on Telemost's call frame only, in every frame that matches (the call is an iframe, so a tab has one relay)", () => {
    const m = manifest(target);
    const telemost = ["https://telemost.yandex.ru/private-join/*", "https://telemost.360.yandex.ru/private-join/*"];
    const [, , page, relay] = m.content_scripts;
    expect(page).toMatchObject({ js: ["page.js"], world: "MAIN", run_at: "document_start", matches: telemost, all_frames: true });
    expect(relay).toMatchObject({ js: ["relay.js"], run_at: "document_start", matches: telemost, all_frames: true });
    expect(relay.world).toBeUndefined();
    // never the outer page (/j/<room>) and never the unverified .com hosts
    const everything = JSON.stringify(m);
    expect(everything).not.toContain("telemost.yandex.com");
    for (const script of m.content_scripts.slice(2, 4)) {
      for (const pattern of script.matches) expect(pattern).toContain("/private-join/");
    }
  });

  it("runs on Discord's three web hosts, in the top frame only", () => {
    const m = manifest(target);
    const discord = ["https://discord.com/*", "https://ptb.discord.com/*", "https://canary.discord.com/*"];
    const [, , , , page, relay] = m.content_scripts;
    expect(page).toMatchObject({ js: ["page.js"], world: "MAIN", run_at: "document_start", matches: discord });
    expect(relay).toMatchObject({ js: ["relay.js"], run_at: "document_start", matches: discord });
    expect(relay.world).toBeUndefined();
    expect(page.all_frames).toBeUndefined();
    expect(relay.all_frames).toBeUndefined();
  });

  it("runs on Zoom's web client call frame in every frame (the PWA puts the call in an iframe), never the PWA shell", () => {
    const m = manifest(target);
    const zoom = ["https://*.zoom.us/wc/*"];
    const shell = ["https://*.zoom.us/wc/home*"];
    const [, , , , , , page, relay] = m.content_scripts;
    expect(page).toEqual({ matches: zoom, exclude_matches: shell, js: ["page.js"], run_at: "document_start", world: "MAIN", all_frames: true });
    expect(relay).toEqual({ matches: zoom, exclude_matches: shell, js: ["relay.js"], run_at: "document_start", all_frames: true });
  });

  it("ships the design tokens of the daemon's settings page, byte for byte", () => {
    const source = readFileSync(join(ROOT, "..", "daemon", "src", "pleed", "web", "tokens.css"), "utf8");
    expect(read(target, "tokens.css")).toBe(source);
  });

  it("ships the settings page's favicon and the onboarding page links it", () => {
    const source = readFileSync(join(ROOT, "..", "daemon", "src", "pleed", "web", "favicon.svg"), "utf8");
    expect(read(target, "favicon.svg")).toBe(source);
    expect(read(target, "onboarding.html")).toMatch(/<link rel="icon" href="favicon.svg"/);
  });

  it("ships the toolbar and extension-page icons and declares them in the manifest", () => {
    const sizes = [16, 32, 48, 96, 128];
    const m = JSON.parse(read(target, "manifest.json"));
    expect(m.icons).toEqual(Object.fromEntries(sizes.map((s) => [String(s), `icon-${s}.png`])));
    expect(m.action.default_icon).toEqual({ "16": "icon-16.png", "32": "icon-32.png" });
    for (const s of sizes) {
      const png = readFileSync(join(ROOT, "dist", target, `icon-${s}.png`));
      expect(png.subarray(1, 4).toString("latin1"), `icon-${s}.png`).toBe("PNG");
      expect(png.readUInt32BE(16), `icon-${s}.png width`).toBe(s);
      expect(png.readUInt32BE(20), `icon-${s}.png height`).toBe(s);
    }
  });

  it("bundles are self-contained scripts (no module syntax)", () => {
    for (const file of ["background.js", "popup.js", "onboarding.js", "page.js", "relay.js"]) {
      expect(read(target, file), file).not.toMatch(/^\s*(import|export)\s/m);
    }
  });
});

describe("browser differences", () => {
  it("chrome: service worker and the pinned key", () => {
    const m = manifest("chrome");
    expect(m.background).toEqual({ service_worker: "background.js" });
    expect(m.key).toBe(readFileSync(join(ROOT, "key.pub.txt"), "utf8").trim());
    expect(m.browser_specific_settings).toBeUndefined();
    expect(m.minimum_chrome_version).toBe("116");
  });

  it("the description fits the Chrome Web Store's 132 characters", () => {
    const base = JSON.parse(readFileSync(join(ROOT, "manifest.base.json"), "utf8"));
    expect(base.description.length).toBeLessThanOrEqual(132);
  });

  it("firefox: background scripts and the gecko id", () => {
    const m = manifest("firefox");
    expect(m.background).toEqual({ scripts: ["background.js"] });
    expect(m.browser_specific_settings.gecko).toEqual({
      id: "extension@pleed",
      strict_min_version: "128.0",
      // AMO refuses a new add-on without it; audio goes only to the daemon on this computer.
      data_collection_permissions: { required: ["none"] },
    });
    expect(m.key).toBeUndefined();
  });
});
