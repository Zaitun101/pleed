// Pure helpers of the settings page (no DOM): alias rows, URL masking, schema lookups, the engine
// chain, unsaved-change tracking, output destinations, file name preview, formatters.
// Kept apart from app.js so they can be tested with node.

// The daemon matches aliases ignoring case and runs of whitespace (outputs.base.display_names).
export function normalizeName(name) {
  return String(name).split(/\s+/).filter(Boolean).join(" ").toLowerCase();
}

// {"Ann": "Anna K"} -> [{from: "Ann", to: "Anna K"}]. The page edits rows, never the object:
// a half-typed name must not overwrite another alias.
export function aliasRowsFrom(aliases) {
  return Object.entries(aliases || {}).map(([from, to]) => ({ from, to }));
}

// Problems that block saving: [{index, kind: "empty_from" | "empty_to" | "duplicate", name, of?}].
export function aliasProblems(rows) {
  const problems = [];
  const firstSeen = new Map();
  rows.forEach((row, index) => {
    const key = normalizeName(row.from);
    if (!key) {
      problems.push({ index, kind: "empty_from", name: row.from });
      return;
    }
    if (!String(row.to).trim()) problems.push({ index, kind: "empty_to", name: row.from });
    if (firstSeen.has(key)) problems.push({ index, kind: "duplicate", name: row.from, of: firstSeen.get(key) });
    else firstSeen.set(key, index);
  });
  return problems;
}

// Rows -> the object the daemon stores. Refuses rows with problems: nothing is dropped silently.
export function aliasesFromRows(rows) {
  if (aliasProblems(rows).length) throw new Error("alias rows have problems");
  const aliases = {};
  for (const row of rows) aliases[row.from.trim()] = row.to.trim();
  return aliases;
}

// "https://user:pw@hooks.example.com/services/T0/B0/secret?x=1" -> "https://hooks.example.com/...".
// Scheme and host only; anything that is not a URL is not shown at all (it may be a secret).
export function maskUrl(value) {
  if (!value) return null;
  try {
    const url = new URL(String(value));
    return url.host ? `${url.protocol}//${url.host}/...` : null;
  } catch {
    return null;
  }
}

export function schemaProperty(schema, definition, property) {
  const node = schema && schema.$defs && schema.$defs[definition];
  return (node && node.properties && node.properties[property]) || {};
}

// Allowed values of a field (pydantic puts them in "enum"); [] when the schema has none.
export function enumFromSchema(schema, definition, property) {
  const { enum: values } = schemaProperty(schema, definition, property);
  return Array.isArray(values) ? [...values] : [];
}

export function defaultFromSchema(schema, definition, property) {
  return schemaProperty(schema, definition, property).default;
}

// A select's choices: the allowed values, plus the current one when it is not among them.
export function choicesWith(values, current) {
  return current === undefined || values.includes(current) ? [...values] : [...values, current];
}

// ---- engine chain ----------------------------------------------------------------------------
// The chain is a list of engine names in the order they are tried; a name appears at most once.
// Every helper returns a new array: the page re-renders from state, never edits a list in place.

export function uniqueChain(names) {
  return [...new Set((names || []).filter((n) => typeof n === "string" && n))];
}

// Move the item at `from` to position `to` (both clamped to the list).
export function moveItem(list, from, to) {
  const items = [...list];
  if (items.length === 0) return items;
  const last = items.length - 1;
  const clamp = (i) => Math.min(Math.max(i, 0), last);
  const [item] = items.splice(clamp(from), 1);
  items.splice(clamp(to), 0, item);
  return items;
}

export function addUnique(list, name) {
  return list.includes(name) ? [...list] : [...list, name];
}

// Names that can still be added: "auto" first, then every engine the daemon lists, minus the chain.
export function chainCandidates(chain, engineNames) {
  return uniqueChain(["auto", ...engineNames]).filter((n) => !chain.includes(n));
}

// ---- unsaved changes ---------------------------------------------------------------------------

// JSON with object keys sorted, so key order never reads as a change.
export function stableStringify(value) {
  if (Array.isArray(value)) return `[${value.map(stableStringify).join(",")}]`;
  if (value && typeof value === "object") {
    const keys = Object.keys(value).filter((k) => value[k] !== undefined).sort();
    return `{${keys.map((k) => `${JSON.stringify(k)}:${stableStringify(value[k])}`).join(",")}}`;
  }
  return JSON.stringify(value === undefined ? null : value);
}

export function isDirty(baseline, draft) {
  return stableStringify(baseline) !== stableStringify(draft);
}

// Whether one engine's options (model, ...) differ from what is saved: an engine test runs with the
// saved settings, so the page asks to save first.
export function engineOptionsDirty(baseline, draft, engine) {
  const pick = (settings) => ((settings && settings.transcription && settings.transcription.options) || {})[engine] || {};
  return isDirty(pick(baseline), pick(draft));
}

// ---- engine models and spoken language ----------------------------------------------------------------

export const OTHER = "__other__";

// The model select of an engine: "" is the engine's default, a catalog value, or OTHER (free text).
// `info` is the catalog entry the selection downloads (null for a custom model or no catalog).
export function modelChoice(row, current) {
  const models = (row && row.models) || [];
  const value = current || "";
  const known = value === "" || models.some((m) => m.value === value);
  const defaultModel = (row && row.default_model) || "";
  const defaultEntry = models.find((m) => m.value === defaultModel) || null;
  const info = value === "" ? defaultEntry : models.find((m) => m.value === value) || null;
  return { models, defaultLabel: defaultEntry ? defaultEntry.label : defaultModel, selected: known ? value : OTHER, other: !known, info };
}

// Download size the way the setup wizard words it: "486 MB", "1.6 GB" (decimal comma in Russian).
export function formatSize(mb, lang) {
  if (mb < 1000) return lang === "ru" ? `${mb} МБ` : `${mb} MB`;
  const number = (mb / 1000).toFixed(1);
  return lang === "ru" ? `${number.replace(".", ",")} ГБ` : `${number} GB`;
}

// Offered in the spoken-language select (any other ISO code goes through "Other code…").
export const SPOKEN_LANGUAGES = ["en", "ru", "uk", "de", "es", "fr", "pt", "it", "tr", "zh", "ja", "ko"];

export function languageName(code, lang) {
  try {
    const name = new Intl.DisplayNames([lang], { type: "language", fallback: "none" }).of(code);
    return name ? name.charAt(0).toLocaleUpperCase(lang) + name.slice(1) : code;
  } catch {
    return code;
  }
}

export function languageChoice(value) {
  const code = value || "auto";
  const known = code === "auto" || SPOKEN_LANGUAGES.includes(code);
  return { selected: known ? code : OTHER, other: !known };
}

// ---- outputs: destinations ------------------------------------------------------------------------
// The daemon stores one entry per format ({type, dir, filename, template?, ...}). The page shows
// destinations instead: a folder + file name with a checklist of formats. Each format keeps its own
// original entry, so keys the page does not know survive a save.

// A format appears at most once per destination: a second entry of the same type with the same folder
// and name (possible in hand-written TOML, e.g. two templates) gets a card of its own, so toggling a
// format can never merge or drop one.
export function groupOutputs(outputs) {
  const groups = [];
  for (const entry of outputs || []) {
    let group = groups.find((g) => g.dir === entry.dir && g.filename === entry.filename && !g.entries.some((e) => e.type === entry.type));
    if (!group) {
      group = { dir: entry.dir, filename: entry.filename, entries: [] };
      groups.push(group);
    }
    group.entries.push(structuredClone(entry));
  }
  return groups;
}

export function groupTypes(group) {
  return group.entries.map((e) => e.type);
}

// A new group with `type` checked or unchecked (a new format starts with the group's folder and name).
export function toggleType(group, type, on) {
  const entries = group.entries.filter((e) => e.type !== type);
  if (on) {
    const old = group.entries.find((e) => e.type === type);
    entries.push(old ? old : { type, dir: group.dir, filename: group.filename });
  }
  return { ...group, entries };
}

export function outputsFromGroups(groups) {
  return groups.flatMap((g) => g.entries.map((e) => ({ ...e, dir: g.dir, filename: g.filename })));
}

// ---- file names (mirrors pleed.outputs.naming for the preview) -----------------------------------

const EXTENSIONS = { markdown: "md" };
const MAX_NAME_CHARS = 120;
// Control characters and the characters file systems refuse.
const UNSAFE = /[\u0000-\u001f\u007f-\u009f<>:"/\\|?*]/g;

export function extensionFor(type) {
  return EXTENSIONS[type] || type;
}

function cleanPart(text) {
  return String(text).replace(UNSAFE, " ").normalize("NFC").split(/\s+/).filter(Boolean).join(" ").replace(/^[ .]+|[ .]+$/g, "");
}

// -> {name} or {error: "unknown", placeholder}. `sample` maps placeholder -> value.
export function previewFilename(template, sample, placeholders, ext) {
  const known = new Set(placeholders || []);
  let unknown = null;
  const expanded = String(template).replace(/\{(\w+)\}/g, (match, key) => {
    if (!known.has(key)) {
      unknown = unknown ?? key;
      return "";
    }
    return cleanPart(sample[key] ?? "");
  });
  if (unknown !== null) return { error: "unknown", placeholder: unknown };
  const stem = cleanPart(expanded) || "transcript";
  const suffix = `.${ext}`;
  return { name: stem.slice(0, MAX_NAME_CHARS - suffix.length).replace(/[ .]+$/, "") + suffix };
}

// The daemon refuses a relative output folder (it would depend on its working directory).
export function dirProblem(dir) {
  const value = String(dir ?? "").trim();
  if (!value) return "empty";
  if (value.startsWith("~") || value.startsWith("/") || /^[A-Za-z]:[\\/]/.test(value) || value.startsWith("\\\\")) {
    return null;
  }
  return "relative";
}

// ---- small formatters ------------------------------------------------------------------------------

export function formatDuration(ms) {
  if (typeof ms !== "number" || !Number.isFinite(ms) || ms < 0) return "";
  const total = Math.round(ms / 1000);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = String(total % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
}

// Attribution coverage (share of speech time with a resolved name) as a colour level.
export function coverageLevel(coverage) {
  if (typeof coverage !== "number") return "none";
  if (coverage >= 0.9) return "good";
  if (coverage >= 0.6) return "fair";
  return "poor";
}

// Theme preference ("system" | "light" | "dark") -> the theme to show.
export function resolveTheme(preference, systemDark) {
  if (preference === "light" || preference === "dark") return preference;
  return systemDark ? "dark" : "light";
}

// ---- access ----------------------------------------------------------------------------------------

export const TOKEN_KEY = "pleed.token";

// What the page can do right now: "no_token" (opened without one), "expired" (the daemon refused it),
// "down" (the daemon does not answer), "loading", or "ok".
export function accessState({ token, status, statusDown, expired }) {
  if (!token) return expired ? "expired" : "no_token";
  if (statusDown) return "down";
  return status ? "ok" : "loading";
}

// `pleed settings` and the extension open /ui/#token=...[&section=...].
export function tokenFromFragment(hash) {
  const fragment = new URLSearchParams(String(hash || "").replace(/^#/, ""));
  const token = fragment.get("token");
  return { token: token || null, section: token ? fragment.get("section") || null : null };
}

// The daemon refused `used`: forget it, unless another tab has stored a fresh one in the meantime.
export function forgetToken(storage, used) {
  try {
    if (storage.getItem(TOKEN_KEY) === used) storage.removeItem(TOKEN_KEY);
  } catch {
    // storage blocked (or none): nothing was kept
  }
}

// After the daemon refused `used`: the token another tab stored meanwhile, or null when there is none
// (then access has really expired). `used` itself is forgotten.
export function tokenAfterRefusal(storage, used) {
  forgetToken(storage, used);
  try {
    const stored = storage.getItem(TOKEN_KEY);
    return stored && stored !== used ? stored : null;
  } catch {
    return null;
  }
}

// The settings revision in an `ETag` header (`"abc123"`, maybe weak `W/"…"`); null without one.
export function revisionFromEtag(etag) {
  if (typeof etag !== "string" || !etag.trim()) return null;
  return etag.trim().replace(/^W\//, "").replace(/^"|"$/g, "") || null;
}

// The calendars of a settings body, minus those the daemon no longer has (removed in another tab or
// by the CLI since the page loaded): an edit of one of those has nowhere to go.
export function keepKnownCalendars(calendars, knownIds) {
  const known = new Set(knownIds);
  return (calendars || []).filter((c) => known.has(c.id));
}

// ---- glossary --------------------------------------------------------------------------------------
// Mirrors pleed.config.GlossaryEntry: a term and the spellings the recogniser produces instead.

export const GLOSSARY_TERM_CHARS = 80;
export const GLOSSARY_MAX_VARIANTS = 20;

const foldTerm = (term) => String(term).trim().toLocaleLowerCase();

// "фаст сел, фастсел" -> ["фаст сел", "фастсел"]: trimmed, blanks and repeats dropped (as the daemon does).
export function splitVariants(text) {
  return [...new Set(String(text ?? "").split(",").map((v) => v.trim()).filter(Boolean))];
}

// «Paste a list»: one term per line, `term: variant, variant`; blank lines and `#` comments skipped
// (the format of `pleed glossary import`). A line that cannot be an entry is reported, never dropped
// silently: {entries, problems: [{line (1-based), code: "empty_term" | "too_long"}]}.
export function parseGlossaryText(text) {
  const entries = [];
  const problems = [];
  String(text ?? "").split(/\r?\n/).forEach((raw, index) => {
    const line = raw.trim();
    if (!line || line.startsWith("#")) return;
    const colon = line.indexOf(":");
    const term = (colon < 0 ? line : line.slice(0, colon)).trim();
    const variants = colon < 0 ? [] : splitVariants(line.slice(colon + 1));
    if (!term) problems.push({ line: index + 1, code: "empty_term" });
    else if ([term, ...variants].some((v) => v.length > GLOSSARY_TERM_CHARS)) problems.push({ line: index + 1, code: "too_long" });
    else entries.push({ term, variants });
  });
  return { entries, problems };
}

// Problems that block saving: [{row, code: "empty_term" | "duplicate" | "too_long" | "too_many", first?}].
// Terms compare ignoring case, like the daemon's check.
export function glossaryProblems(entries) {
  const problems = [];
  const firstSeen = new Map();
  (entries || []).forEach((entry, row) => {
    const key = foldTerm(entry.term);
    const variants = entry.variants || [];
    if (!key) problems.push({ row, code: "empty_term" });
    else if (firstSeen.has(key)) problems.push({ row, code: "duplicate", first: firstSeen.get(key) });
    else firstSeen.set(key, row);
    if ([String(entry.term).trim(), ...variants].some((v) => v.length > GLOSSARY_TERM_CHARS)) problems.push({ row, code: "too_long" });
    if (variants.length > GLOSSARY_MAX_VARIANTS) problems.push({ row, code: "too_many" });
  });
  return problems;
}

// Pasted entries into the glossary: a known term (any case) keeps its spelling and gains the new
// variants, a new one is appended. -> {entries, added, updated}; the input is not changed.
export function mergeGlossary(entries, additions) {
  const merged = structuredClone(entries || []);
  let added = 0;
  let updated = 0;
  for (const entry of additions || []) {
    const known = merged.find((e) => foldTerm(e.term) === foldTerm(entry.term));
    if (!known) {
      merged.push({ term: entry.term, variants: [...entry.variants] });
      added += 1;
      continue;
    }
    const fresh = entry.variants.filter((v) => !known.variants.some((k) => k.toLocaleLowerCase() === v.toLocaleLowerCase()));
    if (fresh.length) {
      known.variants = [...known.variants, ...fresh];
      updated += 1;
    }
  }
  return { entries: merged, added, updated };
}

// The Glossary «Suggested» list, as the draft has it: what the daemon offers plus what was dismissed in
// an earlier save (so «Restore» brings one back at once, with its count), minus the terms the draft
// has in the glossary or dismissed. Case ignored, most calls first.
export function suggestionList(loaded, glossary, dismissed) {
  const fold = (term) => String(term).trim().toLocaleLowerCase();
  const known = new Set([...(glossary || []).map((e) => fold(e.term)), ...(dismissed || []).map(fold)]);
  const seen = new Set();
  const out = [];
  for (const s of [...(loaded?.pending || []), ...(loaded?.dismissed || [])]) {
    const key = fold(s.term);
    if (known.has(key) || seen.has(key)) continue;
    seen.add(key);
    out.push({ term: s.term, calls: s.calls });
  }
  return out.sort((a, b) => b.calls - a.calls || fold(a.term).localeCompare(fold(b.term)));
}

// ---- «What was corrected»: word diff ----------------------------------------------------------------

// Words and single punctuation marks, each with whether whitespace came before it, so "работает" and
// "работает." differ only by the added full stop.
function diffTokens(text) {
  const tokens = [];
  for (const match of String(text ?? "").matchAll(/(\s*)([\p{L}\p{N}_]+(?:['’-][\p{L}\p{N}_]+)*|[^\s\p{L}\p{N}_])/gu)) {
    tokens.push({ text: match[2], space: tokens.length > 0 && match[1].length > 0 });
  }
  return tokens;
}

// Word-level diff (longest common subsequence): [{text, kind: "same" | "del" | "ins", space}], the words
// removed from a changed stretch before the ones put in. Very long texts (never one utterance in
// practice) are shown as all removed and all added rather than spending seconds on the table.
export function wordDiff(before, after) {
  const a = diffTokens(before);
  const b = diffTokens(after);
  const mark = (tokens, kind) => tokens.map((t) => ({ ...t, kind }));
  if (a.length * b.length > 250000) return [...mark(a, "del"), ...mark(b, "ins")];
  // lcs[i][j]: length of the common subsequence of a[i:] and b[j:].
  const lcs = Array.from({ length: a.length + 1 }, () => new Uint16Array(b.length + 1));
  for (let i = a.length - 1; i >= 0; i -= 1) {
    for (let j = b.length - 1; j >= 0; j -= 1) {
      lcs[i][j] = a[i].text === b[j].text ? lcs[i + 1][j + 1] + 1 : Math.max(lcs[i + 1][j], lcs[i][j + 1]);
    }
  }
  const out = [];
  let i = 0;
  let j = 0;
  while (i < a.length || j < b.length) {
    if (i < a.length && j < b.length && a[i].text === b[j].text) {
      out.push({ text: b[j].text, kind: "same", space: b[j].space });
      i += 1;
      j += 1;
    } else if (j >= b.length || (i < a.length && lcs[i + 1][j] >= lcs[i][j + 1])) {
      out.push({ text: a[i].text, kind: "del", space: a[i].space });
      i += 1;
    } else {
      out.push({ text: b[j].text, kind: "ins", space: b[j].space });
      j += 1;
    }
  }
  return out;
}

// ---- AI refine: sessions and the Transcription card -----------------------------------------------

// The refine chip of a sessions row: {key, kind, args, actions} or null when there is nothing to say.
// `actions`: "edits" («What was corrected»), "refine" («Improve»), "refine_again" («Improve again»);
// the last two only when the daemon would accept a new pass (`refinable`) and refine is on in the saved
// settings (`refineOn`): a pass sends the call's text to the provider the refine card names, which is
// folded away while the switch is off. A call done without any pass gets «Improve» then too.
export function refineChip(session, refineOn) {
  if (!session || session.excluded) return null;
  if (session.state === "processing" && session.phase === "refine") return { key: "ses.refine_running", kind: "accent", args: {}, actions: [] };
  if (session.state !== "done") return null;
  const canRefine = session.refinable !== false && Boolean(refineOn);
  const refine = session.refine;
  if (!refine) return canRefine ? { key: "ses.refine_offer", kind: "outline", args: {}, actions: ["refine"] } : null;
  const left = Math.max(0, (refine.chunks ?? 0) - (refine.chunks_done ?? 0));
  const chips = {
    refined: () => ({ key: "ses.refine_done", kind: "good", args: { edits: refine.edits ?? 0, count: refine.edits ?? 0 }, actions: ["edits"] }),
    partial: () => ({
      key: refine.reason ? "ses.refine_partial_reason" : "ses.refine_partial",
      kind: "warn",
      args: { left, total: refine.chunks ?? 0, ...(refine.reason ? { reason: refine.reason } : {}) },
      actions: ["edits", ...(canRefine ? ["refine"] : [])],
    }),
    fallback: () => ({
      key: refine.reason ? "ses.refine_fallback" : "ses.refine_off",
      kind: "warn",
      args: refine.reason ? { reason: refine.reason } : {},
      actions: canRefine ? ["refine"] : [],
    }),
    reverted: () => ({ key: "ses.refine_reverted", kind: "outline", args: {}, actions: canRefine ? ["refine_again"] : [] }),
  };
  return chips[refine.status] ? chips[refine.status]() : null;
}

// The buttons of «What was corrected»: «Undo AI» while the refinement is in the transcript (always:
// it sends nothing anywhere), «Improve again» once it was taken back and only while refine is on.
export function editsActions(status, refinable, refineOn) {
  if (refinable === false) return [];
  if (status === "refined" || status === "partial") return ["revert"];
  if (status === "reverted" && refineOn) return ["refine_again"];
  return [];
}

// The title a call is shown under: as the transcript files name it (the title, else the meeting code);
// null when it has neither (the page then says «untitled»).
export function sessionTitle(session) {
  const title = String(session?.title || "").trim();
  return title || session?.meeting_code || null;
}

// Turning the refine switch: on, the second opinion is preselected where the bench measured it (unless one
// is already chosen); off, it is dropped, or every call would still be recognised twice (and, with a cloud
// engine, sent there) while the card that says so is folded. `ctx`: {engines, primary, language}.
export function refineToggled(refine, on, ctx) {
  refine.enabled = on;
  if (!on) refine.second_engine = null;
  else if (!refine.second_engine && ctx && ctx.engines) refine.second_engine = recommendedSecondEngine(ctx.engines, ctx.primary, ctx.language);
  return refine;
}

const PROGRAMS = { "claude-code": "claude", codex: "codex" };

// Why «Check» cannot run with the refine settings being edited: {key, args} or null when it can.
// `data` is GET /v1/refine (programs found, key stored), `destination` refineDestination's answer.
export function refineTestBlocker(refine, data, destination) {
  const provider = refine && refine.provider;
  const info = data || {};
  if (PROGRAMS[provider]) {
    const found = provider === "claude-code" ? info.claude_path : info.codex_path;
    return found ? null : { key: "tr.refine_test_need_program", args: { program: PROGRAMS[provider] } };
  }
  if (provider === "command") return destination ? null : { key: "tr.refine_test_need_command", args: {} };
  if (!destination) return { key: "tr.refine_test_pick", args: {} };
  if (!destination.local && !info.key_set) return { key: "tr.refine_test_need_key", args: {} }; // no key, no model list
  if (!refine.model) return { key: "tr.refine_test_need_model", args: {} };
  return null;
}

// «Done in N s» of «Check»: whole seconds, "<1" below one (never «0 s»).
export function testSeconds(seconds) {
  const value = Number(seconds) || 0;
  return value < 0.95 ? "<1" : String(Math.round(value));
}

// Engine names as people know them, for the second-opinion select (a cloud engine goes by its provider).
const ENGINE_NAMES = { gigaam: "GigaAM v4", "mlx-whisper": "Whisper (MLX)", "faster-whisper": "Whisper (faster-whisper)" };

// One option of the second-opinion select: {label, tags} (tags are text keys, in this order).
export function secondEngineOption(row) {
  const label = (row.kind === "cloud" && row.provider) || ENGINE_NAMES[row.name] || row.name;
  const tags = [];
  if (row.kind === "cloud") {
    tags.push("tr.refine_second_cloud");
    if (row.key_set === false) tags.push("tr.refine_second_no_key");
    else if (!row.available) tags.push("tr.unavailable");
  } else if (!row.available) tags.push("tr.not_installed");
  return { label, tags };
}

// The line under the second-opinion select: a local engine doubles the recognition time here; a cloud
// one recognises every line again at its provider.
export function secondEngineHint(row) {
  if (row && row.kind === "cloud") return { key: "tr.refine_second_hint_cloud", args: { provider: row.provider || row.name } };
  return { key: "tr.refine_second_hint", args: {} };
}

const SERVICE_DESTINATIONS = { "claude-code": "Anthropic", codex: "OpenAI" };
const LOCAL_HOSTS = new Set(["localhost", "127.0.0.1", "[::1]", "::1"]);

function hostOf(url) {
  try {
    const parsed = new URL(url);
    return { host: parsed.host, local: LOCAL_HOSTS.has(parsed.hostname) };
  } catch {
    return null;
  }
}

// Who would receive a call's text with the refine settings being edited (the daemon's own answer in
// GET /v1/refine is about the saved ones): {label, local, kind} or null when nothing is chosen yet.
// `info` is that answer: presets, the saved command (masked) and address (masked).
export function refineDestination(refine, info) {
  const provider = refine && refine.provider;
  if (SERVICE_DESTINATIONS[provider]) return { label: SERVICE_DESTINATIONS[provider], local: false, kind: "service" };
  if (provider === "command") {
    const program = info && info.command && info.command[0];
    return program ? { label: program.split(/[\\/]/).pop() || program, local: false, kind: "command" } : null;
  }
  if (provider !== "openai-compatible") return null;
  if (info && info.base_url) {
    const host = hostOf(info.base_url);
    return host ? { label: host.host, local: host.local, kind: "api" } : null;
  }
  const preset = ((info && info.presets) || []).find((p) => p.id === refine.preset);
  const host = preset && hostOf(preset.url);
  return host ? { label: `${preset.label} (${host.host})`, local: preset.local, kind: "api" } : null;
}

// The privacy line under the refine settings: where the call's text goes, and the audio too when the
// second engine is a cloud one. -> {key, args, kind: "good" | "warn"} or null without a destination.
export function privacyLine(destination, secondEngine) {
  if (!destination) return null;
  const audio = secondEngine && secondEngine.kind === "cloud" ? secondEngine.provider || secondEngine.name : null;
  if (destination.local) {
    return audio ? { key: "tr.refine_privacy_audio_local", args: { audio }, kind: "warn" } : { key: "tr.refine_privacy_local", args: {}, kind: "good" };
  }
  if (destination.kind === "command") {
    const name = destination.label;
    return audio ? { key: "tr.refine_privacy_audio_command", args: { audio, name }, kind: "warn" } : { key: "tr.refine_privacy_command", args: { name }, kind: "warn" };
  }
  const dest = destination.label;
  return audio ? { key: "tr.refine_privacy_audio", args: { audio, dest }, kind: "warn" } : { key: "tr.refine_privacy_remote", args: { dest }, kind: "warn" };
}

const WHISPERS = ["mlx-whisper", "faster-whisper"];

// The second-opinion engine select: every engine except the main one, installed local ones first,
// then installed cloud ones, then the rest; `suggested` is the one the checkbox ticks: the measured pair
// of recommendedSecondEngine when installed, else the first installed one.
export function secondEngines(engineRows, primary, language) {
  const rows = (engineRows || []).filter((e) => e.name !== primary);
  const group = (e) => (!e.available ? 2 : e.kind === "cloud" ? 1 : 0);
  const choices = rows.map((e, i) => [group(e), i, e.name]).sort((x, y) => x[0] - y[0] || x[1] - y[1]).map((x) => x[2]);
  const installed = new Set(rows.filter((e) => e.available).map((e) => e.name));
  const suggested = recommendedSecondEngine(rows, primary, language) || choices.find((n) => installed.has(n)) || choices[0] || null;
  return { choices, suggested };
}

// Turning the refine on ticks the second opinion («recommended on») only where the bench measured it:
// Russian or detected calls, the Whisper + GigaAM pair (whichever is not the main engine; MLX before
// faster-whisper, since MLX is only installed on Apple silicon), and only an installed one. -> name | null.
export function recommendedSecondEngine(engineRows, primary, language) {
  const lang = String(language || "auto");
  if (lang !== "auto" && !lang.startsWith("ru")) return null;
  const partners = WHISPERS.includes(primary) ? ["gigaam"] : primary === "gigaam" ? WHISPERS : [];
  const installed = new Set((engineRows || []).filter((e) => e.available).map((e) => e.name));
  return partners.find((n) => installed.has(n)) || null;
}
