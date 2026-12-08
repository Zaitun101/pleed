// The panels that work through their own API calls: Calendar, Sessions, About, and the engine test.
// Calendar labels, addresses and on/off are settings (saved with the save bar); adding, removing and
// testing a calendar happen at once through /v1/calendars.

import { ApiError, api, describeError } from "./api.js";
import { openEdits } from "./edits.js";
import { has } from "./i18n.js";
import { coverageLevel, formatDuration, refineChip, sessionTitle } from "./logic.js";
import { icon } from "./page-icons.js";
import { hooks, state, t } from "./state.js";
import { btn, card, chip, command, copyText, empty, field, h, iconBtn, note, panelHead, richText, textInput, toggle } from "./ui.js";

const DOCS = "https://github.com/Zaitun101/pleed";

function copied(ok) {
  hooks.toast(ok ? t("common.copied") : t("common.copy_failed"), ok ? "good" : "bad");
}

function errorText(error) {
  return describeError(error, t("common.error_unknown"));
}

function relative(ms) {
  if (typeof ms !== "number") return "";
  const seconds = Math.round((Date.now() - ms) / 1000);
  const rtf = new Intl.RelativeTimeFormat(state.lang, { numeric: "auto" });
  if (Math.abs(seconds) < 60) return rtf.format(-seconds, "second");
  if (Math.abs(seconds) < 3600) return rtf.format(-Math.round(seconds / 60), "minute");
  if (Math.abs(seconds) < 86400) return rtf.format(-Math.round(seconds / 3600), "hour");
  return rtf.format(-Math.round(seconds / 86400), "day");
}

function dateTime(ms) {
  if (typeof ms !== "number") return "";
  // Short form ("Dec 4, 10:16") so a sessions row keeps one line; the year only when it differs.
  const date = new Date(ms);
  const year = date.getFullYear() === new Date().getFullYear() ? undefined : "numeric";
  return date.toLocaleString(state.lang, { year, month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

// ---- engine test (Transcription panel) --------------------------------------------------------------

export async function runEngineTest(name) {
  const info = state.engines.find((e) => e.name === name);
  if (!info || state.engineTests[name]?.busy) return;
  let body;
  if (info.kind === "cloud") {
    const provider = info.provider || info.name;
    const ok = await hooks.confirm({
      title: t("tr.cloud_confirm_title", { provider }),
      text: t("tr.cloud_confirm_text", { provider }),
      ok: t("tr.cloud_confirm_ok", { provider }),
    });
    if (!ok) return;
    body = { confirm: name };
  }
  state.engineTests[name] = { busy: true };
  hooks.rerender();
  let result;
  try {
    result = await api(`/v1/engines/${encodeURIComponent(name)}/test`, { method: "POST", body });
  } catch (error) {
    const code = error instanceof ApiError && error.code === "busy" ? "busy" : "request";
    result = { ok: false, error_code: code, error: code === "busy" ? "" : errorText(error) };
  }
  state.engineTests[name] = { busy: false, result };
  hooks.toast(result.ok ? t("tr.test_done", { name }) : t("tr.test_failed", { name }), result.ok ? "good" : "bad");
  hooks.rerender();
}

// ---- AI refine (Transcription panel) -------------------------------------------------------------------

let refineRequest = 0; // the newest GET /v1/refine: an older answer arriving later is dropped

// The refine card's data: paths of Claude Code and Codex, models, presets, key presence. The daemon may
// take 10-30 s on a cold cache (Codex lists its models), so the card shows what it has meanwhile.
// `preset`: the server picked in the card but not saved yet (its models and key are asked for).
export async function loadRefineInfo({ force = false } = {}) {
  if (!state.draft) return;
  const refine = state.draft.settings.refine;
  const preset = refine.provider === "openai-compatible" && refine.preset ? refine.preset : null;
  const key = `${state.lang}|${preset || ""}`;
  const current = state.refineInfo;
  if (!force && current && current.key === key && (current.loading || current.data) && !current.error) return;
  const request = ++refineRequest;
  state.refineInfo = { key, loading: true, data: current?.data || null, error: null };
  if (state.section === "transcription") hooks.rerender();
  let data = null;
  let error = null;
  try {
    const query = new URLSearchParams({ lang: state.lang, ...(preset ? { preset } : {}) });
    data = await api(`/v1/refine?${query}`);
  } catch (failure) {
    error = errorText(failure);
  }
  if (request !== refineRequest) return;
  state.refineInfo = { key, loading: false, data: data || current?.data || null, error };
  if (data) preferFoundProvider();
  if (state.section === "transcription") hooks.rerender();
}

// Refine never set up and Claude Code not found: start from the program that is (Codex), as the daemon's
// `default_provider` says. Only the draft changes; nothing is saved without the user.
export function preferFoundProvider() {
  const refine = state.draft?.settings.refine;
  const data = state.refineInfo?.data;
  if (!refine || !data || state.baseline.settings.refine.enabled || !refine.enabled) return;
  const untouched = refine.provider === state.baseline.settings.refine.provider && refine.provider === "claude-code";
  if (untouched && !data.claude_path && data.default_provider !== refine.provider) setRefineProvider(data.default_provider);
}

// Switching the provider puts its model and reasoning level back to the provider's defaults: a model
// of another provider would fail the first call.
export function setRefineProvider(provider) {
  const refine = state.draft.settings.refine;
  if (refine.provider === provider) return;
  refine.provider = provider;
  refine.model = null;
  refine.effort = null;
  state.refineTest = null;
  hooks.changed();
}

// «Check»: the built-in sample through what the card shows (provider, server, model, reasoning level);
// the program and address come from the saved settings.
export async function runRefineTest() {
  if (state.refineTest?.busy) return;
  const refine = state.draft.settings.refine;
  state.refineTest = { busy: true };
  hooks.rerender();
  let result;
  try {
    result = await api(`/v1/refine/test?lang=${state.lang}`, {
      method: "POST",
      body: { provider: refine.provider, preset: refine.preset ?? null, model: refine.model ?? null, effort: refine.effort ?? null },
    });
  } catch (error) {
    const busy = error instanceof ApiError && error.code === "busy";
    result = { ok: false, error: busy ? t("tr.refine_test_busy") : errorText(error), fix: null };
  }
  state.refineTest = { busy: false, result };
  hooks.rerender();
}

// ---- Calendar --------------------------------------------------------------------------------------

function calendarError(sync, cal) {
  const code = sync.error_code || "unexpected";
  const what = has(state.lang, `calerr.${code}`) ? t(`calerr.${code}`) : sync.error;
  const vars = { id: cal.id, label: cal.label || cal.id };
  const fix = sync.fix_kind ? t(`cal.fix_${sync.fix_kind}`, vars) : null;
  return note("bad", "alert", h("div", {}, h("strong", {}, what)), state.lang === "en" || !sync.error ? null : h("div", { class: "mono field-hint" }, sync.error), fix ? h("div", { class: "check-fix" }, ...richText(fix)) : null);
}

function syncLine(sync) {
  if (!sync) return chip(t("cal.never"), "warn", "alert");
  if (sync.ok) return chip(t("cal.synced", { when: relative(sync.at), count: sync.event_count }), "good", "check");
  return chip(t("cal.failed", { when: relative(sync.at) }), "bad", "x");
}

function eventsList(next) {
  if (!next.length) return h("p", { class: "field-hint" }, t("cal.no_upcoming"));
  return h(
    "ul",
    { class: "events" },
    next.map((e) =>
      h("li", {}, h("time", { datetime: e.start }, new Date(e.start).toLocaleString(state.lang, { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })), e.has_call_link ? icon("video") : h("span", { class: "icon" }), h("span", {}, e.title || t("cal.no_title"))),
    ),
  );
}

async function testCalendar(id) {
  state.calendarTests[id] = { busy: true };
  hooks.rerender();
  try {
    const result = await api(`/v1/calendars/${encodeURIComponent(id)}/test`, { method: "POST" });
    state.calendarTests[id] = { busy: false, result };
    const listed = state.calendars.find((c) => c.id === id);
    if (listed) listed.last_sync = { at: result.at, ok: result.ok, error: result.error, error_code: result.error_code, fix: result.fix, fix_kind: result.fix_kind, event_count: result.event_count };
    hooks.toast(result.ok ? t("cal.test_ok", { count: result.event_count }) : t("cal.test_failed"), result.ok ? "good" : "bad");
  } catch (error) {
    state.calendarTests[id] = { busy: false };
    hooks.toast(t("cal.test_error", { error: errorText(error) }), "bad");
  }
  hooks.rerender();
}

async function removeCalendar(cal) {
  const ok = await hooks.confirm({ title: t("cal.remove_title", { label: cal.label || cal.id }), text: t("cal.remove_text"), ok: t("cal.remove_ok"), danger: true });
  if (!ok) return;
  try {
    await api(`/v1/calendars/${encodeURIComponent(cal.id)}`, { method: "DELETE" });
  } catch (error) {
    hooks.toast(t("cal.remove_failed", { error: errorText(error) }), "bad");
    return;
  }
  state.calendars = state.calendars.filter((c) => c.id !== cal.id);
  for (const side of [state.draft, state.baseline]) side.settings.calendars = side.settings.calendars.filter((c) => c.id !== cal.id);
  hooks.toast(t("cal.removed", { label: cal.label || cal.id }), "good");
  hooks.changed();
  hooks.rerender();
}

const addForm = { url: "", label: "", busy: false, error: null };

async function addCalendar() {
  if (!addForm.url.trim() || addForm.busy) return;
  addForm.busy = true;
  addForm.error = null;
  hooks.rerender();
  try {
    const added = await api("/v1/calendars", { method: "POST", body: { url: addForm.url.trim(), label: addForm.label.trim() || undefined } });
    state.calendars = [...state.calendars.filter((c) => c.id !== added.id), added];
    const entry = { id: added.id, label: added.label, self_emails: added.self_emails, enabled: added.enabled };
    for (const side of [state.draft, state.baseline]) {
      side.settings.calendars = [...side.settings.calendars.filter((c) => c.id !== added.id), structuredClone(entry)];
    }
    addForm.url = "";
    addForm.label = "";
    hooks.toast(t("cal.added", { label: added.label || added.id }), "good");
    testCalendar(added.id);
  } catch (error) {
    const code = error instanceof ApiError ? error.body?.feed_error : null;
    addForm.error = code && has(state.lang, `calerr.${code}`) ? t(`calerr.${code}`) : errorText(error);
  } finally {
    addForm.busy = false;
    hooks.changed();
    hooks.rerender();
  }
}

function calendarCard(listed) {
  const draftCal = state.draft.settings.calendars.find((c) => c.id === listed.id) || listed;
  const test = state.calendarTests[listed.id] || {};
  const sync = listed.last_sync;
  const emails = textInput((draftCal.self_emails || []).join(", "), (v) => {
    draftCal.self_emails = v.split(/[\s,;]+/).map((x) => x.trim().toLowerCase()).filter(Boolean);
    hooks.changed();
  }, { placeholder: "you@example.com", class: "mono-input" });
  const labelInput = textInput(draftCal.label, (v) => { draftCal.label = v; hooks.changed(); });
  return h(
    "div",
    { class: "cal" },
    h(
      "div",
      { class: "cal-head" },
      h("span", { class: "cal-icon" }, icon("calendar")),
      h("div", { class: "cal-title" }, h("div", { class: "cal-label" }, draftCal.label || listed.id), h("div", { class: "cal-hint" }, listed.url_hint || t("cal.no_link"))),
      h(
        "div",
        { class: "cal-actions" },
        toggle(draftCal.enabled, (v) => { draftCal.enabled = v; hooks.changed(); }, { label: t("cal.enabled_for", { label: draftCal.label || listed.id }) }),
        btn(t("cal.test"), () => testCalendar(listed.id), { iconName: "refresh", busy: test.busy, kind: "ghost" }),
        iconBtn("trash", t("cal.remove"), () => removeCalendar(listed)),
      ),
    ),
    h(
      "div",
      { class: "cal-body" },
      h("div", { class: "chips" }, syncLine(sync), draftCal.enabled ? null : chip(t("cal.paused"), "outline")),
      sync && !sync.ok ? calendarError(sync, draftCal) : null,
      test.result ? h("div", {}, h("div", { class: "field-label" }, t("cal.next")), eventsList(test.result.next || [])) : null,
      editDetails(draftCal.id, field(t("cal.label"), labelInput), field(t("cal.emails"), emails, { hint: t("cal.emails_hint") })),
    ),
  );
}

// «Name and your addresses»: stays open across re-renders (another calendar's sync finishing must
// not close it under the user's cursor).
function editDetails(id, ...fields) {
  const details = h("details", { class: "help", open: Boolean(state.calendarOpen[id]) }, h("summary", {}, t("cal.edit")), h("div", { class: "field-grid" }, fields));
  details.addEventListener("toggle", () => { state.calendarOpen[id] = details.open; });
  return details;
}

function howTo() {
  const block = (title, steps) => h("div", {}, h("h4", {}, title), h("ol", { class: "steps" }, steps.map((s) => h("li", {}, ...richText(s)))));
  return h(
    "details",
    { class: "help" },
    h("summary", {}, icon("about"), t("cal.where")),
    h(
      "div",
      { class: "help-grid" },
      block("Google", [t("cal.google_1"), t("cal.google_2"), t("cal.google_3")]),
      block("Apple iCloud", [t("cal.apple_1"), t("cal.apple_2"), t("cal.apple_3")]),
      block("Outlook", [t("cal.outlook_1"), t("cal.outlook_2"), t("cal.outlook_3")]),
    ),
  );
}

export function renderCalendar() {
  const urlInput = textInput(addForm.url, (v) => { addForm.url = v; addButton.disabled = !v.trim(); }, { type: "url", placeholder: "https://calendar.google.com/calendar/ical/…/basic.ics", class: "mono-input", inputmode: "url" });
  const labelInput = textInput(addForm.label, (v) => { addForm.label = v; }, { placeholder: t("cal.label_placeholder") });
  const addButton = btn(t("cal.add"), addCalendar, { kind: "primary", iconName: "plus", busy: addForm.busy, disabled: !addForm.url.trim(), type: "submit" });
  const urlField = field(t("cal.link"), urlInput);
  const form = h("form", { class: "add-form", onsubmit: (e) => { e.preventDefault(); addCalendar(); } }, urlField, field(t("cal.label"), labelInput), h("div", { class: "field" }, addButton));
  const list = state.calendars;
  return [
    panelHead(t("cal.title"), t("cal.sub")),
    card({
      title: t("cal.add_title"),
      description: t("cal.add_desc"),
      body: [form, addForm.error ? note("bad", "alert", addForm.error) : null, h("div", { class: "field" }), howTo(), h("p", { class: "field-hint" }, icon("lock"), " ", t("cal.secret_note"))],
    }),
    card({
      title: t("cal.list_title"),
      actions: list.length ? chip(t("cal.count", { count: list.length }), "outline") : null,
      rows: list.length ? list.map(calendarCard) : [h("div", { class: "card-body" }, empty("calendar", t("cal.none_title"), t("cal.none")))],
    }),
    note("", "names", t("cal.privacy")),
  ];
}

// ---- Sessions --------------------------------------------------------------------------------------

const STATE_KIND = { recording: "accent live", ended: "outline", queued: "outline", processing: "accent", done: "good", failed: "bad" };
const STATE_ICON = { recording: "dot", processing: "spinner", done: "check", failed: "x", queued: "sessions", ended: "sessions" };

export async function loadSessions() {
  state.sessions = await api("/v1/sessions?limit=50");
  state.sessionsLoaded = true;
}

async function retrySession(s) {
  try {
    await api(`/v1/sessions/${encodeURIComponent(s.id)}/retry`, { method: "POST" });
    hooks.toast(t("ses.retried"), "good");
  } catch (error) {
    hooks.toast(t("ses.retry_failed", { error: errorText(error) }), "bad");
  }
  await refreshSessions();
}

// «Improve», «Improve again» (mode "refine") and «Undo AI» (mode "revert"): the daemon rewrites the
// outputs and runs the hooks again.
// Whether refine is on in the saved settings (what the daemon runs with), not in the unsaved draft.
export function savedRefineOn() {
  return Boolean(state.baseline?.settings?.refine?.enabled);
}

export async function refineSession(s, mode) {
  const id = `refine:${s.id}`;
  if (state.busy.has(id)) return false;
  state.busy.add(id);
  hooks.rerender();
  let ok = false;
  try {
    await api(`/v1/sessions/${encodeURIComponent(s.id)}/refine`, { method: "POST", body: { mode } });
    hooks.toast(mode === "revert" ? t("ses.reverting") : t("ses.refining"), "good");
    ok = true;
  } catch (error) {
    const detail = error instanceof ApiError && error.code === "not_refinable" ? error.body?.detail || errorText(error) : errorText(error);
    hooks.toast(t("ses.refine_failed", { error: detail }), "bad");
  } finally {
    state.busy.delete(id);
  }
  await refreshSessions();
  return ok;
}

async function revealSession(s) {
  try {
    await api(`/v1/sessions/${encodeURIComponent(s.id)}/reveal`, { method: "POST", body: { path: s.outputs[0] } });
  } catch (error) {
    const code = error instanceof ApiError ? error.code : null;
    hooks.toast(code === "missing_file" ? t("ses.missing_file") : t("ses.reveal_failed", { error: errorText(error) }), "bad");
  }
}

export async function refreshSessions() {
  try {
    await loadSessions();
  } catch (error) {
    hooks.toast(t("ses.load_failed", { error: errorText(error) }), "bad");
  }
  if (state.section === "sessions") hooks.rerender();
}

function coverageCell(s) {
  if (typeof s.coverage !== "number") return h("span", { class: "field-hint" }, "—");
  const level = coverageLevel(s.coverage);
  const a = s.attribution || {};
  const title = t("ses.attribution", { stream: a.stream ?? 0, signal: a.signal ?? 0, mixed: a.mixed ?? 0, unresolved: a.unresolved ?? 0 });
  return h(
    "span",
    { class: "coverage", title },
    h("span", { class: `meter ${level}`, role: "img", "aria-label": title }, h("i")),
    `${Math.round(s.coverage * 100)}%`,
  );
}

function sessionRow(s) {
  // The daemon says whether «Process again» would be accepted (a done call whose audio is gone cannot).
  const retryable = s.retryable ?? (!s.excluded && (s.state === "failed" || s.state === "done"));
  const hasOutput = !s.excluded && s.outputs && s.outputs.length > 0;
  const title = s.excluded ? t("ses.excluded_call") : sessionTitle(s) || t("ses.untitled");
  const platform = has(state.lang, `platform.${s.platform}`) ? t(`platform.${s.platform}`) : s.platform;
  const duration = typeof s.ended_at === "number" ? formatDuration(s.ended_at - s.created_at) : "";
  const refine = refineChip(s, savedRefineOn());
  const running = refine?.key === "ses.refine_running";
  // A call in its refine pass shows «Improving…» instead of «Processing»: the transcript is not out yet.
  const stateChip = s.excluded
    ? chip(t("ses.excluded"), "outline", "lock")
    : running
      ? chip(t(refine.key), "accent", "spinner")
      : chip(has(state.lang, `state.${s.state}`) ? t(`state.${s.state}`) : s.state, STATE_KIND[s.state] || "", STATE_ICON[s.state]);
  const refineTag = refine && !running ? chip(t(refine.key, refine.args), refine.kind, refine.key === "ses.refine_done" ? "sparkle" : null) : null;
  if (refineTag && refine.title) refineTag.title = refine.title;
  const tr = h(
    "tr",
    {},
    h(
      "td",
      { class: "c-title" },
      h("div", { class: "session-title", title }, title),
      h("div", { class: "session-meta" }, `${platform} · `, h("span", { class: "nowrap" }, dateTime(s.created_at))),
      s.error ? h("div", { class: "session-error" }, s.error) : null,
      ...(s.hook_errors || []).map((e) => h("div", { class: "session-error" }, t("ses.hook_failed", { hook: e.hook, error: e.error }))),
    ),
    h(
      "td",
      { class: "c-state" },
      h("div", { class: "chips" }, stateChip, refineTag, s.incomplete ? chip(t("ses.incomplete"), "warn") : null, s.lost_audio ? chip(t("ses.lost_audio"), "warn") : null),
      refine && refine.actions.length ? refineButtons(s, refine.actions) : null,
    ),
    h("td", { class: "num", dataset: { label: t("ses.duration") } }, duration || "—"),
    h("td", { class: "num", dataset: { label: t("ses.speakers") } }, typeof s.speakers === "number" ? String(s.speakers) : "—"),
    h("td", { dataset: { label: t("ses.coverage") } }, coverageCell(s)),
    h(
      "td",
      { class: "c-actions" },
      h(
        "div",
        { class: "row-actions" },
        hasOutput ? iconBtn("folder", t("ses.open"), () => revealSession(s)) : null,
        hasOutput ? iconBtn("copy", t("ses.copy_path"), () => copyText(s.outputs[0]).then(copied)) : null,
        retryable ? iconBtn("refresh", t("ses.retry"), () => retrySession(s)) : null,
      ),
    ),
  );
  // The meter width is a style property set from a number (never parsed from text): CSP allows it.
  const bar = tr.querySelector(".meter > i");
  if (bar) bar.style.width = `${Math.round(Math.max(0, Math.min(1, s.coverage)) * 100)}%`;
  return tr;
}

function refineButtons(s, actions) {
  const busy = state.busy.has(`refine:${s.id}`);
  const small = (label, onclick, iconName) => btn(label, onclick, { kind: "ghost", iconName, busy: busy && iconName !== "sparkle", disabled: busy });
  return h(
    "div",
    { class: "refine-actions" },
    actions.includes("edits") ? small(t("ses.edits"), () => openEdits(s, refineSession, savedRefineOn()), "sparkle") : null,
    actions.includes("refine") ? small(t("ses.refine"), () => refineSession(s, "refine"), "refresh") : null,
    actions.includes("refine_again") ? small(t("ses.refine_again"), () => refineSession(s, "refine"), "refresh") : null,
  );
}

export function renderSessions() {
  const refresh = btn(t("common.refresh"), refreshSessions, { iconName: "refresh" });
  if (!state.sessionsLoaded) return [panelHead(t("ses.title"), t("ses.sub"), refresh), h("div", { class: "sk sk-card" })];
  if (state.sessions.length === 0) {
    const unpaired = state.status && state.status.paired_browsers === 0;
    return [
      panelHead(t("ses.title"), t("ses.sub"), refresh),
      card({
        body: [
          empty("sessions", t("ses.empty_title"), unpaired ? t("ses.empty_unpaired") : t("ses.empty")),
          unpaired ? command("pleed pair", t("common.copy"), copied) : null,
        ],
      }),
    ];
  }
  return [
    panelHead(t("ses.title"), t("ses.sub"), refresh),
    card({
      body: h(
        "div",
        { class: "table-wrap" },
        h(
          "table",
          { class: "sessions-table" },
          h("thead", {}, h("tr", {}, h("th", {}, t("ses.call")), h("th", {}, t("ses.state")), h("th", {}, t("ses.duration")), h("th", {}, t("ses.speakers")), h("th", {}, t("ses.coverage")), h("th", {}, h("span", { class: "visually-hidden" }, t("ses.actions"))))),
          h("tbody", {}, state.sessions.map(sessionRow)),
        ),
      ),
      className: "flush",
    }),
    h("p", { class: "field-hint" }, t("ses.coverage_hint")),
  ];
}

// ---- About -----------------------------------------------------------------------------------------

export async function loadDoctor() {
  state.doctor = { lang: state.lang, checks: null, loading: true };
  if (state.section === "about") hooks.rerender();
  try {
    state.doctor = { lang: state.lang, checks: await api(`/v1/doctor?lang=${state.lang}`) };
  } catch (error) {
    state.doctor = { lang: state.lang, checks: null, error: errorText(error) };
  }
  if (state.section === "about") hooks.rerender();
}

function doctorList() {
  const d = state.doctor;
  if (!d || d.loading) return h("div", { class: "card-body" }, h("div", { class: "sk sk-line" }), h("div", { class: "sk sk-line" }), h("div", { class: "sk sk-line" }));
  if (d.error) return h("div", { class: "card-body" }, note("bad", "alert", t("about.doctor_failed", { error: d.error })));
  return h(
    "ul",
    { class: "checks-list" },
    d.checks.map((c) => {
      const kind = !c.ok ? "fail" : c.warn ? "warn" : "ok";
      return h(
        "li",
        { class: kind },
        icon(kind === "ok" ? "check" : kind === "warn" ? "alert" : "x"),
        h("div", {}, h("div", {}, c.message), h("div", { class: "check-id" }, c.id), kind !== "ok" && c.fix ? h("div", { class: "check-fix" }, ...richText(c.fix)) : null),
      );
    }),
  );
}

export function renderAbout() {
  const s = state.status || {};
  const pair = (k, v) => [h("div", { class: "k" }, k), h("div", { class: "v" }, v)];
  const failing = state.doctor?.checks ? state.doctor.checks.filter((c) => !c.ok).length : 0;
  return [
    panelHead(t("about.title"), t("about.sub")),
    card({
      title: "pleed",
      body: h(
        "div",
        { class: "kv" },
        pair(t("about.version"), s.version || "—"),
        pair(t("about.protocol"), s.protocol ?? "—"),
        pair(t("about.browsers"), typeof s.paired_browsers === "number" ? String(s.paired_browsers) : "—"),
        pair(t("about.port"), String(state.draft?.settings.server?.port ?? "—")),
        pair(t("about.config"), state.configPath ? h("code", {}, state.configPath) : "—"),
      ),
    }),
    card({
      title: t("about.doctor"),
      description: failing ? t("about.doctor_problems", { count: failing }) : t("about.doctor_desc"),
      actions: btn(t("about.run_again"), loadDoctor, { iconName: "refresh", busy: state.doctor?.loading }),
      rows: doctorList(),
    }),
    card({
      title: t("about.commands"),
      body: [
        h("div", { class: "field" }, h("span", { class: "field-hint" }, t("about.cmd_doctor")), command("pleed doctor", t("common.copy"), copied)),
        h("div", { class: "field" }, h("span", { class: "field-hint" }, t("about.cmd_pair")), command("pleed pair", t("common.copy"), copied)),
        h("div", { class: "field" }, h("span", { class: "field-hint" }, t("about.cmd_setup")), command("pleed setup", t("common.copy"), copied)),
      ],
    }),
    card({
      title: t("about.docs"),
      body: h(
        "div",
        { class: "links" },
        h("a", { class: "btn", href: `${DOCS}#readme`, target: "_blank", rel: "noopener noreferrer" }, icon("external"), t("about.readme")),
        h("a", { class: "btn", href: `${DOCS}/tree/main/docs`, target: "_blank", rel: "noopener noreferrer" }, icon("external"), t("about.docs_folder")),
        h("a", { class: "btn", href: `${DOCS}/issues`, target: "_blank", rel: "noopener noreferrer" }, icon("external"), t("about.issues")),
      ),
    }),
  ];
}
