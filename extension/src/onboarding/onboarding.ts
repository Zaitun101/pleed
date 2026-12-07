/**
 * The page opened on install: three steps with live checks, polled every 2 s while the page is
 * visible. 1) the daemon answers (install command for this system, copy buttons), 2) this browser
 * is paired (the code field inline), 3) a test call: done when the background sees a recording.
 * The page is built once and updated in place, so a half-typed code survives the polling.
 */

import { stateFromError, stateFromHealth, type DaemonState } from "../background/api";
import { INSTALL_OSES, PAIR_COMMAND, SETUP_COMMAND, UV_URL, installCommand, installOs, type InstallOs } from "../shared/install";
import type { StatusReply } from "../shared/messages";
import { stateText } from "../popup/i18n";
import { commandLine } from "../ui/command";
import { h } from "../ui/dom";
import { daemonClient, type UiEnv } from "../ui/env";
import { icon } from "../ui/icons";
import { pairingForm } from "../ui/pairing";
import { ot, type OnboardingKey } from "./i18n";

export const POLL_MS = 2000;
export const TEST_CALL_URL = "https://meet.new";

export interface Onboarding {
  check(): Promise<void>;
  destroy(): void;
}

type StepState = "checking" | "ok" | "fail" | "current" | "locked";

interface Step {
  root: HTMLElement;
  num: HTMLElement;
  status: HTMLElement;
  content: HTMLElement;
}

export function mountOnboarding(root: HTMLElement, env: UiEnv): Onboarding {
  const { lang } = env;
  const tr = (key: OnboardingKey, params?: Record<string, string | number>) => ot(lang, key, params);

  let daemon: DaemonState | null = null; // null: not checked yet
  let paired = false;
  let testSeen = false;
  let os: InstallOs = "mac";
  let arch = "arm";
  /** This computer runs a system pleed does not support (the tabs still show the commands). */
  let unsupported = false;
  let inFlight: Promise<void> | null = null;

  // ---- static parts ------------------------------------------------------------------------

  function step(id: string, n: number, title: string, desc: string, content: HTMLElement): Step {
    const num = h("span", { class: "step-num", attrs: { "aria-hidden": "true" } });
    const status = h("span", { class: "step-status", attrs: { role: "status", "aria-live": "polite" } });
    const body = h(
      "div",
      { class: "step-body" },
      h("div", { class: "step-head" }, h("div", {}, h("div", { class: "step-kicker" }, tr("step", { n })), h("h2", {}, title)), status),
      h("p", { class: "step-desc" }, desc),
      content,
    );
    const element = h("li", { class: "step", attrs: { "data-step": id, id } }, h("div", { class: "step-rail" }, num), body);
    return { root: element, num, status, content };
  }

  const installBox = h("div", { class: "install" });
  const osPicker = h("div", { class: "segmented", attrs: { role: "radiogroup", "aria-label": tr("os_label") } });
  for (const value of INSTALL_OSES) {
    const input = h("input", { type: "radio", name: "os", value });
    input.addEventListener("change", () => {
      if (!input.checked) return;
      os = value;
      renderInstall();
    });
    osPicker.append(h("label", {}, input, h("span", {}, tr(`os_${value}` as OnboardingKey))));
  }

  function renderInstall(): void {
    for (const input of osPicker.querySelectorAll("input")) input.checked = input.value === os;
    const guide = `https://github.com/Zaitun101/pleed/blob/main/docs/install-${os === "mac" ? "macos" : "windows"}${lang === "ru" ? ".ru" : ""}.md`;
    const parts = [
      h("p", {}, tr(os === "mac" ? "install_mac" : "install_win"), " ",
        h("a", { href: "https://git-scm.com/downloads", target: "_blank", rel: "noopener noreferrer", class: "link" }, "Git"),
        ` ${tr("install_and")} `, h("a", { href: UV_URL, target: "_blank", rel: "noopener noreferrer", class: "link" }, "uv"), "."),
      commandLine(env, installCommand(os, arch)),
      h("p", {}, tr("daemon_setup")),
      commandLine(env, `${SETUP_COMMAND} --no-extension`),
      h("p", {}, tr("install_finish")),
      h("a", { href: guide, target: "_blank", rel: "noopener noreferrer", class: "link" }, tr("install_more"), icon("external")),
    ];
    installBox.replaceChildren(...parts);
  }

  const systemNote = h("p", { class: "muted small" });
  const daemonStep = step("daemon", 1, tr("daemon_title"), tr("daemon_desc"), systemNote);
  const pairStep = step(
    "pair", 2, tr("pair_title"), tr("pair_desc"),
    h("div", { class: "step-content" }, pairingForm(env, () => void check())),
  );
  const installHelp = h("details", { class: "install-help" },
    h("summary", {}, tr("install_help")),
    h("div", { class: "step-content" }, h("div", { class: "os-row" }, h("span", { class: "os-label" }, tr("os_label")), osPicker), installBox),
  );
  const pairHelp = h("div", { class: "step-content" },
    h("p", { class: "muted small" }, tr("pair_other")), commandLine(env, PAIR_COMMAND), installHelp,
  );
  pairStep.content.after(pairHelp);
  const openCall = h("button", { type: "button", class: "btn btn-primary btn-lg" }, icon("video"), tr("test_open"));
  openCall.addEventListener("click", () => env.openTab(TEST_CALL_URL));
  const testStep = step("test", 3, tr("test_title"), tr("test_desc"), h("div", { class: "step-content row-gap" }, openCall, h("span", { class: "muted small" }, tr("test_any"))));

  const reasonOf = (error: unknown) => (error instanceof Error ? error.message : String(error));
  const settingsError = h("p", { class: "field-error", hidden: true, attrs: { role: "alert" } });
  const done = h(
    "section",
    { class: "done", attrs: { role: "status" } },
    h("span", { class: "done-mark" }, icon("check")),
    h("div", { class: "done-text" }, h("h2", {}, tr("done_title")), h("p", {}, tr("done_desc")), settingsError),
    h("button", { type: "button", class: "btn btn-primary", onclick: () => void openSettings() }, icon("external"), tr("done_settings")),
  );

  async function openSettings(): Promise<void> {
    settingsError.hidden = true;
    try {
      const { api } = await daemonClient(env);
      env.openTab(await api.settingsPageUrl());
    } catch (error) {
      settingsError.textContent = tr("settings_open_failed", { reason: reasonOf(error) });
      settingsError.hidden = false;
    }
  }

  /** A check that failed for a reason of its own (not «the daemon is down»): said, not swallowed. */
  const failure = h("div", { class: "note bad ob-error", hidden: true, attrs: { role: "alert" } });

  const main = h(
    "main",
    { class: "ob" },
    h("header", { class: "ob-hero" }, h("span", { class: "ob-mark" }, icon("logo")), h("h1", {}, tr("title")), h("p", { class: "lede" }, tr("lede"))),
    failure,
    h("ol", { class: "steps" }, daemonStep.root, pairStep.root, testStep.root),
    h("p", { class: "privacy" }, icon("lock"), tr("privacy")),
  );
  root.replaceChildren(h("div", { class: "ob-top" }, h("span", { class: "brand" }, h("span", { class: "brand-mark" }, icon("logo")), "pleed")), main);
  renderInstall();

  // ---- live state ----------------------------------------------------------------------------

  function setStep(s: Step, n: number, state: StepState, statusText: string): void {
    s.root.dataset.state = state;
    s.num.replaceChildren(state === "ok" ? icon("check") : state === "fail" ? icon("x") : String(n));
    const statusIcon = state === "ok" ? icon("check") : state === "fail" ? icon("x") : state === "locked" ? icon("lock") : icon("spinner", "spin");
    s.status.className = `step-status chip ${state === "ok" ? "good" : state === "fail" ? "bad" : state === "locked" ? "outline" : "accent"}`;
    s.status.replaceChildren(statusIcon, statusText);
    s.content.hidden = state === "ok" || state === "locked";
    if (state === "ok" || state === "locked") s.root.removeAttribute("aria-current");
    else s.root.setAttribute("aria-current", "step");
  }

  function update(): void {
    const daemonOk = daemon?.kind === "ok";
    if (daemon === null) setStep(daemonStep, 1, "checking", tr("check_checking"));
    else if (daemon.kind === "ok") setStep(daemonStep, 1, "ok", tr("check_daemon_ok", { version: daemon.version ?? "" }));
    else setStep(daemonStep, 1, "fail", daemon.kind === "unreachable" ? tr("check_daemon_fail") : stateText(daemon, lang));

    if (!daemonOk) setStep(pairStep, 2, "locked", tr("check_locked", { n: 1 }));
    else if (paired) setStep(pairStep, 2, "ok", tr("check_pair_ok"));
    else setStep(pairStep, 2, "current", tr("check_pair_wait"));

    systemNote.textContent = unsupported ? tr("daemon_note_unsupported") : tr("daemon_help_hint");
    pairHelp.hidden = daemonOk && paired;
    const pairOk = daemonOk && paired;
    if (!pairOk) setStep(testStep, 3, "locked", tr("check_locked", { n: 2 }));
    else if (testSeen) setStep(testStep, 3, "ok", tr("check_test_ok"));
    else setStep(testStep, 3, "current", tr("check_test_wait"));

    const allDone = pairOk && testSeen;
    if (allDone && !done.isConnected) main.insertBefore(done, main.querySelector(".privacy"));
    else if (!allDone && done.isConnected) done.remove();
  }

  async function probe(): Promise<void> {
    const client = await daemonClient(env);
    let state: DaemonState;
    let tokenOk = false;
    try {
      state = stateFromHealth(await client.api.health());
      if (state.kind === "ok" && client.paired) {
        try {
          await client.api.extensionConfig();
          tokenOk = true;
        } catch (error) {
          const refused = stateFromError(error);
          if (refused.kind !== "unpaired") state = refused;
        }
      }
    } catch (error) {
      state = stateFromError(error);
    }
    daemon = state;
    paired = tokenOk;
    if (paired) {
      const status = await env.send<StatusReply>({ kind: "get_status" }).catch(() => null);
      if (status?.recording) testSeen = true; // once seen, the step stays done
    }
    update();
  }

  function check(): Promise<void> {
    inFlight ??= probe()
      .then(
        () => {
          failure.hidden = true;
        },
        (error: unknown) => {
          failure.replaceChildren(icon("alert"), h("div", {}, tr("error_generic", { reason: reasonOf(error) })));
          failure.hidden = false;
        },
      )
      .finally(() => {
        inFlight = null;
      });
    return inFlight;
  }

  // ---- polling while visible -----------------------------------------------------------------

  let timer: ReturnType<typeof setInterval> | null = null;
  const stop = () => {
    if (timer !== null) clearInterval(timer);
    timer = null;
  };
  const start = () => {
    stop();
    timer = setInterval(() => void check(), POLL_MS);
  };
  const onVisibility = () => {
    if (document.visibilityState === "visible") {
      void check();
      start();
    } else {
      stop();
    }
  };
  document.addEventListener("visibilitychange", onVisibility);

  update();
  void env.platformInfo().then(
    (info) => {
      const system = installOs(info.os);
      unsupported = system === null;
      os = system ?? "mac";
      arch = info.arch;
      renderInstall();
      update();
    },
    () => undefined,
  );
  if (document.visibilityState === "visible") {
    void check();
    start();
  }

  return {
    check,
    destroy() {
      stop();
      document.removeEventListener("visibilitychange", onVisibility);
    },
  };
}
