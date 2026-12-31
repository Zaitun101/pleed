// Zoom web-client page signals, read from the DOM (read-only: nothing is mutated or injected).
// Why the DOM: it is the fallback speaker signal in WASM mode when no conference socket is visible on the main thread,
// the only mute signal there is, and the only place the host's anti-bot wall shows.
// Known limits: the active flag holds one name at a time, flips during overlap and sticks on the last speaker in silence
// (the adapter gates it by mix energy); no active tile exists during screen share.

// Seen in the live probe: speaker-bar-container__video-frame--active, .speaker-active-container__wrap.
// Gallery variant via the substring match: unverified (desk research); pin at the first live run
export const ACTIVE_SELECTORS = [".speaker-active-container__wrap", '[class*="video-frame--active"]'];
// footer: Vexa; the rest unverified (desk research); pin at the first live run
export const NAME_SELECTORS = [".video-avatar__avatar-footer", '[class*="avatar-name"]', '[class*="display-name"]'];
// Vexa; unverified for real users (desk research); pin at the first live run
export const BOT_WALL_TEXTS = [/automated bots aren.t allowed/i, /detected you may be a bot/i, /must use zoom rtms/i];
// The meeting footer toolbar that holds the audio button. unverified (desk research); pin at the first live run
export const FOOTER_SELECTOR = '[class*="footer"]';

// The footer's own audio button. unverified (desk research); pin at the first live run
export const AUDIO_BUTTON_SELECTORS = ["button.join-audio-container__btn", '[class*="join-audio-container"] button[aria-label]'];
// The audio button offers the opposite action: "Unmute" = muted now, "Mute" = mic on.
// English seen in Vexa; the Russian wording (Включить/Выключить/Отключить, short forms) is guessed:
// unverified (desk research, Zoom RU wording guessed); pin at the first live run.
// Anchored at the start, so Join Audio («Подключить звук») and state words ("Muted") match neither.
export const MUTED_LABEL = /^(?:unmute(?!d)|включить\s+(?:звук|микрофон)|вкл\.?\s*(?:звук|микрофон))/i;
export const UNMUTED_LABEL = /^(?:mute(?!d)|(?:выключить|отключить)\s+(?:звук|микрофон)|(?:выкл|откл)\.?\s*(?:звук|микрофон))/i;
// A button that acts on other people (host's "Mute All", «Отключить звук всем»): never our own state.
// No \b around Cyrillic words: JS \b is ASCII-only. unverified (desk research); pin at the first live run
export const OTHERS_LABEL = /\b(?:all|everyone)\b|всем|всех|участник/i;
// Seen live (Zoom web 7.3.0)
export const PARTICIPANTS_BUTTON_SELECTOR = '#participant button[aria-label], button[aria-label*="participants list" i]';
// While somebody connects their audio, Zoom writes that in place of their name («Test has connected audio»):
// `<span role="alert">` where the name is `<span role="none">`. Seen live (Zoom web 7.3.0)
const NOT_A_NAME = '[role="alert"]';
// Footer-like containers that are not the meeting toolbar (participants panel, tile name footers).
const NOT_TOOLBAR = '[class*="participants"], [class*="avatar"]';
const SELF_SUFFIX = /\s*\((?:you|me|я)\)\s*$/i;
const MEETING_PATH = /^\/wc\/(?:(\d+)\/(?:join|start)|join\/(\d+))\/?$/;
const MAX_TEXT = 100;

const squash = (text: string | null): string => (text ?? "").replace(/\s+/g, " ").trim();
const cap = (text: string): string => text.slice(0, MAX_TEXT).trim();
const hasSelfSuffix = (text: string): boolean => SELF_SUFFIX.test(text);
const withoutSelfSuffix = (text: string): string => text.replace(SELF_SUFFIX, "");

/** The displayed name inside `scope`: the first non-empty label of NAME_SELECTORS, whitespace collapsed (not yet capped). */
function labelIn(scope: ParentNode): string {
  for (const selector of NAME_SELECTORS) {
    for (const label of scope.querySelectorAll(selector)) {
      if (label.querySelector(NOT_A_NAME) !== null) continue;
      const text = squash(label.textContent);
      if (text !== "") return text;
    }
  }
  return "";
}

/** Name of the active speaker, else null (no active tile, e.g. during screen share, or no readable name). */
export function activeSpeakerName(root: ParentNode): string | null {
  for (const selector of ACTIVE_SELECTORS) {
    for (const tile of root.querySelectorAll(selector)) {
      const name = cap(withoutSelfSuffix(labelIn(tile) || squash(tile.getAttribute("aria-label"))));
      if (name !== "") return name;
    }
  }
  return null;
}

/** Own name: the label that ends in a "(You)", "(Me)" or "(Я)" marker, marker removed. unverified; pin at the first live run */
export function selfName(root: ParentNode): string | null {
  for (const selector of NAME_SELECTORS) {
    for (const label of root.querySelectorAll(selector)) {
      const text = squash(label.textContent);
      if (!hasSelfSuffix(text)) continue;
      const name = cap(withoutSelfSuffix(text));
      if (name !== "") return name;
    }
  }
  return null;
}

/** Our own mic state from one button's label: true = muted, false = on, null = not an own-audio label. */
function labelState(label: string): boolean | null {
  if (OTHERS_LABEL.test(label)) return null;
  if (MUTED_LABEL.test(label)) return true;
  if (UNMUTED_LABEL.test(label)) return false;
  return null;
}

/**
 * Own microphone state from the footer audio button's label (the button offers the opposite action): null when unreadable.
 * The dedicated audio button is read alone when present. Otherwise every footer button is a candidate, except those in
 * the participants panel or a tile and those acting on everyone; candidates that disagree give null (unknown records nothing).
 */
export function micMuted(root: ParentNode): boolean | null {
  for (const selector of AUDIO_BUTTON_SELECTORS) {
    const button = root.querySelector(selector);
    if (button !== null) return labelState(squash(button.getAttribute("aria-label")));
  }
  let state: boolean | null = null;
  for (const button of root.querySelectorAll(`${FOOTER_SELECTOR} button[aria-label]`)) {
    if (button.closest(NOT_TOOLBAR) !== null) continue;
    const found = labelState(squash(button.getAttribute("aria-label")));
    if (found === null) continue;
    if (state !== null && state !== found) return null;
    state = found;
  }
  return state;
}

/**
 * Whether the user has joined the call's sound, from the footer audio button: true while it offers mute or unmute,
 * false while it offers something else («join audio»: seen live before the sound is joined, after «Leave computer
 * audio», and behind a «meeting is full» dialog), null when there is no such button (the join page, a waiting room,
 * after leaving). The button stays in the page while Zoom hides its toolbar (seen live).
 */
export function soundJoined(root: ParentNode): boolean | null {
  if (micMuted(root) !== null) return true;
  return AUDIO_BUTTON_SELECTORS.some((selector) => root.querySelector(selector) !== null) ? false : null;
}

/** How many people Zoom says are in the call, the user included, from the participants button («open the participants
 *  list pane, 2 participants», seen live, English in a Russian page too); null when unreadable. */
export function participantCount(root: ParentNode): number | null {
  for (const button of root.querySelectorAll(PARTICIPANTS_BUTTON_SELECTOR)) {
    const count = /(\d+)/.exec(button.getAttribute("aria-label") ?? "")?.[1];
    if (count !== undefined) return Number(count);
  }
  return null;
}

/** Meeting number from `/wc/<digits>/join`, `/wc/<digits>/start` (the host starts it) or `/wc/join/<digits>`, else "". */
export function meetingId(pathname: string): string {
  const m = MEETING_PATH.exec(pathname);
  return m?.[1] ?? m?.[2] ?? "";
}

// Text that is never shown: inline scripts or i18n blobs may contain a wall phrase.
const HIDDEN_TEXT = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE"]);
const SHOW_ELEMENT_AND_TEXT = 0x1 | 0x4; // NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT
const FILTER_ACCEPT = 1;
const FILTER_REJECT = 2;
const FILTER_SKIP = 3;

/** The page's visible-ish text under `scope`: text nodes outside script/style/noscript/template subtrees. */
function shownText(scope: Node): string {
  const doc = scope.ownerDocument ?? (scope as Document);
  const walker = doc.createTreeWalker(scope, SHOW_ELEMENT_AND_TEXT, {
    acceptNode: (node: Node) =>
      node.nodeType === 1 ? (HIDDEN_TEXT.has((node as Element).tagName) ? FILTER_REJECT : FILTER_SKIP) : FILTER_ACCEPT,
  });
  let text = "";
  for (let node = walker.nextNode(); node !== null; node = walker.nextNode()) text += node.nodeValue ?? "";
  return text;
}

/** True when the page shows the host's anti-bot wall (text match on the whole page, scripts and styles excluded). */
export function botWall(root: ParentNode): boolean {
  const scope = "body" in root ? ((root as Document).body ?? null) : (root as unknown as Node);
  const text = scope === null ? "" : shownText(scope);
  return BOT_WALL_TEXTS.some((pattern) => pattern.test(text));
}
