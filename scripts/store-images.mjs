// Chrome Web Store images from the real UI screenshots in docs/img (scripts/screenshots.mjs):
//   release/store/screenshot-<n>.png  1280x800
//   release/store/promo-small.png     440x280
// Each is an HTML page rendered by headless Chrome. Run from the repo root:
//   node scripts/store-images.mjs [--chrome <path to Chrome>]
import { execFileSync } from "node:child_process";
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const img = (name) => pathToFileURL(join(root, "docs", "img", name)).href;
const icon = pathToFileURL(join(root, "extension", "src", "icons", "icon-128.png")).href;

const argv = process.argv.slice(2);
const at = argv.indexOf("--chrome");
const chrome = at === -1 ? "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" : argv[at + 1];

const BASE = `
  * { box-sizing: border-box; margin: 0; }
  html, body { width: 100%; height: 100%; overflow: hidden; }
  body { font-family: -apple-system, "SF Pro Display", "Segoe UI", Inter, sans-serif; color: #fff;
         background: radial-gradient(120% 140% at 0% 0%, #5b4cf0 0%, #3a3fc4 45%, #23277a 100%); }
  .shot { border-radius: 14px; box-shadow: 0 24px 60px rgba(8, 10, 40, .45), 0 0 0 1px rgba(255,255,255,.08); display: block; }
`;

function slide(title, sub, body) {
  return `<!doctype html><html><head><meta charset="utf-8"><style>${BASE}
    .wrap { display: grid; grid-template-columns: 380px 1fr; height: 100%; align-items: center; padding: 0 0 0 64px; gap: 40px; }
    h1 { font-size: 44px; line-height: 1.08; letter-spacing: -.02em; font-weight: 700; }
    p { margin-top: 18px; font-size: 20px; line-height: 1.45; color: rgba(255,255,255,.82); }
    .brand { display: flex; align-items: center; gap: 12px; margin-bottom: 34px; font-size: 22px; font-weight: 600; }
    .brand img { width: 40px; height: 40px; border-radius: 10px; }
    .stage { position: relative; height: 100%; overflow: hidden; }
  </style></head><body><div class="wrap">
    <div><div class="brand"><img src="${icon}">pleed</div><h1>${title}</h1><p>${sub}</p></div>
    <div class="stage">${body}</div>
  </div></body></html>`;
}

const PAGES = {
  "screenshot-1": slide(
    "Every speaker on their own line",
    "Each participant of a Meet, Telemost, Discord or Zoom call is recorded separately and named by the call itself.",
    `<img class="shot" src="${img("section-sessions.png")}" style="position:absolute; left:0; top:110px; width:1180px;">
     <img class="shot" src="${img("popup-recording.png")}" style="position:absolute; left:420px; top:250px; width:300px;">`,
  ),
  "screenshot-2": slide(
    "You decide what is recorded",
    "pleed asks on every call, or records the platforms you choose. The toolbar icon shows a red REC badge while it records.",
    `<img class="shot" src="${img("popup-consent.png")}" style="position:absolute; left:60px; top:80px; width:300px;">
     <img class="shot" src="${img("popup-ready.png")}" style="position:absolute; left:400px; top:130px; width:300px;">`,
  ),
  "screenshot-3": slide(
    "Transcribed on your computer",
    "The companion program writes the transcripts with a local speech engine. Nothing leaves the machine unless you set up a cloud engine.",
    `<img class="shot" src="${img("section-outputs.png")}" style="position:absolute; left:0; top:110px; width:1180px;">`,
  ),
  "screenshot-4": slide(
    "Three steps to set up",
    "Install the companion program, pair this browser with a 6-digit code, and join a call.",
    `<img class="shot" src="${img("onboarding-light-en.png")}" style="position:absolute; left:0; top:60px; width:900px;">`,
  ),
  "promo-small": `<!doctype html><html><head><meta charset="utf-8"><style>${BASE}
    body { display: flex; flex-direction: column; justify-content: center; padding: 0 36px; }
    .row { display: flex; align-items: center; gap: 16px; }
    .row img { width: 64px; height: 64px; border-radius: 16px; box-shadow: 0 10px 30px rgba(8,10,40,.4); }
    .name { font-size: 46px; font-weight: 700; letter-spacing: -.02em; }
    p { margin-top: 16px; font-size: 17px; line-height: 1.35; color: rgba(255,255,255,.88); max-width: 368px; }
  </style></head><body><div class="row"><img src="${icon}"><div class="name">pleed</div></div>
    <p>Call transcripts where every line is under the right speaker. On your computer.</p></body></html>`,
};

const SIZES = { "promo-small": [440, 280] };

const out = join(root, "release", "store");
await mkdir(out, { recursive: true });
const work = await mkdtemp(join(tmpdir(), "pleed-store-"));
try {
  for (const [name, html] of Object.entries(PAGES)) {
    const [w, h] = SIZES[name] ?? [1280, 800];
    const page = join(work, `${name}.html`);
    await writeFile(page, html);
    execFileSync(chrome, [
      "--headless=new",
      "--disable-gpu",
      "--hide-scrollbars",
      "--allow-file-access-from-files",
      "--force-device-scale-factor=1",
      `--window-size=${w},${h}`,
      `--screenshot=${join(out, `${name}.png`)}`,
      pathToFileURL(page).href,
    ], { stdio: "ignore" });
    console.log(join(out, `${name}.png`));
  }
} finally {
  await rm(work, { recursive: true, force: true });
}
