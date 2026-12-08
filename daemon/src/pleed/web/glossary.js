// The Glossary panel: terms the AI refine must spell exactly so, with how the recogniser tends to hear
// them; suggestions the refine found in several calls («Accept» / «Delete»), and the deleted ones under
// a fold. Everything here edits the draft (`glossary`, `glossary_dismissed`): the save bar saves it.

import { ApiError, api, describeError } from "./api.js";
import { icon } from "./page-icons.js";
import { GLOSSARY_MAX_VARIANTS, GLOSSARY_TERM_CHARS, glossaryProblems, mergeGlossary, parseGlossaryText, splitVariants, suggestionList } from "./logic.js";
import { hooks, state, t } from "./state.js";
import { btn, card, chip, empty, h, iconBtn, note, panelHead, textInput } from "./ui.js";

const fold = (term) => String(term).trim().toLocaleLowerCase();

// GET /v1/glossary/suggestions: {pending, dismissed}, each [{term, calls}]; the dismissed ones come too,
// so «Restore» on one dismissed in an earlier save lists it again at once.
export async function loadGlossarySuggestions() {
  const before = state.glossarySuggestions;
  state.glossarySuggestions = { pending: before?.pending || [], dismissed: before?.dismissed || [], loading: true };
  if (state.section === "glossary") hooks.rerender();
  try {
    const answer = await api("/v1/glossary/suggestions");
    state.glossarySuggestions = { pending: answer.pending || [], dismissed: answer.dismissed || [], loading: false };
  } catch (error) {
    // A refused token: the access banner says so; the card shows nothing instead of «Loading…» for good.
    const refused = error instanceof ApiError && error.status === 401;
    state.glossarySuggestions = { pending: [], dismissed: [], loading: false, refused, error: refused ? null : describeError(error) };
  }
  if (state.section === "glossary") hooks.rerender();
}

// One line per problem, for the save bar and under the list.
export function glossaryProblemLines() {
  const entries = state.draft?.settings.glossary || [];
  return glossaryProblems(entries).map((p) => {
    const vars = { row: p.row + 1, first: (p.first ?? 0) + 1, term: String(entries[p.row].term).trim(), chars: GLOSSARY_TERM_CHARS, max: GLOSSARY_MAX_VARIANTS };
    if (p.code === "duplicate") return t("gl.err_duplicate", vars);
    if (p.code === "too_long") return t("gl.err_too_long", vars);
    if (p.code === "too_many") return t("gl.err_too_many", vars);
    return t("gl.err_empty", vars);
  });
}

function entryRow(entry, index, entries, showProblems) {
  const term = textInput(entry.term, (v) => { entry.term = v; showProblems(); hooks.changed(); }, {
    "aria-label": t("gl.term_n", { n: index + 1 }),
    placeholder: t("gl.term"),
  });
  const variants = textInput(entry.variants.join(", "), (v) => { entry.variants = splitVariants(v); showProblems(); hooks.changed(); }, {
    "aria-label": t("gl.variants_n", { n: index + 1 }),
    placeholder: t("gl.variants_placeholder"),
  });
  const remove = iconBtn("x", t("gl.remove", { term: entry.term.trim() || t("gl.term_n", { n: index + 1 }) }), () => {
    entries.splice(index, 1);
    hooks.changed();
    hooks.rerender();
  });
  return h("div", { class: "glossary-row" }, term, variants, remove);
}

function pasteBox(entries) {
  const paste = state.glossaryPaste;
  const area = h("textarea", { rows: 6, value: paste.text, spellcheck: false, placeholder: t("gl.paste_placeholder"), "aria-label": t("gl.paste_label") });
  area.addEventListener("input", () => { paste.text = area.value; });
  const add = () => {
    const parsed = parseGlossaryText(paste.text);
    const result = mergeGlossary(entries, parsed.entries);
    entries.splice(0, entries.length, ...result.entries);
    if (!parsed.problems.length) state.glossaryPaste = null;
    else {
      // What was added leaves the box; the lines that need fixing stay, numbered as they now are.
      paste.text = paste.text.split(/\r?\n/).filter((_, i) => parsed.problems.some((p) => p.line === i + 1)).join("\n");
      paste.problems = parseGlossaryText(paste.text).problems;
    }
    if (result.added || result.updated) hooks.toast(t("gl.pasted", { added: result.added, updated: result.updated }), "good");
    hooks.changed();
    hooks.rerender();
  };
  const problems = (paste.problems || []).map((p) => h("div", {}, icon("alert"), " ", t(p.code === "too_long" ? "gl.paste_too_long" : "gl.paste_empty", { line: p.line, chars: GLOSSARY_TERM_CHARS })));
  return h(
    "div",
    { class: "paste-box" },
    h("p", { class: "field-hint" }, t("gl.paste_hint")),
    area,
    problems.length ? h("div", { class: "field-error", role: "status" }, h("div", {}, t("gl.paste_left"), problems)) : null,
    h("div", { class: "pair" }, btn(t("gl.paste_add"), add, { kind: "primary", iconName: "plus" }), btn(t("common.cancel"), () => { state.glossaryPaste = null; hooks.rerender(); }, { kind: "ghost" })),
  );
}

function suggestionsCard(settings) {
  const loaded = state.glossarySuggestions || { pending: [], dismissed: [], loading: true };
  const items = suggestionList(loaded, settings.glossary, settings.glossary_dismissed);
  const accept = (term) => { settings.glossary.push({ term, variants: [] }); hooks.changed(); hooks.rerender(); };
  const dismiss = (term) => { settings.glossary_dismissed.push(term); hooks.changed(); hooks.rerender(); };
  const restore = (term) => {
    settings.glossary_dismissed = settings.glossary_dismissed.filter((d) => fold(d) !== fold(term));
    hooks.changed();
    hooks.rerender();
  };
  let list = null;
  if (loaded.refused) list = null;
  else if (loaded.error) list = note("bad", "alert", t("gl.suggestions_failed", { error: loaded.error }));
  else if (loaded.loading && !items.length) list = h("p", { class: "field-hint" }, t("app.loading"));
  else if (!items.length) {
    // Some were offered and all are accepted or deleted by now: not «nothing yet».
    const handled = (loaded.pending || []).length > 0 || settings.glossary_dismissed.length > 0;
    list = h("p", { class: "field-hint" }, handled ? t("gl.suggestions_done") : t("gl.suggestions_none"));
  }
  else {
    list = h(
      "ul",
      { class: "suggestions" },
      items.map((s) =>
        h(
          "li",
          {},
          h("span", { class: "suggestion-term" }, s.term),
          h("span", { class: "field-hint" }, t("gl.in_calls", { count: s.calls })),
          h("span", { class: "suggestion-actions" }, btn(t("gl.accept"), () => accept(s.term), { iconName: "check" }), btn(t("gl.dismiss"), () => dismiss(s.term), { kind: "ghost" })),
        ),
      ),
    );
  }
  const dismissed = settings.glossary_dismissed;
  const dismissedFold = dismissed.length
    ? h(
        "details",
        { class: "help dismissed" },
        h("summary", {}, t("gl.dismissed", { count: dismissed.length })),
        h("ul", { class: "suggestions" }, dismissed.map((term) => h("li", {}, h("span", { class: "suggestion-term muted" }, term), h("span", { class: "suggestion-actions" }, btn(t("gl.restore"), () => restore(term), { kind: "ghost", iconName: "undo" }))))),
      )
    : null;
  return card({ title: t("gl.suggested"), description: t("gl.suggested_hint"), body: [list, dismissedFold] });
}

export function renderGlossary() {
  const { settings } = state.draft;
  if (!Array.isArray(settings.glossary)) settings.glossary = [];
  if (!Array.isArray(settings.glossary_dismissed)) settings.glossary_dismissed = [];
  const head = (actions) => panelHead(t("gl.title"), t("gl.sub"), actions);
  // Without refine the glossary does nothing: say so once instead of a page that seems to work.
  if (!settings.refine.enabled) {
    return [head(null), note("", "about", t("gl.off"), " ", h("a", { href: "#transcription" }, t("gl.off_link")))];
  }
  const entries = settings.glossary;
  const problemsBox = h("div", { class: "field-error", role: "status" });
  const showProblems = () => {
    const lines = glossaryProblemLines();
    problemsBox.replaceChildren(...lines.map((l) => h("div", {}, icon("alert"), " ", l)));
    problemsBox.hidden = lines.length === 0;
  };
  showProblems();
  const add = () => {
    entries.push({ term: "", variants: [] });
    hooks.changed();
    hooks.rerender();
    const inputs = document.querySelectorAll(".glossary-row input");
    inputs[inputs.length - 2]?.focus();
  };
  const openPaste = () => {
    state.glossaryPaste = state.glossaryPaste || { text: "", problems: [] };
    hooks.rerender();
    document.querySelector(".paste-box textarea")?.focus();
  };
  const actions = h("div", { class: "pair" }, btn(t("gl.paste"), openPaste, { iconName: "outputs", disabled: Boolean(state.glossaryPaste) }), btn(t("gl.add"), add, { iconName: "plus", kind: "primary" }));
  return [
    head(actions),
    card({
      title: t("gl.terms"),
      actions: entries.length ? chip(t("gl.count", { count: entries.length }), "outline") : null,
      body: [
        state.glossaryPaste ? pasteBox(entries) : null,
        entries.length
          ? [h("div", { class: "glossary-row glossary-head", "aria-hidden": "true" }, h("span", {}, t("gl.term")), h("span", {}, t("gl.variants")), h("span")), entries.map((e, i) => entryRow(e, i, entries, showProblems))]
          : state.glossaryPaste ? null : empty("glossary", t("gl.empty_title"), t("gl.empty"), btn(t("gl.add"), add, { iconName: "plus" })),
        problemsBox,
      ],
    }),
    suggestionsCard(settings),
    h("p", { class: "field-hint" }, icon("names"), " ", t("gl.automatic")),
  ];
}
