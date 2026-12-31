/**
 * The consent banner: «Record this call? Record / No» in the top centre of the call page, with an
 * «always record calls in <platform>» switch under it. Built to be noticed (the owner missed the
 * first, small one twice, then found the second one dated): a rounded glass island in two rows,
 * the pleed mark, an accent ring, a short slide down and a few seconds of attention pulse (none of
 * it under `prefers-reduced-motion`).
 *
 * - A closed shadow root: the page's own scripts cannot reach the buttons, so they cannot answer
 *   for the user.
 * - Top centre, never at the bottom: Meet's control bar must stay clear.
 * - No external resources and no <style> element or style attribute (the call page's CSP may
 *   forbid them): styles are set through the CSSOM, the mark is built from SVG DOM nodes and the
 *   motion is `element.animate()` and CSS transitions set from script (not CSP-bound). The CSSOM
 *   has no `:focus-visible`, so the switch's focus ring follows focus plus «last input was the
 *   keyboard».
 * - A polite dialog (not an alertdialog: nothing moves focus into it). Keyboard: real buttons and
 *   a real `<input type=checkbox role=switch>` (visually hidden, still focusable: Tab, Space,
 *   Enter on the buttons) and Escape = «No» while focus is inside. It never grabs focus by itself:
 *   a stray Enter in the call chat must not count as consent.
 * - «Always» counts only together with «Record»: «No» and Escape answer `always: false` whatever
 *   the switch says.
 * - There is no separate hint line («you can change this in the extension settings»): it is the
 *   switch's `title` and its accessible description.
 */

import { pickLang, type Lang } from "../shared/lang";

export type BannerDecision = "yes" | "no";

export interface BannerResult {
  decision: BannerDecision;
  /** The «always record» box was ticked and the answer is «yes». */
  always: boolean;
}

export interface BannerOptions {
  doc: Document;
  /** `navigator.language` of the page. */
  language: string;
  /** The session's platform id (`meet`, `zoom`...): named in the question. */
  platform: string;
  onDecision(result: BannerResult): void;
}

export interface Banner {
  host: HTMLElement;
  /** The closed shadow root, exposed to the creator only. */
  root: ShadowRoot;
  close(): void;
}

const ACCENT = "#4f46e5";
const INDIGO = "#6366f1"; // the switch's «on» and the ring: the accent's lighter sibling
const BRAND = "#a5b4fc"; // «pleed» in the subtitle and the keyboard focus ring
const SVG_NS = "http://www.w3.org/2000/svg";

/** Display names (the popup's, kept here because content scripts do not import popup code). */
const PLATFORM_NAMES: Record<Lang, Record<string, string>> = {
  en: { meet: "Google Meet", zoom: "Zoom", discord: "Discord", telemost: "Telemost" },
  ru: { meet: "Google Meet", zoom: "Zoom", discord: "Discord", telemost: "Телемост" },
};

export function bannerPlatformName(platform: string, lang: Lang): string {
  return PLATFORM_NAMES[lang][platform] ?? platform;
}

/** The name after the Russian «в» (locative): «в Телемосте». The other names do not decline. */
const RU_LOCATIVE: Record<string, string> = { telemost: "Телемосте" };

export function platformAfterPreposition(platform: string, lang: Lang): string {
  return lang === "ru" ? (RU_LOCATIVE[platform] ?? bannerPlatformName(platform, lang)) : bannerPlatformName(platform, lang);
}

const TEXT: Record<
  Lang,
  { title: string; question(platform: string): string; always(platform: string): string; hint: string; yes: string; no: string }
> = {
  en: {
    title: "Record this call?",
    question: (platform) => `Record this call in ${platform}?`,
    always: (platform) => `Always record calls in ${platform}`,
    hint: "You can change this in the extension settings",
    yes: "Record",
    no: "No",
  },
  ru: {
    title: "Записать звонок?",
    question: (platform) => `Записать звонок в ${platform}?`,
    always: (platform) => `Всегда записывать звонки в ${platform}`,
    hint: "Это можно поменять в настройках расширения",
    yes: "Записать",
    no: "Нет",
  },
};

export function styled<K extends keyof HTMLElementTagNameMap>(
  doc: Document,
  tag: K,
  css: Partial<CSSStyleDeclaration>,
): HTMLElementTagNameMap[K] {
  const element = doc.createElement(tag);
  Object.assign(element.style, css);
  return element;
}

/** The pleed mark (`web/favicon.svg`): an accent rounded square with four white bars. */
export function logoMark(doc: Document): SVGSVGElement {
  const svg = doc.createElementNS(SVG_NS, "svg");
  const set = (element: Element, attributes: Record<string, string>) => {
    for (const [name, value] of Object.entries(attributes)) element.setAttribute(name, value);
  };
  set(svg, { viewBox: "0 0 24 24", width: "40", height: "40", fill: "none", "stroke-linecap": "round", "aria-hidden": "true" });
  svg.style.flex = "none";
  const square = doc.createElementNS(SVG_NS, "rect");
  set(square, { x: "1", y: "1", width: "22", height: "22", rx: "7", fill: ACCENT });
  const bars = doc.createElementNS(SVG_NS, "g");
  set(bars, { stroke: "#ffffff", "stroke-width": "2.2" });
  for (const [x, y1, y2] of [["7", "10", "14"], ["10.33", "6.5", "17.5"], ["13.67", "8.5", "15.5"], ["17", "11", "13"]] as const) {
    const bar = doc.createElementNS(SVG_NS, "line");
    set(bar, { x1: x, y1, x2: x, y2 });
    bars.append(bar);
  }
  svg.append(square, bars);
  return svg;
}

const INDIGO_RGB = "99,102,241";
const RING = `0 0 0 3px rgba(${INDIGO_RGB},0.35)`;
const RESTING_SHADOW = `0 18px 48px rgba(0,0,0,0.5), ${RING}`;
const SLIDE_MS = 220;

function mediaMatches(doc: Document, query: string): boolean {
  try {
    return doc.defaultView?.matchMedia?.(query).matches === true;
  } catch {
    return false;
  }
}

const prefersReducedMotion = (doc: Document) => mediaMatches(doc, "(prefers-reduced-motion: reduce)");

/** A short slide down from above (`host` keeps its centring `translateX(-50%)` in every frame), then
 *  a pulse of the accent ring for about three seconds. Skipped when the user prefers reduced motion
 *  or the page has no Web Animations. */
export function animateIn(doc: Document, host: HTMLElement, box: HTMLElement, rgb = INDIGO_RGB): void {
  if (prefersReducedMotion(doc)) return;
  if (typeof host.animate !== "function") return;
  host.animate(
    [
      { opacity: 0, transform: "translateX(-50%) translateY(-12px)" },
      { opacity: 1, transform: "translateX(-50%) translateY(0)" },
    ],
    { duration: SLIDE_MS, easing: "ease-out" },
  );
  box.animate(
    [
      { boxShadow: `0 18px 48px rgba(0,0,0,0.5), 0 0 0 3px rgba(${rgb},0.75)` },
      { boxShadow: `0 18px 48px rgba(0,0,0,0.5), 0 0 0 16px rgba(${rgb},0)` },
    ],
    { duration: 1000, iterations: 3, delay: SLIDE_MS, easing: "ease-out" },
  );
}

/** The fixed, centred box every banner of ours sits in. It carries the position and the width: a fixed
 *  box at `left: 50%` would otherwise shrink to the free half of a narrow window. */
export function bannerHost(doc: Document): HTMLElement {
  return styled(doc, "div", {
    position: "fixed",
    top: "16px",
    left: "50%",
    transform: "translateX(-50%)",
    width: "470px",
    maxWidth: "calc(100vw - 32px)",
    zIndex: "2147483647",
  });
}

/** The rounded glass island inside it. */
export function islandBox(doc: Document, boxShadow: string): HTMLDivElement {
  const box = styled(doc, "div", {
    boxSizing: "border-box",
    width: "100%",
    padding: "12px 12px 12px 14px",
    background: "rgba(22,22,28,0.86)",
    color: "#ffffff",
    font: "15px/1.35 system-ui, -apple-system, sans-serif",
    border: "1px solid rgba(255,255,255,0.1)",
    borderRadius: "26px",
    boxShadow,
  });
  box.style.setProperty("backdrop-filter", "blur(18px) saturate(1.4)");
  box.style.setProperty("-webkit-backdrop-filter", "blur(18px) saturate(1.4)");
  return box;
}

export function showConsentBanner(options: BannerOptions): Banner {
  const { doc } = options;
  const lang = pickLang(options.language);
  const text = TEXT[lang];
  const platform = bannerPlatformName(options.platform, lang);
  const inPlatform = platformAfterPreposition(options.platform, lang);

  const host = bannerHost(doc);
  try {
    return build(options, host, text, platform, inPlatform);
  } catch (error) {
    host.remove(); // a banner that failed to build must not stay on the page
    throw error;
  }
}

function build(options: BannerOptions, host: HTMLElement, text: (typeof TEXT)[Lang], platform: string, inPlatform: string): Banner {
  const { doc } = options;
  const root = host.attachShadow({ mode: "closed" });
  const motion = !prefersReducedMotion(doc);
  // Forced colors (Windows high contrast) replace author backgrounds, which would make the switch's
  // on and off look the same. The CSSOM has no `@media (forced-colors)`: read it once and give the
  // track and knob system colours and a border instead. The normal look is untouched.
  const forced = mediaMatches(doc, "(forced-colors: active)");

  const box = islandBox(doc, RESTING_SHADOW);
  box.setAttribute("role", "dialog");
  box.setAttribute("aria-label", text.question(inPlatform));

  let decided = false;
  const decide = (decision: BannerDecision) => {
    if (decided) return;
    decided = true;
    const always = decision === "yes" && alwaysBox.checked;
    close();
    options.onDecision({ decision, always });
  };

  // Row 1: the mark, the question with its source, the answers.
  // In a window too narrow for the question and both answers the answers drop to a second line
  // (right aligned) instead of squeezing the question to nothing.
  const heading = styled(doc, "div", { display: "flex", flexWrap: "wrap", alignItems: "center", gap: "10px 12px" });
  const title = styled(doc, "div", { flex: "1 1 150px", minWidth: "0", display: "flex", flexDirection: "column" });
  const label = styled(doc, "span", {
    fontSize: "17px",
    fontWeight: "650",
    lineHeight: "1.2",
    whiteSpace: "nowrap",
    overflow: "hidden",
    textOverflow: "ellipsis",
  });
  label.setAttribute("aria-live", "polite");
  label.textContent = text.title;
  const source = styled(doc, "span", {
    marginTop: "2px",
    fontSize: "12.5px",
    color: "rgba(255,255,255,0.62)",
    whiteSpace: "nowrap",
    overflow: "hidden",
    textOverflow: "ellipsis",
  });
  const brand = styled(doc, "span", { color: BRAND, fontWeight: "600" });
  brand.textContent = "pleed";
  source.append(brand, doc.createTextNode(` \u00b7 ${platform}`));
  title.append(label, source);

  const button = (caption: string, decision: BannerDecision, primary: boolean) => {
    const element = styled(doc, "button", {
      flex: "none",
      marginLeft: primary ? "auto" : "",
      height: "44px",
      padding: "0 20px",
      border: "0",
      borderRadius: "999px",
      background: primary ? "linear-gradient(180deg,#6d6af8,#4f46e5)" : "rgba(255,255,255,0.12)",
      boxShadow: primary ? "0 6px 16px rgba(79,70,229,0.45)" : "",
      color: "#ffffff",
      font: "inherit",
      fontSize: "15px",
      fontWeight: "650",
      whiteSpace: "nowrap",
      cursor: "pointer",
    });
    element.type = "button";
    element.textContent = caption;
    element.addEventListener("click", () => decide(decision));
    return element;
  };
  heading.append(logoMark(doc), title, button(text.yes, "yes", true), button(text.no, "no", false));

  const separator = styled(doc, "div", { height: "1px", background: "rgba(255,255,255,0.1)", margin: "12px 2px 10px" });

  // Row 2: the «always» switch. A real checkbox (role=switch) stays in the tab order, visually
  // hidden; the track and the knob mirror its state.
  const alwaysBox = styled(doc, "input", { position: "absolute", opacity: "0", width: "1px", height: "1px", margin: "0", pointerEvents: "none" });
  alwaysBox.type = "checkbox";
  alwaysBox.checked = false;
  alwaysBox.setAttribute("role", "switch");
  alwaysBox.setAttribute("aria-describedby", "pleed-always-hint");
  const knob = styled(doc, "span", {
    position: "absolute",
    top: "3px",
    left: "3px",
    width: "16px",
    height: "16px",
    borderRadius: "50%",
    background: "#ffffff",
    boxShadow: "0 1px 2px rgba(0,0,0,0.3)",
    transform: "translateX(0px)",
    transition: motion ? "transform 0.2s" : "",
  });
  knob.dataset.knob = "";
  const track = styled(doc, "span", {
    position: "relative",
    flex: "none",
    width: "36px",
    height: "22px",
    borderRadius: "999px",
    background: "rgba(255,255,255,0.22)",
    transition: motion ? "background 0.2s" : "",
  });
  if (forced) {
    track.style.setProperty("forced-color-adjust", "none");
    knob.style.setProperty("forced-color-adjust", "none");
    track.style.border = "2px solid CanvasText";
    track.style.boxSizing = "border-box";
    knob.style.top = "1px"; // the border takes 2px of the track's 22
    knob.style.left = "1px";
    knob.style.boxShadow = "";
  }
  track.append(knob);
  const alwaysRow = styled(doc, "label", {
    position: "relative",
    display: "flex",
    alignItems: "center",
    gap: "10px",
    padding: "0 2px",
    fontSize: "13.5px",
    lineHeight: "1.3",
    color: "rgba(255,255,255,0.85)",
    cursor: "pointer",
  });
  alwaysRow.title = text.hint;
  const alwaysText = doc.createElement("span");
  alwaysText.textContent = text.always(inPlatform);
  alwaysRow.append(alwaysBox, track, alwaysText);
  const hint = doc.createElement("span");
  hint.id = "pleed-always-hint";
  hint.hidden = true; // only the accessible description; the same words are the row's tooltip
  hint.textContent = text.hint;

  let focused = false;
  let usingPointer = false;
  const paint = () => {
    const on = alwaysBox.checked;
    alwaysBox.setAttribute("aria-checked", String(on));
    const ring = focused && !usingPointer;
    if (forced) {
      track.style.background = on ? "Highlight" : "Canvas";
      knob.style.background = on ? "HighlightText" : "CanvasText";
      track.style.outline = ring ? "2px solid Highlight" : "";
      track.style.outlineOffset = "2px";
    } else {
      track.style.background = on ? INDIGO : "rgba(255,255,255,0.22)";
      track.style.boxShadow = ring ? `0 0 0 2px #16161c, 0 0 0 4px ${BRAND}` : "";
    }
    knob.style.transform = on ? "translateX(14px)" : "translateX(0px)";
  };
  alwaysBox.addEventListener("change", paint);
  alwaysBox.addEventListener("focus", () => ((focused = true), paint()));
  // A blur also forgets the mouse: a later Tab back into the banner starts from the keyboard.
  alwaysBox.addEventListener("blur", () => ((focused = false), (usingPointer = false), paint()));
  paint();

  box.append(heading, separator, alwaysRow, hint);
  root.addEventListener("pointerdown", () => ((usingPointer = true), paint()), true);
  root.addEventListener("keydown", (event) => {
    usingPointer = false;
    paint();
    if ((event as KeyboardEvent).key === "Escape") decide("no");
  });
  root.append(box);
  (doc.body ?? doc.documentElement).append(host);
  try {
    animateIn(doc, host, box);
  } catch {
    // Decorative: a browser that rejects the keyframes must not cost the user the question.
  }

  function close(): void {
    host.remove();
  }
  return { host, root, close };
}
