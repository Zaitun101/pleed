/** Toolbar badge: what the extension is doing, in one glance. */

import type { DaemonState } from "./api";
import { stateText, t, type Lang } from "../popup/i18n";

export interface BadgeInput {
  daemon: DaemonState;
  /** Audio was refused at the outbox cap in a call that has not been delivered completely. */
  lostAudio: boolean;
  /** A call is being recorded and the daemon has audio of it. */
  recording: boolean;
  /** A recording was started, but no audio of it has reached the daemon yet. */
  starting: boolean;
  /** The user is in a call whose sound cannot be reached. */
  blocked: boolean;
  waitingConsent: boolean;
  /** The browser has not granted some of the manifest's host permissions (Firefox after an update). */
  permissionsMissing: boolean;
  /** Every platform is switched off. */
  allDisabled: boolean;
}

export interface Badge {
  text: string;
  color: string;
  title: string;
}

export const RED = "#d93025";
export const AMBER = "#f9ab00";
const BLUE = "#1a73e8";
const GREY = "#9aa0a6";

/** Trouble first (it must be seen while recording too), then REC, `…` (started, nothing stored yet), `?`, missing permissions (`!`,
 *  only while idle: it never hides a recording or a consent prompt), `—`, idle. */
export function badgeFor(input: BadgeInput, lang: Lang): Badge {
  if (input.daemon.kind !== "ok") {
    return { text: "!", color: AMBER, title: `pleed: ${stateText(input.daemon, lang)}` };
  }
  if (input.lostAudio) return { text: "!", color: AMBER, title: t(lang, "badge_lost_audio") };
  if (input.blocked) return { text: "!", color: AMBER, title: t(lang, "badge_no_sound") };
  if (input.recording) return { text: "REC", color: RED, title: t(lang, "badge_recording") };
  if (input.starting) return { text: "…", color: GREY, title: t(lang, "badge_starting") };
  if (input.waitingConsent) return { text: "?", color: BLUE, title: t(lang, "badge_consent") };
  if (input.permissionsMissing) return { text: "!", color: AMBER, title: t(lang, "badge_permissions") };
  if (input.allDisabled) return { text: "—", color: GREY, title: t(lang, "badge_disabled") };
  return { text: "", color: GREY, title: t(lang, "badge_idle") };
}

export async function applyBadge(badge: Badge): Promise<void> {
  await Promise.all([
    chrome.action.setBadgeText({ text: badge.text }),
    chrome.action.setBadgeBackgroundColor({ color: badge.color }),
    chrome.action.setTitle({ title: badge.title }),
  ]);
}
