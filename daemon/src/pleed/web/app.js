// pleed settings page: start-up, navigation, the save bar, the live status chip, theme and
// language. Plain ES modules, no build step, no dependencies. Panels live in forms.js, panels.js and
// glossary.js; the «What was corrected» dialog in edits.js.

import { ApiError, api, describeError, readToken } from "./api.js";
import { installEditsDialog } from "./edits.js";
import { renderHooks, renderNames, renderOutputs, renderRecording, renderTranscription, aliasProblemLines, outputProblems } from "./forms.js";
import { glossaryProblemLines, loadGlossarySuggestions, renderGlossary } from "./glossary.js";
import { LANGUAGES, pickLanguage } from "./i18n.js";
import { icon } from "./page-icons.js";
import { TOKEN_KEY, accessState, aliasRowsFrom, aliasesFromRows, groupOutputs, isDirty, keepKnownCalendars, outputsFromGroups, resolveTheme, revisionFromEtag, tokenFromFragment } from "./logic.js";
import { loadDoctor, loadRefineInfo, loadSessions, refreshSessions, renderAbout, renderCalendar, renderSessions } from "./panels.js";
import { hooks, state, t } from "./state.js";
import { command, h, note, panelHead, segmented } from "./ui.js";

const THEME_KEY = "pleed.theme";
const STATUS_EVERY_MS = 5000;
// `key`: the prefix of the section's texts (`rec.title`, `rec.sub`).
const SECTIONS = [
  { id: "recording", key: "rec", icon: "recording", render: renderRecording },
  { id: "transcription", key: "tr", icon: "transcription", render: renderTranscription },
  { id: "outputs", key: "out", icon: "outputs", render: renderOutputs },
  { id: "calendar", key: "cal", icon: "calendar", render: renderCalendar },
  { id: "names", key: "names", icon: "names", render: renderNames },
  { id: "glossary", key: "gl", icon: "glossary", render: renderGlossary },
  { id: "hooks", key: "hooks", icon: "hooks", render: renderHooks },
  { id: "sessions", key: "ses", icon: "sessions", render: renderSessions, separated: true },
  { id: "about", key: "about", icon: "about", render: renderAbout },
];
const $ = (id) => document.getElementById(id);
const isMac = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);

// ---- draft and baseline ----------------------------------------------------------------------------

// The settings as the form edits them: outputs as destinations, aliases as rows, read-only sections out.
function draftFrom(settings) {
  const editable = structuredClone(settings);
  for (const key of state.readonly) delete editable[key];
  const { outputs, aliases, ...rest } = editable;
  return { settings: rest, aliasRows: aliasRowsFrom(aliases), groups: groupOutputs(outputs) };
}

function setSettings(settings) {
  state.hooks = settings.hooks || {};
  state.draft = draftFrom(settings);
  state.baseline = structuredClone(state.draft);
  state.invalid = {};
}

function problems() {
  if (!state.draft) return [];
  const found = [...aliasProblemLines(), ...outputProblems(), ...glossaryProblemLines()];
  if (state.invalid.retention) found.push(t("rec.retention_invalid"));
  return found;
}

function dirty() {
  return Boolean(state.draft) && isDirty(state.baseline, state.draft);
}

// ---- save bar ---------------------------------------------------------------------------------------

function refreshSavebar() {
  const unsaved = dirty();
  const list = problems();
  $("savebar").hidden = !unsaved;
  $("savebar-text").textContent = t("save.unsaved");
  $("savebar-problems").textContent = list.length ? t("save.problems", { count: list.length, first: list[0] }) : "";
  $("savebar-problems").title = list.join("\n");
  $("save").disabled = list.length > 0 || state.saving;
  $("save-shortcut").textContent = isMac ? "⌘S" : "Ctrl+S";
  document.title = `${unsaved ? "• " : ""}${t("app.title")}`;
}

// `overwrite`: the user chose to replace settings that were changed elsewhere (no If-Match).
async function save(overwrite = false) {
  if (!dirty() || state.saving) return;
  const list = problems();
  if (list.length) {
    hooks.toast(t("save.blocked", { first: list[0] }), "bad");
    return;
  }
  // Removing the last destination is allowed (a webhook may be all someone wants) but never silent.
  if (!overwrite && state.draft.groups.length === 0 && state.baseline.groups.length > 0) {
    const ok = await hooks.confirm({ title: t("out.none_confirm_title"), text: t("out.none_confirm_text"), ok: t("out.none_confirm_ok"), danger: true });
    if (!ok || state.saving) return;
  }
  state.saving = true;
  refreshSavebar();
  let conflict = false;
  try {
    const saved = await putSettings(overwrite);
    setSettings(saved);
    hooks.toast(t("save.saved"), "good");
  } catch (error) {
    if (error instanceof ApiError && error.code === "settings_changed") conflict = true;
    else hooks.toast(t("save.failed", { error: describeError(error) }), "bad"); // a 401 also shows the access banner
    return;
  } finally {
    state.saving = false;
    refreshSavebar();
    if (conflict) void resolveConflict();
  }
  applyLanguage();
  render();
  loadGlossarySuggestions(); // accepted and deleted ones are gone from the daemon's list now
  if (state.draft.settings.refine.enabled) loadRefineInfo({ force: true }); // who receives the text, as saved
  try {
    state.engines = await api("/v1/engines"); // availability depends on the saved chain and options
    if (state.section === "transcription") render();
  } catch (error) {
    hooks.toast(t("msg.engines_refresh_failed", { error: describeError(error) }), "bad");
  }
}

// One PUT of the draft. A calendar removed elsewhere since the page loaded is dropped from the draft
// and the save tried once more (its edits have nowhere to go).
async function putSettings(overwrite) {
  const send = async () => {
    const body = structuredClone(state.draft.settings);
    body.outputs = outputsFromGroups(state.draft.groups);
    body.aliases = aliasesFromRows(state.draft.aliasRows);
    const meta = {};
    const headers = !overwrite && state.revision ? { "If-Match": `"${state.revision}"` } : undefined;
    const saved = await api("/v1/settings", { method: "PUT", body, headers, meta });
    state.revision = revisionFromEtag(meta.etag);
    return saved;
  };
  try {
    return await send();
  } catch (error) {
    if (!(error instanceof ApiError) || error.code !== "calendars_managed") throw error;
    state.calendars = await api("/v1/calendars");
    const known = state.calendars.map((c) => c.id);
    for (const side of [state.draft, state.baseline]) side.settings.calendars = keepKnownCalendars(side.settings.calendars, known);
    return await send();
  }
}

// The settings changed elsewhere (`pleed setup`, the CLI, another tab) since this page read them.
async function resolveConflict() {
  const ok = await hooks.confirm({ title: t("save.conflict_title"), text: t("save.conflict_text"), ok: t("save.overwrite"), danger: true });
  if (ok) await save(true);
  else hooks.toast(t("save.conflict_kept"), "");
}

async function discard() {
  const ok = await hooks.confirm({ title: t("save.discard_title"), text: t("save.discard_text"), ok: t("save.discard") });
  if (!ok) return;
  state.draft = structuredClone(state.baseline);
  state.invalid = {};
  state.refineTest = null;
  render();
  if (state.section === "transcription") loadRefineInfo(); // the server picked may be another again
  refreshSavebar();
}

// ---- navigation and rendering -----------------------------------------------------------------------

function sectionFromHash() {
  const id = location.hash.replace(/^#/, "");
  return SECTIONS.some((s) => s.id === id) ? id : state.section;
}

function renderNav() {
  const counts = state.status?.sessions || {};
  const failed = counts.failed || 0;
  const active = (counts.recording || 0) + (counts.processing || 0) + (counts.queued || 0);
  const nav = $("nav");
  nav.setAttribute("aria-label", t("app.sections"));
  nav.replaceChildren(
    ...SECTIONS.flatMap((s) => {
      const count = s.id === "sessions" ? (failed ? h("span", { class: "count bad", title: t("nav.failed", { count: failed }) }, String(failed)) : active ? h("span", { class: "count" }, String(active)) : null) : null;
      const link = h("a", { class: "nav-item", href: `#${s.id}`, "aria-current": s.id === state.section ? "page" : null }, icon(s.icon), t(`nav.${s.id}`), count);
      return s.separated ? [h("div", { class: "nav-sep", role: "presentation" }), link] : [link];
    }),
  );
}

let loading = false; // the settings are being fetched: the skeleton shows

function render() {
  renderNav();
  if (!state.draft) {
    if (!loading) renderLocked();
    return;
  }
  for (const s of SECTIONS) {
    const panel = $(`panel-${s.id}`);
    const visible = s.id === state.section;
    panel.hidden = !visible;
    if (visible) panel.replaceChildren(...[s.render()].flat(Infinity).filter(Boolean));
  }
}

// Without settings (no access yet, or the daemon did not answer) a section shows its title and why it is
// empty: the navigation keeps working in every state.
function renderLocked() {
  const access = accessState(state);
  const why = access === "no_token" || access === "expired" ? t("access.locked") : t("access.not_loaded");
  for (const s of SECTIONS) {
    const panel = $(`panel-${s.id}`);
    panel.hidden = s.id !== state.section;
    if (!panel.hidden) panel.replaceChildren(panelHead(t(`${s.key}.title`), t(`${s.key}.sub`)), note("", "lock", why));
  }
}

function go(section, { focus = false } = {}) {
  const changed = section !== state.section;
  state.section = section;
  render();
  if (!state.draft) {
    if (focus) $("main").focus({ preventScroll: true });
    if (changed) window.scrollTo({ top: 0 });
    return;
  }
  if (section === "sessions" && changed) refreshSessions();
  if (section === "about" && (!state.doctor || state.doctor.lang !== state.lang)) loadDoctor();
  // Asked for when shown, not at start-up: finding Claude Code and Codex can take seconds.
  if (section === "transcription") loadRefineInfo();
  if (section === "glossary" && !state.glossarySuggestions) loadGlossarySuggestions();
  if (focus) $("main").focus({ preventScroll: true });
  if (changed) window.scrollTo({ top: 0 });
}

// ---- header: status chip, theme, language --------------------------------------------------------------

// The chip is a live region: it is repainted only when what it says changes, so a screen reader does
// not read it again on every 5-second poll.
function paintChip(className, title, ...children) {
  const chipEl = $("status-chip");
  const key = [className, title, ...children.map((c) => (typeof c === "string" ? c : c.textContent))].join("\u0001");
  if (chipEl.dataset.key === key) return;
  chipEl.dataset.key = key;
  chipEl.className = className;
  chipEl.title = title; // the whole text, when a narrow screen cuts it
  chipEl.replaceChildren(...children);
}

function renderStatus() {
  const access = accessState(state);
  if (access !== "ok") {
    const [kind, text] = {
      no_token: ["warn", "status.no_access"],
      expired: ["warn", "status.expired"],
      down: ["down", "status.down"],
      loading: ["", "app.loading"],
    }[access];
    paintChip(`status-chip ${kind}`.trim(), t(text), h("span", { class: "pulse" }), t(text));
    return;
  }
  const s = state.status;
  const counts = s.sessions || {};
  const queue = (counts.queued || 0) + (counts.processing || 0);
  const recording = counts.recording || 0;
  paintChip(
    "status-chip ok",
    t("status.title", { version: s.version, protocol: s.protocol }),
    h("span", { class: "pulse" }),
    h("span", { class: "strong" }, recording ? t("status.recording", { count: recording }) : t("status.running")),
    h("span", { class: "sep wide" }, "·"),
    h("span", { class: "wide" }, `v${s.version}`),
    h("span", { class: "sep wide" }, "·"),
    h("span", { class: "wide" }, t("status.browsers", { count: s.paired_browsers ?? 0 })),
    h("span", { class: "sep" }, "·"),
    h("span", {}, queue ? t("status.queue", { count: queue }) : t("status.idle")),
  );
}

let statusTimer = null;
async function pollStatus() {
  clearTimeout(statusTimer);
  if (document.hidden || !state.token) return; // resumed by visibilitychange
  const before = JSON.stringify(state.status?.sessions || {});
  try {
    state.status = await api("/v1/status");
    state.statusDown = false;
  } catch (error) {
    state.statusDown = !(error instanceof ApiError); // a 401 shows the access banner (hooks.accessLost)
  }
  renderStatus();
  if (JSON.stringify(state.status?.sessions || {}) !== before) {
    renderNav();
    if (state.section === "sessions") refreshSessions();
  }
  if (state.token) statusTimer = setTimeout(pollStatus, STATUS_EVERY_MS);
}

function themePreference() {
  try {
    return localStorage.getItem(THEME_KEY) || "system";
  } catch {
    return "system";
  }
}

function applyTheme(preference) {
  const systemDark = matchMedia("(prefers-color-scheme: dark)").matches;
  if (preference === "system") document.documentElement.removeAttribute("data-theme");
  else document.documentElement.setAttribute("data-theme", resolveTheme(preference, systemDark));
  try {
    if (preference === "system") localStorage.removeItem(THEME_KEY);
    else localStorage.setItem(THEME_KEY, preference);
  } catch {
    // storage blocked: the choice lasts for this page only
  }
}

function renderHeaderControls() {
  const toggleBox = $("theme-toggle");
  const control = segmented(
    [["system", t("theme.system"), "system"], ["light", t("theme.light"), "sun"], ["dark", t("theme.dark"), "moon"]],
    themePreference(),
    (value) => applyTheme(value),
    { label: t("theme.label"), name: "theme", iconsOnly: true },
  );
  toggleBox.replaceWith(control);
  control.id = "theme-toggle";

  const setting = state.draft ? state.draft.settings.general.ui_language : state.uiLanguage;
  const picker = $("ui-language");
  picker.replaceChildren(
    ...[["auto", t("lang.auto")], ...LANGUAGES.map((l) => [l, t(`lang.${l}`)])].map(([value, label]) => h("option", { value, selected: value === setting }, label)),
  );
}

function applyLanguage() {
  const setting = state.draft ? state.draft.settings.general.ui_language : state.uiLanguage;
  state.lang = pickLanguage(setting, navigator.language);
  document.documentElement.lang = state.lang;
  for (const el of document.querySelectorAll("[data-i18n]")) el.textContent = t(el.dataset.i18n);
  for (const el of document.querySelectorAll("[data-i18n-aria-label]")) el.setAttribute("aria-label", t(el.dataset.i18nAriaLabel));
  $("brand-mark").replaceChildren(icon("logo"));
  renderHeaderControls();
  renderStatus();
  refreshSavebar();
  if (accessBanner) showAccessBanner(accessBanner);
}

let accessBanner = null; // "no_token" | "expired" while the access banner shows

function showBanner(text) {
  const box = $("banner");
  accessBanner = null;
  box.className = "banner";
  box.replaceChildren(icon("alert"), h("div", {}, text));
  box.hidden = !text;
}

// No token, or the daemon refused it: say so, and give both ways to open the page with a fresh one.
function showAccessBanner(kind) {
  const box = $("banner");
  accessBanner = kind;
  const copied = (ok) => hooks.toast(ok ? t("common.copied") : t("common.copy_failed"), ok ? "good" : "bad");
  box.className = "banner warn";
  box.replaceChildren(
    icon("lock"),
    h(
      "div",
      { class: "banner-body" },
      h("strong", {}, t(kind === "expired" ? "access.expired_title" : "access.none_title")),
      h("p", {}, t("access.why")),
      h(
        "ol",
        { class: "banner-steps" },
        h("li", {}, t("access.from_extension")),
        h("li", {}, t("access.from_terminal"), command("pleed settings", t("common.copy"), copied)),
      ),
    ),
  );
  box.hidden = false;
}

// ---- toasts and the confirm dialog ---------------------------------------------------------------------

hooks.toast = (text, kind = "") => {
  const toast = h("div", { class: `toast ${kind}`, role: kind === "bad" ? "alert" : "status" }, icon(kind === "bad" ? "alert" : kind === "good" ? "check" : "about"), h("div", {}, text));
  $("toasts").append(toast);
  setTimeout(() => {
    toast.classList.add("leaving");
    setTimeout(() => toast.remove(), 300);
  }, kind === "bad" ? 7000 : 3500);
};

hooks.confirm = ({ title, text, ok, danger = false }) =>
  new Promise((resolve) => {
    const dialog = $("confirm");
    $("confirm-title").textContent = title;
    $("confirm-text").textContent = text;
    $("confirm-ok").textContent = ok;
    $("confirm-ok").className = `btn ${danger ? "btn-danger" : "btn-primary"}`;
    $("confirm-cancel").textContent = t("common.cancel");
    dialog.returnValue = "";
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "ok"), { once: true });
    dialog.showModal();
    $("confirm-cancel").focus();
  });

hooks.changed = refreshSavebar;
// The daemon refused the token (api.js). When another tab has stored a fresh one it is used at once;
// otherwise the page says access expired, and unsaved changes stay on it until access is back.
hooks.accessLost = (fresh) => {
  if (fresh) {
    adoptToken(fresh);
    return;
  }
  clearTimeout(statusTimer);
  showAccessBanner("expired");
  renderStatus();
  if (!state.draft) render();
};
// One live region that outlives every re-render (index.html): screen readers ignore a region that is
// created together with its text. Cleared first so the same message is read again.
hooks.announce = (text) => {
  const region = $("announcer");
  region.textContent = "";
  window.setTimeout(() => { region.textContent = text; }, 50);
};
hooks.rerender = () => {
  const active = document.activeElement;
  const scroll = window.scrollY;
  render();
  window.scrollTo({ top: scroll });
  if (active && !document.contains(active)) $("main").focus({ preventScroll: true });
};

// ---- start-up ----------------------------------------------------------------------------------------

function handleLoadError(error) {
  if (error instanceof ApiError && error.status === 401) return; // hooks.accessLost showed the banner
  if (error instanceof ApiError) showBanner(t("msg.load_failed", { error: describeError(error) }));
  else {
    state.statusDown = true;
    renderStatus();
    showBanner(t("msg.unreachable", { error: describeError(error) }));
  }
}

// Every listener, before anything can return early: navigation, language, theme and the save bar work
// with or without access.
function installListeners() {
  installEditsDialog();
  window.addEventListener("hashchange", () => {
    if (tokenFromFragment(location.hash).token) location.reload(); // a fresh link pasted into this tab
    else go(sectionFromHash(), { focus: true });
  });
  $("save").addEventListener("click", save);
  $("discard").addEventListener("click", discard);
  $("ui-language").addEventListener("change", (event) => {
    if (state.draft) state.draft.settings.general.ui_language = event.target.value;
    else state.uiLanguage = event.target.value;
    applyLanguage();
    render();
    if (state.draft && state.section === "about") loadDoctor();
    if (state.draft && state.section === "transcription") loadRefineInfo(); // its reasons are worded in the page language
  });
  document.addEventListener("keydown", (event) => {
    if ((event.metaKey || event.ctrlKey) && !event.altKey && event.key.toLowerCase() === "s") {
      event.preventDefault();
      save();
    }
  });
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) pollStatus();
  });
  window.addEventListener("beforeunload", (event) => {
    if (dirty()) event.preventDefault();
  });
  // Another tab got a fresh token (the extension's Settings button, `pleed settings`): use it here
  // too. Without settings the page loads again; with them, unsaved changes stay and can be saved.
  window.addEventListener("storage", (event) => {
    if (event.key !== TOKEN_KEY || !event.newValue || event.newValue === state.token) return;
    adoptToken(event.newValue);
  });
}

// A fresh token from another tab: without settings the page loads again; with them, unsaved changes stay
// and can be saved.
function adoptToken(token) {
  if (!state.draft) {
    location.reload();
    return;
  }
  const wasLost = state.expired;
  state.token = token;
  state.expired = false;
  if (accessBanner) showBanner("");
  if (wasLost) hooks.toast(t("access.restored"), "good");
  pollStatus();
}

async function start() {
  installListeners();
  state.token = readToken();
  state.section = sectionFromHash();
  applyLanguage();
  if (!state.token) {
    $("skeleton").hidden = true;
    showAccessBanner("no_token");
    render();
    return;
  }
  loading = true;
  try {
    // Settings and status are needed to show anything; engines and calendars are not (a keychain that
    // cannot be read, say, must not keep the local-only settings from loading).
    const optional = (path, what) =>
      api(path).catch((error) => {
        if (error instanceof ApiError && error.status === 401) throw error;
        hooks.toast(t("msg.part_failed", { what: t(what), error: describeError(error) }), "bad");
        return [];
      });
    const [settings, engines, status, calendars] = await Promise.all([api("/v1/settings"), optional("/v1/engines", "nav.transcription"), api("/v1/status"), optional("/v1/calendars", "nav.calendar")]);
    state.schema = settings.schema;
    state.readonly = settings.readonly || [];
    state.configPath = settings.config_path || null;
    state.revision = settings.revision || null;
    setSettings(settings.settings);
    state.engines = engines;
    state.status = status;
    state.calendars = calendars;
  } catch (error) {
    loading = false;
    $("skeleton").hidden = true;
    handleLoadError(error);
    render();
    return;
  }
  loading = false;
  $("skeleton").hidden = true;
  applyLanguage();
  go(state.section);
  loadSessions().then(() => { renderNav(); if (state.section === "sessions") render(); }).catch(() => {});
  statusTimer = setTimeout(pollStatus, STATUS_EVERY_MS);
}

start();
