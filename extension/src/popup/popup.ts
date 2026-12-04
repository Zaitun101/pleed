/**
 * The toolbar popup: a status hero (recording with a live timer, waiting for consent, ready, daemon
 * offline with the fix, pairing), the big Record/Stop for the current tab, platform toggles, the
 * last 5 calls and Settings / Help. It asks the daemon and the tab directly every 2 s while open and
 * rebuilds only when something changed, so a half-typed code survives.
 */

import { stateFromError, stateFromHealth, type DaemonClient, type DaemonState, type ExtensionConfig, type SessionSummary } from "../background/api";
import { clearToken, withPlatformEnabled } from "../background/settings";
import { ONBOARDING_PAGE } from "../background/welcome";
import { DAEMON_KIND, kindsOf, platformOfUrl } from "../shared/permissions";
import { SERVE_COMMAND, SETUP_COMMAND } from "../shared/install";
import type { PageNotice, PageStatus, StatusReply, ToPage } from "../shared/messages";
import { SUPPORTED_PLATFORMS } from "../shared/protocol";
import { BUILD_ID, buildStale, versionNewer } from "../shared/build";
import { telemostRoomUrl, type GuestStatus } from "../shared/recording-choice";
import { commandLine } from "../ui/command";
import { h, type Child } from "../ui/dom";
import { daemonClient, type UiEnv } from "../ui/env";
import { icon, type IconName } from "../ui/icons";
import { pairingForm } from "../ui/pairing";
import { platformName, recorderErrorText, sessionStateText, stateText, t, type StringKey } from "./i18n";

export const POLL_MS = 2000;
/** After Record/Stop: give the page a moment to change state, then look again. */
const AFTER_COMMAND_MS = 300;

export interface Popup {
  refresh(): Promise<void>;
  destroy(): void;
}

interface View {
  daemon: DaemonState;
  /** What `/v1/health` said (shown, labelled, where versions matter). */
  daemonVersion: string | null;
  /** The extension has a token (it may still be refused: then `daemon` is `unpaired`). */
  paired: boolean;
  page: PageStatus | null;
  lostAudio: boolean;
  /** The daemon carries a different build of this extension for this browser: it was not reloaded after an upgrade. */
  buildStale: boolean;
  /** The stale build is a newer extension than the daemon (the browser updated it from its store): the
   *  program needs the update, a reload cannot help. */
  daemonOlder: boolean;
  /** Host permissions of the manifest the browser has not granted (from the background). */
  missing: string[];
  /** Origins granted whose open call tabs still need a reload (kept by the background: the
   *  permission prompt can close this popup before the grant is known). */
  reload: string[];
  /** The platform of the active tab's URL; null: not a call site, or the browser hides the URL. */
  tabPlatform: string | null;
  /** The browser hides the active tab's URL (it has no host permission for the site). */
  tabUrlHidden: boolean;
  platforms: ExtensionConfig["platforms"] | null;
  /** Null: could not be loaded. */
  sessions: SessionSummary[] | null;
  room: string | null;
  guest: GuestStatus | null;
}

/** `12:34`, `02:05`, `1:00:05`. */
export function formatElapsed(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = String(total % 60).padStart(2, "0");
  return hours > 0 ? `${hours}:${String(minutes).padStart(2, "0")}:${seconds}` : `${String(minutes).padStart(2, "0")}:${seconds}`;
}

const STATE_KIND: Record<string, string> = { recording: "accent live", ended: "outline", queued: "outline", processing: "accent", done: "good", failed: "bad" };
const STATE_ICON: Record<string, IconName> = { recording: "dot", processing: "spinner", done: "check", failed: "x", queued: "sessions", ended: "sessions" };

function chip(label: string, kind: string, iconName?: IconName): HTMLElement {
  return h("span", { class: `chip ${kind}`.trim() }, iconName ? icon(iconName) : null, label);
}

export function mountPopup(root: HTMLElement, env: UiEnv): Popup {
  const { lang } = env;
  const tr = (key: StringKey, params?: Record<string, string | number>) => t(lang, key, params);
  let view: View | null = null;
  let shownKey = "";
  let inFlight: Promise<void> | null = null;
  let api: DaemonClient | null = null;
  let selected: "guest" | "personal" | undefined;
  let selectedRoom: string | null = null;
  /** Shown above the footer; cleared by the next successful render. */
  const footerError = h("div", { class: "footer-error", hidden: true, attrs: { role: "alert" } });
  const reasonOf = (error: unknown) => (error instanceof Error ? error.message : String(error));

  const openSettings = (section?: string) => {
    if (!api) return;
    footerError.hidden = true;
    // A 1-hour page token, minted now: the extension's own token never goes into a URL.
    void api.settingsPageUrl(section).then(
      (url) => {
        env.openTab(url);
        env.closeWindow();
      },
      (error: unknown) => {
        footerError.textContent = tr("settings_open_failed", { reason: reasonOf(error) });
        footerError.hidden = false;
      },
    );
  };
  const openGuide = (hash = "") => {
    env.openTab(env.extensionUrl(`${ONBOARDING_PAGE}${hash}`));
    env.closeWindow();
  };

  async function pageStatus(): Promise<PageStatus | null> {
    const tabId = await env.activeTabId();
    if (tabId === undefined) return null;
    return (await env.sendToTab<PageStatus>(tabId, { kind: "page_status" })) ?? null;
  }

  async function command(message: ToPage): Promise<void> {
    const tabId = await env.activeTabId();
    if (tabId !== undefined) await env.sendToTab(tabId, message);
    setTimeout(() => void refresh(), AFTER_COMMAND_MS);
  }

  async function load(): Promise<View> {
    const client = await daemonClient(env);
    api = client.api;
    let daemon: DaemonState;
    let daemonVersion: string | null = null;
    let config: ExtensionConfig | null = null;
    try {
      const health = await client.api.health();
      daemonVersion = health.version;
      daemon = stateFromHealth(health);
      if (daemon.kind === "ok") {
        if (!client.paired) daemon = { kind: "unpaired" };
        else config = await client.api.extensionConfig(); // proves the token still works
      }
    } catch (error) {
      daemon = stateFromError(error);
    }
    const ready = daemon.kind === "ok" && config !== null;
    const [page, background, sessions, tabUrl] = await Promise.all([
      // The page records whatever the daemon's state: with a token, a running call is shown (and can be
      // stopped) even offline or when the daemon has just refused the token.
      client.paired ? pageStatus() : null,
      env.send<StatusReply>({ kind: "get_status" }).catch(() => null),
      ready ? client.api.sessions(5).catch(() => null) : null,
      env.activeTabUrl().catch(() => undefined),
    ]);
    const missing = background?.missingOrigins ?? [];
    const reload = background?.reloadOrigins ?? [];
    const stale = buildStale(env.buildId ?? BUILD_ID, config?.bundled_builds);
    const room = telemostRoomUrl(tabUrl);
    const guest = ready && room
      ? await client.api.guestStatus(room).catch(() => null) : null;
    return { daemon, daemonVersion, paired: client.paired, page, lostAudio: background?.lostAudio === true, buildStale: stale, daemonOlder: stale && versionNewer(env.extensionVersion, daemonVersion), missing, reload, tabPlatform: platformOfUrl(tabUrl), tabUrlHidden: tabUrl === undefined, platforms: config?.platforms ?? null, sessions, room, guest };
  }

  async function refresh(): Promise<void> {
    if (inFlight) return inFlight;
    inFlight = (async () => {
      try {
        const next = await load();
        const key = JSON.stringify(next);
        view = next;
        if (key !== shownKey) {
          shownKey = key;
          render(next);
        }
      } catch (error) {
        showFailure(error); // never an unhandled rejection from the poll
      } finally {
        inFlight = null;
      }
    })();
    return inFlight;
  }

  // ---- parts -----------------------------------------------------------------------------

  function topBar(): HTMLElement {
    // The extension's own version: the daemon's is shown, labelled, where it matters.
    const version = h("span", { class: "version", title: tr("version_title") }, `v${env.extensionVersion}`);
    return h("header", { class: "top" }, h("span", { class: "brand" }, h("span", { class: "brand-mark" }, icon("logo")), "pleed"), version);
  }

  function versionsLine(v: View): HTMLElement {
    return h("div", { class: "versions" }, tr("versions_line", { daemon: v.daemonVersion ?? "?", extension: env.extensionVersion }));
  }

  function showFailure(error: unknown): void {
    root.querySelector(".popup-failure")?.remove();
    const note = h("div", { class: "note bad popup-failure", attrs: { role: "alert" } }, icon("alert"), h("div", {}, tr("error_generic", { reason: reasonOf(error) })));
    const top = root.querySelector(".top");
    if (top) top.after(note);
    else root.replaceChildren(topBar(), note);
    root.removeAttribute("aria-busy");
    shownKey = ""; // the next good answer renders in full
  }

  function heroShell(tone: string, mark: Child, label: Child[], sub: Child, ...rest: Child[]): HTMLElement {
    return h(
      "section",
      { class: `hero tone-${tone}`, attrs: { "aria-live": "polite" } },
      h("div", { class: "hero-head" }, h("span", { class: "hero-mark" }, mark), h("div", { class: "hero-text" }, h("div", { class: "hero-label" }, ...label), sub ? h("div", { class: "hero-sub" }, sub) : null)),
      ...rest,
    );
  }

  function bigButton(kind: "record" | "stop", disabled: boolean): HTMLButtonElement {
    const label = kind === "record" ? tr("record_button") : tr("stop_button");
    const glyph = kind === "record" ? h("span", { class: "rec-glyph", attrs: { "aria-hidden": "true" } }) : h("span", { class: "stop-glyph", attrs: { "aria-hidden": "true" } });
    const button = h("button", { type: "button", class: `btn btn-xl ${kind === "record" ? "btn-record" : "btn-stop"}`, disabled }, glyph, label);
    button.addEventListener("click", () => {
      button.disabled = true;
      void command({ kind: kind === "record" ? "record_start" : "record_stop" });
    });
    return button;
  }

  function hero(v: View): HTMLElement[] {
    const page = v.page;
    if (page?.state === "recording") {
      const timer = page.startedAt !== undefined ? h("span", { class: "timer", attrs: { role: "timer" } }, formatElapsed(Date.now() - page.startedAt)) : null;
      const title = page.title?.trim() ? page.title : tr("sub_untitled");
      const parts = [heroShell("rec", h("span", { class: "rec-dot" }), [tr("hero_recording"), timer], title, bigButton("stop", false))];
      if (v.daemon.kind === "unreachable") parts.push(offlineFix());
      else if (v.daemon.kind === "unpaired") parts.push(h("div", { class: "card pair-card" }, h("div", { class: "pair-card-text" }, tr("sub_pair_again")), pairingForm(env, () => void refresh())));
      else if (v.daemon.kind !== "ok") parts.push(h("div", { class: "note warn" }, icon("alert"), h("div", {}, stateText(v.daemon, lang))));
      return parts;
    }
    switch (v.daemon.kind) {
      case "unpaired":
        return [
          heroShell(
            "pair",
            icon("link"),
            [tr("hero_pair")],
            tr("sub_pair"),
            pairingForm(env, () => void refresh()),
            h("a", { href: "#", class: "link", onclick: (e: Event) => (e.preventDefault(), openGuide("#pair")) }, tr("pair_help")),
          ),
        ];
      case "unreachable":
        return [heroShell("off", icon("alert"), [tr("hero_offline")], tr("sub_offline")), offlineFix()];
      case "ok":
        break;
      default: {
        // The daemon needs attention, but a call on this page can still be recorded into the outbox.
        if (page && (page.state === "consent" || page.state === "idle" || page.state === "buffering")) {
          const warning = h("div", { class: "note warn" }, icon("alert"), h("div", {}, stateText(v.daemon, lang)));
          return [pageHero(page, v), warning, ...(v.daemon.kind === "protocol" ? [versionsLine(v)] : [])];
        }
        return [heroShell("warn", icon("alert"), [tr("hero_attention")], stateText(v.daemon, lang), v.daemon.kind === "protocol" ? versionsLine(v) : null)];
      }
    }
    const guestActive = v.guest && v.guest.state !== "stopped" && v.guest.state !== "failed";
    if (v.room && (guestActive || v.platforms?.telemost?.choose_recorder && v.platforms.telemost.enabled && page?.state !== "disabled" && page?.state !== "excluded")) {
      return [choiceHero(v, v.room)];
    }
    return [pageHero(page, v)];
  }

  function choiceHero(v: View, room: string): HTMLElement {
    const entry = v.platforms?.telemost;
    if (selectedRoom !== room) {
      selectedRoom = room;
      selected = undefined;
    }
    const guest = v.guest;
    const active = guest && guest.state !== "stopped" && guest.state !== "failed";
    const error = h("div", { class: "field-error", hidden: true, attrs: { role: "alert" } });
    const selector = h("select", { attrs: { "aria-label": tr("recorder_choice") } },
      h("option", { value: "guest", disabled: !entry?.guest_available }, tr("recorder_guest")),
      h("option", { value: "personal" }, tr("recorder_personal")),
    );
    selector.value = selected ?? (entry?.guest_available ? "guest" : "personal");
    const button = h("button", { type: "button", class: `btn btn-xl ${active ? "btn-stop" : "btn-record"}` });
    const hint = h("p", { class: "empty-line" });
    function update(): void {
      const personal = selector.value === "personal";
      hint.textContent = personal ? tr("recorder_notice") : entry?.guest_name ?? "";
      button.textContent = personal ? tr("recorder_confirm") : tr("recorder_invite");
      button.disabled = personal ? v.page?.state !== "choose" : !entry?.guest_available;
    }
    selector.addEventListener("change", () => {
      selected = selector.value === "guest" ? "guest" : "personal";
      error.hidden = true;
      update();
    });
    update();
    if (active) {
      button.textContent = tr("stop_button");
      button.disabled = guest.state === "saving";
    }
    button.addEventListener("click", () => {
      button.disabled = true;
      error.hidden = true;
      void (async () => {
        if (active || selector.value === "guest") {
          await api?.guestCommand(room, !active);
        } else {
          const tab = await env.activeTabId();
          const reply = tab === undefined ? undefined
            : await env.sendToTab<{ ok?: boolean; error?: string }>(tab, { kind: "record_personal" });
          if (!reply?.ok) throw new Error(reply?.error ?? "unavailable");
        }
        setTimeout(() => void refresh(), AFTER_COMMAND_MS);
      })().catch((failure: unknown) => {
        error.textContent = recorderErrorText(lang, reasonOf(failure));
        error.hidden = false;
        if (active) button.disabled = false;
        else update();
      });
    });
    const state = guest ? tr(`recorder_${guest.state}` as StringKey) : tr("recorder_choice");
    return heroShell(
      "ready", icon("check"), [state],
      active ? guest.name : guest?.error ? recorderErrorText(lang, guest.error) : null,
      active ? null : selector, active ? null : hint, button, error,
    );
  }

  /** The hero for the call page (or its absence) when nothing else takes precedence. */
  function pageHero(page: PageStatus | null | undefined, v: View): HTMLElement {
    const platform = page ? platformName(page.platform, lang) : "";
    switch (page?.state) {
      case "consent":
        return heroShell("consent", icon("about"), [tr("hero_consent")], tr("sub_consent"), bigButton("record", false));
      case "idle":
      case "buffering":
        return heroShell("ready", icon("check"), [tr("hero_ready")], tr(page.state === "idle" ? "sub_idle" : "sub_buffering"), bigButton("record", false));
      case "disabled":
        return heroShell("ready", icon("check"), [tr("hero_ready")], tr("sub_disabled", { platform }), bigButton("record", true));
      case "excluded":
        return heroShell("ready", icon("lock"), [tr("hero_ready")], tr("sub_excluded"), bigButton("record", true));
      case "choose":
        return heroShell("ready", icon("check"), [tr("recorder_choice")], tr("recorder_error_unavailable"));
      default:
        return heroShell("ready", icon("check"), [tr("hero_ready")], noAccessText(v) ?? tr("sub_no_call"), bigButton("record", true));
    }
  }

  /** Why the record button is grey on a call site pleed cannot see: the browser has not granted
   *  that site (the content script never ran). Null when permissions are not the reason. */
  function noAccessText(v: View): string | null {
    if (v.page !== null) return null;
    const kinds = kindsOf(v.missing).filter((kind) => kind !== DAEMON_KIND);
    if (kinds.length === 0) return null;
    if (v.tabPlatform !== null) return kinds.includes(v.tabPlatform) ? tr("sub_no_access", { platform: platformName(v.tabPlatform, lang) }) : null;
    // The browser hides the URL of a site it has no permission for: that is itself a hint.
    return v.tabUrlHidden ? tr("sub_no_access_unknown") : null;
  }

  /** «Reload open call tabs»: shown from the background's state, so it is there when the popup is
   *  reopened after the permission prompt; the user dismisses it (the background forgets it). */
  function reloadHint(): HTMLElement {
    const dismiss = h("button", { type: "button", class: "btn btn-ghost btn-icon perms-dismiss", attrs: { "aria-label": tr("perms_dismiss"), title: tr("perms_dismiss") } }, icon("x"));
    dismiss.addEventListener("click", () => {
      void env.send({ kind: "dismiss_reload" }).catch(() => undefined).then(() => refresh());
    });
    return h("div", { class: "note perms-granted", attrs: { role: "status" } }, icon("check"), h("div", { class: "perms-hint-text" }, tr("perms_reload")), dismiss);
  }

  /** The warning at the top while the browser has not granted some host permissions; «Allow» asks
   *  for exactly those, straight from the click (it must be a user gesture, so not via the background). */
  function permissionsCard(missing: string[]): HTMLElement {
    const list = kindsOf(missing)
      .map((kind) => (kind === DAEMON_KIND ? tr("perms_daemon") : platformName(kind, lang)))
      .join(", ");
    const error = h("div", { class: "field-error", hidden: true, attrs: { role: "alert" } });
    const button = h("button", { type: "button", class: "btn btn-primary perms-allow" }, tr("perms_allow"));
    button.addEventListener("click", () => {
      button.disabled = true;
      error.hidden = true;
      // First thing, synchronously: an `await` before it would lose the user gesture in Firefox.
      env.requestPermissions([...missing]).then(
        async (ok) => {
          button.disabled = false;
          shownKey = ""; // render the answer even if nothing else changed
          if (inFlight) await inFlight;
          await refresh();
        },
        (e: unknown) => {
          button.disabled = false;
          error.textContent = tr("perms_failed", { reason: reasonOf(e) });
          error.hidden = false;
        },
      );
    });
    return h(
      "div",
      { class: "note warn perms-card", attrs: { role: "alert" } },
      icon("alert"),
      h("div", { class: "perms-text" }, h("div", { class: "perms-title" }, tr("perms_title")), h("div", {}, tr("perms_body", { list })), button, error),
    );
  }

  /** A line under the call status about something the page reported (`PAGE_NOTICES`). */
  function noticeLine(notice: PageNotice | undefined): HTMLElement | null {
    if (!notice) return null;
    const text = notice.kind === "discord_dropped" ? tr("notice_discord_dropped", { code: notice.code ?? "?" })
      : notice.kind === "zoom_blocked" ? tr("notice_zoom_blocked") : tr("recorder_error_device_restriction");
    return h("div", { class: "note warn page-notice", attrs: { role: "status" } }, icon("alert"), h("div", {}, text));
  }

  function offlineFix(): HTMLElement {
    return h(
      "div",
      { class: "fix" },
      h("div", { class: "fix-label" }, tr("fix_start")),
      commandLine(env, SERVE_COMMAND),
      h("div", { class: "fix-label" }, tr("fix_setup")),
      commandLine(env, SETUP_COMMAND),
      h("a", { href: "#", class: "link", onclick: (e: Event) => (e.preventDefault(), openGuide()) }, tr("fix_guide"), icon("external")),
    );
  }

  function platformsCard(platforms: ExtensionConfig["platforms"]): HTMLElement {
    const error = h("div", { class: "field-error", hidden: true });
    const rows = SUPPORTED_PLATFORMS.map((name) => {
      const known = name in platforms;
      const box = h("input", { type: "checkbox", checked: platforms[name]?.enabled !== false, disabled: !known, attrs: { role: "switch" } });
      box.addEventListener("change", () => {
        void (async () => {
          error.hidden = true;
          try {
            if (!api) return;
            const fresh = await api.settings(); // edit the daemon's current settings, not our copy
            const body = withPlatformEnabled(fresh, name, box.checked);
            if (body) await api.putSettings(body);
            await refresh();
          } catch (e) {
            box.checked = !box.checked;
            error.textContent = tr("settings_failed", { reason: e instanceof Error ? e.message : String(e) });
            error.hidden = false;
          }
        })();
      });
      return h(
        "label",
        { class: "toggle-row" },
        h("span", { class: "platform-logo", attrs: { "aria-hidden": "true" } }, icon("video")),
        h("span", { class: "toggle-label" }, platformName(name, lang)),
        h("span", { class: "switch" }, box, h("span", { class: "track" })),
      );
    });
    return h("section", { class: "card platforms" }, h("h2", { class: "section-title" }, tr("platforms_title")), ...rows, error);
  }

  function when(ms: number): string {
    const date = new Date(ms);
    const today = new Date().toDateString() === date.toDateString();
    return today
      ? date.toLocaleTimeString(lang, { hour: "numeric", minute: "2-digit" })
      : date.toLocaleString(lang, { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
  }

  function sessionRow(s: SessionSummary): HTMLElement {
    const ended = typeof s.ended_at === "number" ? s.ended_at : null;
    const minutes = ended !== null ? Math.max(1, Math.round((ended - s.created_at) / 60_000)) : null;
    const meta = [when(s.created_at), minutes !== null ? tr("session_minutes", { n: minutes }) : ""].filter(Boolean).join(" · ");
    const chips = s.excluded
      ? [chip(tr("session_flag_excluded"), "outline", "lock")]
      : [
          chip(sessionStateText(s.state, lang), STATE_KIND[s.state] ?? "", STATE_ICON[s.state]),
          s.lost_audio ? chip(tr("session_flag_lost_audio"), "warn") : null,
          s.incomplete ? chip(tr("session_flag_incomplete"), "warn") : null,
        ];
    const button = h(
      "button",
      { type: "button", class: "session" },
      h("span", { class: "session-main" }, h("span", { class: "session-title" }, s.title || s.meeting_code || tr("session_untitled")), h("span", { class: "session-meta" }, meta)),
      h("span", { class: "chips" }, ...chips),
    );
    button.addEventListener("click", () => openSettings("sessions"));
    return h("li", {}, button);
  }

  function sessionsCard(sessions: SessionSummary[] | null): HTMLElement {
    const body =
      sessions === null
        ? h("p", { class: "empty-line" }, tr("sessions_failed"))
        : sessions.length === 0
          ? h("p", { class: "empty-line" }, tr("sessions_none"))
          : h("ul", {}, ...sessions.slice(0, 5).map(sessionRow));
    return h("section", { class: "card sessions" }, h("h2", { class: "section-title" }, tr("sessions_title")), body);
  }

  function footer(v: View): HTMLElement {
    const ready = v.daemon.kind === "ok" && v.platforms !== null;
    const settings = ready ? h("button", { type: "button", class: "btn btn-ghost", onclick: () => openSettings() }, icon("external"), tr("settings_button")) : null;
    const help = h("button", { type: "button", class: "btn btn-ghost", onclick: () => openGuide() }, icon("about"), tr("help_button"));
    const unpair = v.paired
      ? h(
          "button",
          {
            type: "button",
            class: "btn btn-ghost btn-quiet",
            onclick: () => {
              void (async () => {
                await clearToken(env.store);
                await env.send({ kind: "auth_changed" }).catch(() => undefined);
                await refresh();
              })();
            },
          },
          tr("unpair_button"),
        )
      : null;
    return h("footer", { class: "footer" }, settings, help, h("span", { class: "spacer" }), unpair);
  }

  /** A part of the popup and the state it shows: rebuilt only when that state changes, so focus in
   *  the other parts survives a poll. */
  interface Section {
    id: string;
    key: unknown;
    build(): (HTMLElement | null)[];
  }
  const built = new Map<string, { key: string; nodes: HTMLElement[] }>();

  function sections(v: View): Section[] {
    const ready = v.daemon.kind === "ok" && v.platforms !== null;
    return [
      { id: "top", key: env.extensionVersion, build: () => [topBar()] },
      { id: "perms", key: v.missing, build: () => [v.missing.length > 0 ? permissionsCard(v.missing) : null] },
      { id: "reload", key: v.reload, build: () => [v.reload.length > 0 ? reloadHint() : null] },
      { id: "hero", key: [v.daemon, v.daemonVersion, v.paired, v.page, v.missing, v.tabPlatform, v.tabUrlHidden, v.room, v.guest, v.platforms?.telemost], build: () => hero(v) },
      { id: "notice", key: v.page?.notice ?? null, build: () => [noticeLine(v.page?.notice)] },
      { id: "build", key: [v.buildStale, v.daemonOlder, v.daemonVersion], build: () => [v.buildStale ? h("div", { class: "note warn build-stale", attrs: { role: "status" } }, icon("alert"), h("div", {}, v.daemonOlder ? tr("note_daemon_older", { daemon: v.daemonVersion ?? "?", extension: env.extensionVersion }) : tr("note_build_stale"))) : null] },
      { id: "lost", key: v.lostAudio, build: () => [v.lostAudio ? h("div", { class: "note warn" }, icon("alert"), h("div", {}, tr("note_lost_audio"))) : null] },
      { id: "platforms", key: ready ? v.platforms : null, build: () => [ready ? platformsCard(v.platforms!) : null] },
      { id: "sessions", key: ready ? v.sessions : null, build: () => [ready ? sessionsCard(v.sessions) : null] },
      { id: "footer", key: [ready, v.paired], build: () => [footerError, footer(v)] },
    ];
  }

  function render(v: View): void {
    root.querySelector(".popup-failure")?.remove();
    footerError.hidden = true;
    const wanted: HTMLElement[] = [];
    for (const section of sections(v)) {
      const key = JSON.stringify(section.key);
      let entry = built.get(section.id);
      if (!entry || entry.key !== key) {
        entry = { key, nodes: section.build().filter((n): n is HTMLElement => n !== null) };
        built.set(section.id, entry);
      }
      wanted.push(...entry.nodes);
    }
    // Drop what is gone, then insert what is new: a node that stays is never moved, so it keeps focus.
    const keep = new Set<Element>(wanted);
    for (const child of [...root.children]) if (!keep.has(child)) child.remove();
    wanted.forEach((node, i) => {
      if (root.children[i] !== node) root.insertBefore(node, root.children[i] ?? null);
    });
    root.removeAttribute("aria-busy");
  }

  // ---- life --------------------------------------------------------------------------------

  const poll = setInterval(() => void refresh(), POLL_MS);
  const tick = setInterval(() => {
    const timer = root.querySelector(".timer");
    const startedAt = view?.page?.startedAt;
    if (timer && startedAt !== undefined) timer.textContent = formatElapsed(Date.now() - startedAt);
  }, 1000);
  void refresh();

  return {
    refresh,
    destroy() {
      clearInterval(poll);
      clearInterval(tick);
    },
  };
}
