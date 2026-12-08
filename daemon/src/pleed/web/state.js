// The page's state and the hooks the panels call back into (set by app.js). One object, no framework:
// panels read it, change it in their event handlers, then call `changed()` or `rerender()`.

import { translate } from "./i18n.js";

export const state = {
  token: null,
  expired: false, // the daemon refused the token (it lasts one hour)
  uiLanguage: "auto", // the language picked before the settings are loaded (no access yet)
  lang: "en",
  schema: null,
  readonly: [],
  // What the settings form edits: settings (minus read-only sections, outputs and aliases), alias rows
  // and output destinations. `baseline` is the same shape as last loaded or saved: unsaved = they differ.
  draft: null,
  baseline: null,
  hooks: {}, // read-only hooks section as the daemon shows it (masked)
  engines: [],
  sessions: [],
  sessionsLoaded: false,
  status: null,
  statusDown: false,
  calendars: [], // GET /v1/calendars: sync state per calendar
  doctor: null, // {lang, checks} once loaded
  section: "recording",
  engineTests: {}, // engine -> {busy, result}
  calendarTests: {}, // calendar id -> {busy, result}
  busy: new Set(), // ids of buttons whose action is running
  configPath: null, // the settings file, home folder as ~ (GET /v1/settings)
  revision: null, // the settings revision the draft was loaded from (sent as If-Match with a save)
  modelOther: {}, // engine -> the «Other…» model field is open
  languageOther: false, // the «Other code…» language field is open
  calendarOpen: {}, // calendar id -> its edit section is open
  // GET /v1/refine for the refine card: {key (language and server picked), data, loading, error}.
  refineInfo: null,
  refineTest: null, // «Check» of the refine card: {busy, result}
  glossarySuggestions: null, // {pending, dismissed: [{term, calls}], loading, error}
  glossaryPaste: null, // the «Paste a list» box while open: {text, problems}
  invalid: {},
};

export const t = (key, vars) => translate(state.lang, key, vars);

export const hooks = {
  changed: () => {}, // the draft changed: refresh the save bar and validation
  rerender: () => {}, // re-render the visible panel
  toast: () => {}, // toast(text, kind)
  confirm: async () => false, // confirm({title, text, ok}) -> boolean
  announce: () => {}, // announce(text) to screen readers
  accessLost: () => {}, // accessLost(fresh): the daemon refused the token; fresh = another tab's, or null
};
