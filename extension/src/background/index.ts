/** Background entry (Chrome service worker, Firefox event page): wires browser events to the controller. */

import { DaemonClient } from "./api";
import { applyBadge } from "./badge";
import { Controller } from "./controller";
import { Outbox } from "./outbox";
import { chromeLocalStore, chromeSessionStore } from "./settings";
import { openOnboardingOnInstall } from "./welcome";
import { missingOrigins, watchPermissions } from "../shared/permissions";
import { isAllowedSender, isToBackground, type ToPage } from "../shared/messages";
import { uiLang } from "../popup/i18n";

const ALARM = "pleed-tick";

// Listeners must be registered synchronously; everything they do waits for `ready`.
const ready: Promise<Controller> = (async () => {
  const controller = await Controller.create({
    local: chromeLocalStore(),
    session: chromeSessionStore(),
    // Any extension API call counts as activity: it keeps the worker alive through a long drain.
    outbox: await Outbox.open({ keepAlive: () => chrome.runtime.getPlatformInfo().then(() => undefined) }),
    makeClient: ({ baseUrl, token }) => new DaemonClient(baseUrl, token),
    render: applyBadge,
    missingOrigins: () => missingOrigins(chrome.permissions, chrome.runtime.getManifest() as { host_permissions?: string[] }, { ignorePorts: chrome.runtime.getURL("").startsWith("moz-extension:") }),
    lang: uiLang(),
    // The relay of the frame that owns the session answers (the top frame for Meet, an iframe for
    // Telemost and Zoom); it takes commands from the extension itself only.
    applyUpdate: () => chrome.runtime.reload(),
    askTab: (tabId, frameId) => chrome.tabs.sendMessage(tabId, { kind: "page_session" } satisfies ToPage, { frameId }),
  });
  // Creating an alarm that exists restarts its period; do it only once.
  if (!(await chrome.alarms.get(ALARM))) await chrome.alarms.create(ALARM, { periodInMinutes: 1 });
  void controller.checkDaemon().then(() => controller.kick());
  return controller;
})();

// A grant or a revoke (the popup's Allow, the browser's own permissions page) redraws the badge.
watchPermissions(chrome.permissions, () => void ready.then((controller) => controller.refreshPermissions()));

chrome.runtime.onMessage.addListener((message: unknown, sender, sendResponse) => {
  if (!isToBackground(message) || !isAllowedSender(message, sender, chrome.runtime.id, chrome.runtime.getURL(""))) return false;
  ready
    .then((controller) => controller.handle(message, sender.tab?.id, sender.frameId, sender.url))
    .then(sendResponse, (error: unknown) => sendResponse({ ok: false, error: String(error) }));
  return true; // answered asynchronously
});

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === ALARM) void ready.then((controller) => controller.tick());
});

chrome.tabs.onRemoved.addListener((tabId) => {
  void ready.then((controller) => controller.forgetTab(tabId));
});

// `loading` is also raised for same-document navigations and frame loads, so it only starts a
// check: once the tab settles, its relay says which session it still owns (`Controller.tabLoading`).
chrome.tabs.onUpdated.addListener((tabId, changeInfo) => {
  if (changeInfo.status === "loading") void ready.then((controller) => controller.tabLoading(tabId));
  else if (changeInfo.status === "complete") void ready.then((controller) => controller.tabComplete(tabId));
});

// Listening is what makes the browser wait: see `Controller.updateAvailable`.
chrome.runtime.onUpdateAvailable.addListener(() => void ready.then((controller) => controller.updateAvailable()));

chrome.runtime.onStartup.addListener(() => void ready);
// Firefox and its forks expose the same `chrome.runtime.onInstalled`.
chrome.runtime.onInstalled.addListener((details) => {
  void ready;
  openOnboardingOnInstall(details, (path) => void chrome.tabs.create({ url: chrome.runtime.getURL(path) }));
});
