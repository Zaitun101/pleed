// The panels that edit settings: Recording, Transcription, Outputs, Names, Hooks (read-only).
// They change `state.draft` and call `hooks.changed()`; nothing is sent until the user saves.

import { has } from "./i18n.js";
import { icon } from "./icons.js";
import {
  addUnique,
  aliasProblems,
  chainCandidates,
  choicesWith,
  defaultFromSchema,
  dirProblem,
  engineOptionsDirty,
  enumFromSchema,
  extensionFor,
  formatSize,
  groupTypes,
  languageChoice,
  languageName,
  maskUrl,
  modelChoice,
  moveItem,
  OTHER,
  previewFilename,
  schemaProperty,
  SPOKEN_LANGUAGES,
  toggleType,
  uniqueChain,
} from "./logic.js";
import { hooks, state, t } from "./state.js";
import { runEngineTest } from "./panels.js";
import {
  btn,
  card,
  chip,
  command,
  empty,
  field,
  h,
  iconBtn,
  nextId,
  note,
  panelHead,
  richText,
  row,
  segmented,
  select,
  setError,
  textInput,
  toggle,
} from "./ui.js";

const PLATFORM_MARKS = { meet: "GM", telemost: "YT", discord: "DC", zoom: "ZM" };

const label = (prefix, value) => (has(state.lang, `${prefix}.${value}`) ? t(`${prefix}.${value}`) : value);

// ---- Recording ---------------------------------------------------------------------------------

function startModes(current) {
  return choicesWith(enumFromSchema(state.schema, "PlatformSettings", "start"), current);
}

export function renderRecording() {
  const { settings } = state.draft;
  const rec = settings.recording;
  const telemost = settings.platforms.telemost;
  const preview = h("p", { class: "field-hint", "aria-live": "polite" });
  const showRecorderName = (value) => {
    const prefix = settings.general.ui_language === "en" ? "Transcribing" : "Стенограмма";
    preview.textContent = t("rec.recorder_preview", { name: `${prefix} · ${value.trim() || "pleed"}` });
  };
  const recorderName = textInput(telemost?.recorder_name ?? "pleed", (value) => {
    telemost.recorder_name = value.trim() || "pleed";
    showRecorderName(value);
    hooks.changed();
  }, { maxlength: 24 });
  showRecorderName(recorderName.value);
  const platformRows = Object.entries(settings.platforms).map(([name, p]) => {
    const toggleId = nextId("platform");
    return h(
      "tr",
      {},
      h("td", {}, h("label", { class: "platform-name", for: toggleId }, h("span", { class: "platform-logo", "aria-hidden": "true" }, PLATFORM_MARKS[name] || name.slice(0, 2).toUpperCase()), label("platform", name))),
      h("td", {}, toggle(p.enabled, (v) => { p.enabled = v; hooks.changed(); hooks.rerender(); }, { id: toggleId })),
      h(
        "td",
        {},
        segmented(
          startModes(p.start).map((m) => [m, label("start", m)]),
          p.start,
          (v) => { p.start = v; hooks.changed(); },
          { label: t("rec.start_for", { platform: label("platform", name) }) },
        ),
      ),
    );
  });

  const retentionId = nextId("retention");
  const retention = h("input", { type: "number", id: retentionId, min: 0, step: 1, value: rec.retention_days, inputmode: "numeric" });
  const retentionField = h("div", { class: "field" }, h("div", { class: "row-control" }, retention, h("span", { class: "field-hint" }, t("rec.days"))), h("span", { class: "field-error", hidden: true }));
  retention.addEventListener("input", () => {
    const ok = retention.value !== "" && Number.isInteger(retention.valueAsNumber) && retention.valueAsNumber >= 0;
    if (ok) rec.retention_days = retention.valueAsNumber;
    setError(retentionField, ok ? "" : t("rec.retention_invalid"));
    state.invalid.retention = !ok;
    hooks.changed();
  });

  const excludeId = nextId("exclude");
  const exclude = h("textarea", { id: excludeId, rows: 4, value: (rec.exclude || []).join("\n"), spellcheck: false, placeholder: t("rec.exclude_placeholder") });
  const count = h("span", { class: "field-hint" });
  const showCount = () => { count.textContent = t("rec.exclude_count", { count: rec.exclude.length }); };
  exclude.addEventListener("input", () => {
    rec.exclude = exclude.value.split("\n").map((line) => line.trim()).filter(Boolean);
    showCount();
    hooks.changed();
  });
  showCount();

  return [
    panelHead(t("rec.title"), t("rec.sub")),
    card({
      title: t("rec.platforms"),
      description: t("rec.start_hint"),
      body: h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, t("rec.platform")), h("th", {}, t("rec.enabled")), h("th", {}, t("rec.start")))), h("tbody", {}, platformRows))),
    }),
    telemost && Object.hasOwn(telemost, "choose_recorder") ? card({
      title: t("rec.recorder_title"),
      rows: [
        row(t("rec.recorder_choose"), t("rec.recorder_hint"), toggle(telemost.choose_recorder, (value) => {
          telemost.choose_recorder = value;
          hooks.changed();
        }, { label: t("rec.recorder_choose") })),
      ],
      body: h("div", {}, field(t("rec.recorder_name"), recorderName), preview),
    }) : null,
    card({
      title: t("rec.audio"),
      rows: [
        row(t("rec.keep_audio"), t("rec.keep_audio_hint"), toggle(rec.keep_audio, (v) => { rec.keep_audio = v; hooks.changed(); }, { label: t("rec.keep_audio") })),
        row(t("rec.retention"), t("rec.retention_hint"), retentionField, { forId: retentionId }),
      ],
    }),
    card({
      title: t("rec.exclude"),
      description: t("rec.exclude_hint"),
      body: h("div", { class: "field" }, h("label", { class: "visually-hidden", for: excludeId }, t("rec.exclude")), exclude, count),
    }),
  ];
}

// ---- Transcription -------------------------------------------------------------------------------

function engineRow(name) {
  return state.engines.find((e) => e.name === name);
}

function resolvedName(entry) {
  if (entry !== "auto") return entry;
  const auto = state.engines.find((e) => e.auto);
  return auto ? auto.name : "auto";
}

function engineChips(entry) {
  const name = resolvedName(entry);
  const info = engineRow(name);
  if (!info) return [chip(t("tr.not_installed"), "bad", "x")];
  const chips = [
    info.available ? chip(t("tr.available"), "good", "check") : chip(t("tr.unavailable"), "bad", "x"),
    info.kind === "cloud" ? chip(t("tr.cloud", { provider: info.provider || info.name }), "warn", "cloud") : chip(t("tr.local"), "", "chip"),
  ];
  if (info.model_cached === true) chips.push(chip(t("tr.model_cached"), "outline"));
  if (info.model_cached === false) chips.push(chip(t("tr.model_missing"), "warn"));
  if (info.key_set === true) chips.push(chip(t("tr.key_set"), "outline", "key"));
  if (info.key_set === false) chips.push(chip(t("tr.key_missing"), "bad", "key"));
  return chips;
}

function setModel(name, value) {
  const options = state.draft.settings.transcription.options;
  const trimmed = (value || "").trim();
  if (trimmed) options[name] = { ...(options[name] || {}), model: trimmed };
  else if (options[name]) {
    delete options[name].model;
    if (Object.keys(options[name]).length === 0) delete options[name];
  }
  hooks.changed();
}

// The model of one engine: a select of its catalog («Default (…)», each model with its download size,
// «Other…» for any name, repo or folder), or a text field for engines without a catalog. Next to it,
// whether the chosen model is downloaded or how much the first run downloads.
function engineModelControl(name, info) {
  const id = nextId("model");
  const current = (state.draft.settings.transcription.options[name] || {}).model || "";
  const choice = modelChoice(info, current);
  const defaultText = t("tr.model_default_named", { name: choice.defaultLabel || t("tr.model_default") });
  const rerenderOnCommit = (input) => input.addEventListener("change", () => hooks.rerender());
  if (!choice.models.length) {
    const input = textInput(current, (v) => setModel(name, v), { id, placeholder: defaultText, class: "mono-input" });
    rerenderOnCommit(input);
    return h("div", { class: "model" }, h("label", { for: id }, t("tr.model")), input);
  }
  const showOther = Boolean(state.modelOther[name]) || choice.other;
  const size = (m) => formatSize(m.size_mb, state.lang);
  const options = [
    ["", defaultText],
    ...choice.models.map((m) => [m.value, `${m.label} · ${size(m)}`]),
    [OTHER, t("tr.model_other")],
  ];
  const picker = select(
    options,
    showOther ? OTHER : choice.selected,
    (value) => {
      state.modelOther[name] = value === OTHER;
      if (value !== OTHER) setModel(name, value);
      hooks.rerender();
      // Ids are new after a re-render: find the field by what it is.
      if (value === OTHER) document.querySelector(`[data-other="model:${CSS.escape(name)}"]`)?.focus();
    },
    { id },
  );
  const status = !showOther && choice.info
    ? h("span", { class: "field-hint model-status" }, choice.info.cached ? t("tr.model_downloaded") : t("tr.model_will_download", { size: size(choice.info) }))
    : null;
  let other = null;
  if (showOther) {
    other = textInput(choice.other ? current : "", (v) => setModel(name, v), {
      id: `${id}-other`,
      dataset: { other: `model:${name}` },
      class: "mono-input",
      placeholder: t("tr.model_other_placeholder"),
      "aria-label": t("tr.model_other_label"),
    });
    rerenderOnCommit(other);
  }
  return h("div", { class: "model" }, h("label", { for: id }, t("tr.model")), picker, status, other);
}

function testLine(name) {
  const test = state.engineTests[name];
  if (!test || test.busy || !test.result) return null;
  const r = test.result;
  if (r.ok) {
    return note("good", "check", t("tr.test_ok", { seconds: r.seconds, audio: r.audio_seconds }), " ", h("q", {}, r.text || t("tr.test_empty")));
  }
  const message = has(state.lang, `engerr.${r.error_code}`) ? t(`engerr.${r.error_code}`, { name }) : t("engerr.failed", { name });
  return note("bad", "alert", h("div", {}, message), r.error ? h("div", { class: "mono" }, r.error) : null, r.fix ? command(r.fix, t("common.copy"), copied) : null);
}

function copied(ok) {
  hooks.toast(ok ? t("common.copied") : t("common.copy_failed"), ok ? "good" : "bad");
}

// One engine of a chain. `chain` is read through get() and written through set() so the same editor
// serves the main chain and the per-platform ones.
function engineItem(entry, index, chain, set, { tests }) {
  const name = resolvedName(entry);
  const info = engineRow(name);
  const move = (to) => set(moveItem(chain, index, to), entry);
  const testing = state.engineTests[name]?.busy;
  // The test runs with the saved settings: an unsaved model change would be tested with the old one.
  const unsaved = engineOptionsDirty(state.baseline?.settings, state.draft.settings, name);
  const item = h(
    "li",
    { class: "engine", tabindex: 0, dataset: { name: entry }, "aria-label": t("tr.position", { name: entry, position: index + 1, total: chain.length }) },
    h("button", { type: "button", class: "grip", title: t("tr.drag"), "aria-label": t("tr.drag"), tabindex: -1 }, icon("grip")),
    h("span", { class: "engine-rank", "aria-hidden": "true" }, String(index + 1)),
    h(
      "div",
      { class: "engine-main" },
      h("div", { class: "engine-title" }, h("span", { class: "engine-name" }, entry), entry === "auto" ? h("span", { class: "field-hint" }, t("tr.auto_is", { name })) : null),
      h("div", { class: "chips" }, engineChips(entry)),
    ),
    h(
      "div",
      { class: "engine-actions" },
      tests && info
        ? btn(t("tr.test"), () => runEngineTest(name), {
            iconName: "play",
            busy: testing,
            kind: "ghost",
            disabled: !info.available || unsaved,
            title: !info.available ? t("tr.test_unavailable") : unsaved ? t("tr.test_save_first") : null,
          })
        : null,
      iconBtn("up", t("common.up"), () => move(index - 1), { disabled: index === 0 }),
      iconBtn("down", t("common.down"), () => move(index + 1), { disabled: index === chain.length - 1 }),
      iconBtn("trash", t("common.remove"), () => set(chain.filter((_, i) => i !== index))),
    ),
  );
  const extra = [];
  if (info && !info.available && info.install_command) {
    extra.push(h("div", { class: "field-hint" }, t("tr.install_hint")), command(info.install_command, t("common.copy"), copied));
  } else if (info && !info.available && info.reason && info.key_set !== false) {
    extra.push(h("div", { class: "field-hint" }, info.reason));
  }
  if (info) for (const code of info.notes || []) extra.push(h("div", { class: "field-hint" }, t(`tr.note.${code}`)));
  if (info && info.key_set === false) extra.push(h("div", { class: "field-hint" }, t("tr.key_hint")), command(`pleed engines key ${info.name}`, t("common.copy"), copied));
  if (tests && info) {
    extra.push(engineModelControl(name, info));
    if (unsaved && info.available) extra.push(h("div", { class: "field-hint" }, t("tr.test_save_first")));
    const line = testLine(name);
    if (line) extra.push(h("div", { class: "engine-result" }, line));
  }
  if (extra.length) item.append(h("div", { class: "engine-extra" }, extra));
  item.addEventListener("keydown", (event) => {
    if (event.target !== item || !event.altKey) return;
    if (event.key === "ArrowUp" && index > 0) { event.preventDefault(); move(index - 1); }
    if (event.key === "ArrowDown" && index < chain.length - 1) { event.preventDefault(); move(index + 1); }
  });
  return item;
}

// Pointer drag on the grip: the item follows the pointer, a line shows where it lands.
function enableDrag(list, chain, set) {
  list.addEventListener("pointerdown", (event) => {
    const grip = event.target.closest(".grip");
    if (!grip || event.button !== 0) return;
    const item = grip.closest(".engine");
    const items = [...list.children];
    const from = items.indexOf(item);
    let to = from;
    const startY = event.clientY;
    event.preventDefault();
    grip.setPointerCapture(event.pointerId);
    item.classList.add("dragging");
    const onMove = (e) => {
      item.style.transform = `translateY(${e.clientY - startY}px)`;
      to = from;
      items.forEach((other, i) => {
        other.classList.remove("drop-before", "drop-after");
        if (other === item) return;
        const box = other.getBoundingClientRect();
        if (i < from && e.clientY < box.top + box.height / 2) to = Math.min(to, i);
        if (i > from && e.clientY > box.top + box.height / 2) to = Math.max(to, i);
      });
      if (to !== from) items[to].classList.add(to < from ? "drop-before" : "drop-after");
    };
    const onUp = () => {
      grip.removeEventListener("pointermove", onMove);
      grip.removeEventListener("pointerup", onUp);
      grip.removeEventListener("pointercancel", onUp);
      item.style.transform = "";
      item.classList.remove("dragging");
      items.forEach((other) => other.classList.remove("drop-before", "drop-after"));
      if (to !== from) set(moveItem(chain, from, to), chain[from]);
    };
    grip.addEventListener("pointermove", onMove);
    grip.addEventListener("pointerup", onUp);
    grip.addEventListener("pointercancel", onUp);
  });
}

// The chain editor. set(newChain, focusName?) stores the chain and re-renders, keeping focus on the
// moved engine so keyboard reordering can continue.
function chainEditor(chain, store, { tests = false, emptyText } = {}) {
  const set = (next, focusName) => {
    store(uniqueChain(next));
    hooks.changed();
    hooks.rerender();
    if (focusName) {
      const moved = document.querySelector(`.chain[data-chain="${CSS.escape(listId)}"] .engine[data-name="${CSS.escape(focusName)}"]`);
      if (moved) {
        moved.focus();
        const position = uniqueChain(next).indexOf(focusName) + 1;
        hooks.announce(t("tr.moved", { name: focusName, position }));
      }
    }
  };
  const listId = store.id;
  const list = h("ol", { class: "chain", dataset: { chain: listId } }, chain.map((entry, i) => engineItem(entry, i, chain, set, { tests })));
  enableDrag(list, chain, set);
  const candidates = chainCandidates(chain, state.engines.map((e) => e.name));
  const pickId = nextId("add-engine");
  let picked = candidates[0] || "";
  const adder = candidates.length
    ? h(
        "div",
        { class: "adder" },
        h("label", { class: "visually-hidden", for: pickId }, t("tr.add_engine")),
        select(candidates.map((n) => [n, n === "auto" ? t("tr.auto_option") : n]), picked, (v) => { picked = v; }, { id: pickId }),
        btn(t("tr.add"), () => picked && set(addUnique(chain, picked)), { iconName: "plus" }),
      )
    : null;
  return h(
    "div",
    { class: "chain-wrap" },
    chain.length ? list : note("", "about", emptyText || t("tr.empty_chain")),
    adder,
    h("p", { class: "field-hint" }, t("tr.reorder_hint")),
  );
}

export function renderTranscription() {
  const { settings } = state.draft;
  const tr = settings.transcription;
  if (!Array.isArray(tr.engines)) tr.engines = [];
  const mainStore = (next) => { tr.engines = next; };
  mainStore.id = "main";

  const platformRows = Object.entries(settings.platforms).map(([name, p]) => {
    const own = Array.isArray(p.engines) && p.engines.length > 0;
    const store = (next) => { p.engines = next.length ? next : null; };
    store.id = `platform-${name}`;
    return h(
      "div",
      { class: "row stack" },
      h(
        "div",
        { class: "row-control" },
        h("div", { class: "row-text" }, h("div", { class: "row-label" }, label("platform", name)), h("div", { class: "row-desc" }, own ? t("tr.own_chain_on") : t("tr.own_chain_off"))),
        toggle(own, (v) => { p.engines = v ? [...(tr.engines.length ? tr.engines : ["auto"])] : null; hooks.changed(); hooks.rerender(); }, { label: t("tr.own_chain_for", { platform: label("platform", name) }) }),
      ),
      own ? chainEditor(p.engines, store) : null,
    );
  });

  return [
    panelHead(t("tr.title"), t("tr.sub")),
    card({ title: t("tr.chain"), description: t("tr.chain_hint"), body: chainEditor(tr.engines, mainStore, { tests: true }) }),
    card({
      title: t("tr.language"),
      body: languageField(settings.general),
    }),
    card({ title: t("tr.per_platform"), description: t("tr.per_platform_hint"), rows: platformRows }),
  ];
}

// Spoken language: «Detect in each call», the common languages named in the page language, or
// «Other code…» with a field for any ISO code. The card title names the field, so its label is for
// screen readers only.
function languageField(general) {
  const choice = languageChoice(general.language);
  const showOther = state.languageOther || choice.other;
  const id = nextId("language");
  const picker = select(
    [["auto", t("tr.lang_auto")], ...SPOKEN_LANGUAGES.map((code) => [code, `${languageName(code, state.lang)} · ${code}`]), [OTHER, t("tr.lang_other")]],
    showOther ? OTHER : choice.selected,
    (value) => {
      state.languageOther = value === OTHER;
      if (value !== OTHER) {
        general.language = value;
        hooks.changed();
      }
      hooks.rerender();
      if (value === OTHER) document.querySelector('[data-other="language"]')?.focus();
    },
    { id },
  );
  const other = showOther
    ? textInput(choice.other ? general.language : "", (v) => { general.language = v.trim() || "auto"; hooks.changed(); }, {
        id: `${id}-other`,
        dataset: { other: "language" },
        class: "mono-input",
        placeholder: "eo",
        "aria-label": t("tr.lang_other_label"),
      })
    : null;
  return field(t("tr.language"), h("div", { class: "pair" }, picker, other), { hint: t("tr.language_hint"), hideLabel: true });
}

// ---- Outputs ------------------------------------------------------------------------------------

function outputTypes() {
  return enumFromSchema(state.schema, "OutputSettings", "type");
}

function sample() {
  const now = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  return {
    date: `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`,
    time: `${pad(now.getHours())}${pad(now.getMinutes())}`,
    platform: "meet",
    title: t("out.sample_title"),
    code: "abc-defg-hij",
    session: "meet-20261204T103000-abcd",
  };
}

export function outputProblems() {
  const placeholders = schemaProperty(state.schema, "OutputSettings", "filename").placeholders;
  const found = [];
  state.draft.groups.forEach((group, i) => {
    const n = i + 1;
    const dir = dirProblem(group.dir);
    if (dir) found.push(t(`out.err_dir_${dir}`, { n }));
    if (previewFilename(group.filename, sample(), placeholders, "md").error) found.push(t("out.err_placeholder_short", { n }));
    if (group.entries.length === 0) found.push(t("out.err_no_format", { n }));
  });
  return found;
}

function destinationCard(group, index) {
  const groups = state.draft.groups;
  const placeholders = schemaProperty(state.schema, "OutputSettings", "filename").placeholders || [];
  const types = outputTypes();

  const dirInput = textInput(group.dir, (v) => { group.dir = v; validateDir(); hooks.changed(); }, { class: "mono-input", placeholder: "~/pleed/transcripts" });
  const dirField = field(t("out.dir"), dirInput, { hint: t("out.dir_hint") });
  const validateDir = () => {
    const problem = dirProblem(group.dir);
    setError(dirField, problem ? t(`out.dir_${problem}`) : "");
  };
  validateDir();

  const preview = h("div", { class: "field-hint", "aria-live": "polite" });
  const nameInput = textInput(group.filename, (v) => { group.filename = v; showPreview(); hooks.changed(); }, { class: "mono-input" });
  const nameField = field(t("out.filename"), nameInput);
  const showPreview = () => {
    const checked = groupTypes(group);
    const result = previewFilename(group.filename, sample(), placeholders, extensionFor(checked[0] || "markdown"));
    setError(nameField, result.error ? t("out.err_placeholder", { name: result.placeholder, list: placeholders.map((p) => `{${p}}`).join(" ") }) : "");
    preview.replaceChildren(...(result.error ? [] : [t("out.preview"), " ", h("code", {}, result.name)]));
  };
  const insert = (placeholder) => {
    const at = nameInput.selectionStart ?? nameInput.value.length;
    nameInput.value = `${nameInput.value.slice(0, at)}{${placeholder}}${nameInput.value.slice(nameInput.selectionEnd ?? at)}`;
    nameInput.dispatchEvent(new Event("input"));
    nameInput.focus();
  };
  nameField.insertBefore(preview, nameField.querySelector(".field-error"));
  nameField.insertBefore(
    h("div", { class: "chips" }, h("span", { class: "field-hint" }, t("out.placeholders")), placeholders.map((p) => h("button", { type: "button", class: "chip outline", onclick: () => insert(p), title: t(`ph.${p}`) }, `{${p}}`))),
    preview,
  );
  showPreview();

  const formatChecks = h(
    "div",
    { class: "checks", role: "group", "aria-label": t("out.formats") },
    choicesWith(types, undefined)
      .concat(groupTypes(group).filter((x) => !types.includes(x)))
      .map((type) => {
        const input = h("input", { type: "checkbox", checked: groupTypes(group).includes(type) });
        input.addEventListener("change", () => {
          groups[index] = toggleType(group, type, input.checked);
          hooks.changed();
          hooks.rerender();
        });
        return h("label", { class: "check-pill" }, input, h("span", {}, icon("check"), label("fmt", type), h("span", { class: "field-hint" }, ` .${extensionFor(type)}`)));
      }),
  );

  const markdown = group.entries.find((e) => e.type === "markdown");
  const templateField = markdown
    ? field(
        t("out.template"),
        textInput(markdown.template || "", (v) => {
          if (v.trim()) markdown.template = v.trim();
          else delete markdown.template;
          hooks.changed();
        }, { class: "mono-input", placeholder: t("out.template_placeholder") }),
        { hint: t("out.template_hint") },
      )
    : null;

  return card({
    title: groups.length > 1 ? t("out.destination_n", { n: index + 1 }) : t("out.destination"),
    actions: iconBtn("trash", t("out.remove"), () => { groups.splice(index, 1); hooks.changed(); hooks.rerender(); }),
    body: [
      dirField,
      nameField,
      h("div", { class: "field" }, h("span", { class: "field-label" }, t("out.formats")), formatChecks, group.entries.length === 0 ? h("span", { class: "field-error" }, icon("alert"), t("out.no_format")) : null),
      templateField,
    ],
  });
}

export function renderOutputs() {
  const groups = state.draft.groups;
  const add = () => {
    const last = groups[groups.length - 1];
    groups.push({
      dir: last ? last.dir : "",
      filename: defaultFromSchema(state.schema, "OutputSettings", "filename") ?? "",
      entries: [{ type: outputTypes()[0] ?? "markdown", dir: last ? last.dir : "", filename: "" }],
    });
    hooks.changed();
    hooks.rerender();
  };
  return [
    panelHead(t("out.title"), t("out.sub"), groups.length ? btn(t("out.add"), add, { iconName: "plus" }) : null),
    groups.length
      ? groups.map((g, i) => destinationCard(g, i))
      : card({ body: empty("outputs", t("out.none_title"), t("out.none"), btn(t("out.add"), add, { kind: "primary", iconName: "plus" })) }),
  ];
}

// ---- Names ----------------------------------------------------------------------------------------

export function aliasProblemLines() {
  return aliasProblems(state.draft.aliasRows).map((p) => {
    const rowNo = p.index + 1;
    if (p.kind === "duplicate") return t("names.err_duplicate", { name: p.name.trim(), row: rowNo, first: p.of + 1 });
    return t(p.kind === "empty_from" ? "names.err_empty_from" : "names.err_empty_to", { row: rowNo });
  });
}

export function renderNames() {
  const { settings, aliasRows } = state.draft;
  const problemsBox = h("div", { class: "field-error", role: "status" });
  const showProblems = () => {
    const lines = aliasProblemLines();
    problemsBox.replaceChildren(...lines.map((l) => h("div", {}, icon("alert"), " ", l)));
    problemsBox.hidden = lines.length === 0;
  };
  const rows = aliasRows.map((r, index) =>
    h(
      "div",
      { class: "alias-row" },
      textInput(r.from, (v) => { r.from = v; showProblems(); hooks.changed(); }, { "aria-label": t("names.from_n", { n: index + 1 }), placeholder: t("names.from") }),
      h("span", { class: "arrow", "aria-hidden": "true" }, "→"),
      textInput(r.to, (v) => { r.to = v; showProblems(); hooks.changed(); }, { "aria-label": t("names.to_n", { n: index + 1 }), placeholder: t("names.to") }),
      iconBtn("trash", t("common.remove"), () => { aliasRows.splice(index, 1); hooks.changed(); hooks.rerender(); }),
    ),
  );
  showProblems();
  const add = () => {
    aliasRows.push({ from: "", to: "" });
    hooks.changed();
    hooks.rerender();
    const inputs = document.querySelectorAll(".alias-row input");
    inputs[inputs.length - 2]?.focus();
  };
  return [
    panelHead(t("names.title"), t("names.sub")),
    card({
      title: t("names.own"),
      body: field(t("names.own"), textInput(settings.general.own_name, (v) => { settings.general.own_name = v; hooks.changed(); }, { placeholder: t("names.own_placeholder") }), { hint: t("names.own_hint") }),
    }),
    card({
      title: t("names.aliases"),
      description: t("names.aliases_hint"),
      body: [
        rows.length ? rows : h("p", { class: "field-hint" }, t("names.none")),
        problemsBox,
        btn(t("names.add"), add, { iconName: "plus" }),
        h("p", { class: "field-hint" }, t("names.never_voice")),
      ],
    }),
  ];
}

// ---- Hooks (read-only) --------------------------------------------------------------------------

export function renderHooks() {
  const hooksCfg = state.hooks || {};
  const value = (v) => h("div", { class: `v${v ? " mono" : " unset"}` }, v || t("common.none"));
  const pair = (k, v) => [h("div", { class: "k" }, k), value(v)];
  const runCommand = Array.isArray(hooksCfg.run_command) ? hooksCfg.run_command.join(" ") : hooksCfg.run_command;
  const configPath = state.configPath || "config.toml";
  return [
    panelHead(t("hooks.title"), t("hooks.sub")),
    note("", "lock", ...richText(t("hooks.readonly", { path: configPath }))),
    card({
      title: t("hooks.run_command"),
      description: t("hooks.run_desc"),
      body: h("div", { class: "kv" }, pair(t("hooks.command"), runCommand), pair(t("hooks.run_timeout"), runCommand ? t("hooks.seconds", { count: hooksCfg.run_timeout_s }) : null)),
    }),
    card({
      title: t("hooks.webhook"),
      description: t("hooks.webhook_desc"),
      body: h(
        "div",
        { class: "kv" },
        pair(t("hooks.webhook_url"), hooksCfg.webhook_url ? maskUrl(hooksCfg.webhook_url) || t("hooks.webhook_hidden") : null),
        // Header names only: a value may be a plain secret (or a keychain reference).
        pair(t("hooks.webhook_headers"), Object.keys(hooksCfg.webhook_headers || {}).join(", ")),
      ),
    }),
    card({ title: t("hooks.check"), body: command("pleed hooks test", t("common.copy"), copied) }),
  ];
}
