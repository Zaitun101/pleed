// DOM building blocks of the settings page. Everything that other people control (session titles,
// participant names, calendar events, error texts) reaches the page through text nodes only: nothing
// here builds HTML from strings.

import { icon } from "./page-icons.js";

// Properties that are read-only on the element and can only be set as attributes.
const ATTRIBUTE_ONLY = new Set(["list", "form"]);
let uid = 0;

export const nextId = (prefix = "f") => `${prefix}-${++uid}`;

// h("div", {class: "x", onclick: fn, value: "v"}, "text", childNode, ...) -> element.
export function h(tag, props = {}, ...children) {
  const el = document.createElement(tag);
  for (const [name, value] of Object.entries(props || {})) {
    if (value === undefined || value === null) continue;
    if (name === "class") el.className = value;
    else if (name === "dataset") Object.assign(el.dataset, value);
    else if (name.startsWith("on") && typeof value === "function") el.addEventListener(name.slice(2), value);
    else if (name in el && !ATTRIBUTE_ONLY.has(name) && !name.startsWith("aria-")) el[name] = value;
    else if (value !== false) el.setAttribute(name, value === true ? "" : value);
  }
  append(el, children);
  return el;
}

function append(el, children) {
  for (const child of children.flat(Infinity)) {
    if (child === undefined || child === null || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
}

export function btn(label, onclick, { kind = "", iconName, disabled = false, title, busy = false, type = "button" } = {}) {
  const classes = ["btn", kind ? `btn-${kind}` : "", busy ? "busy" : ""].filter(Boolean).join(" ");
  return h(
    "button",
    { type, class: classes, onclick, disabled: disabled || busy, title, "aria-busy": busy ? "true" : null },
    iconName ? icon(busy ? "spinner" : iconName) : null,
    label,
  );
}

// An icon-only button; `label` is its accessible name and tooltip.
export function iconBtn(name, label, onclick, { disabled = false, kind = "ghost" } = {}) {
  return h(
    "button",
    { type: "button", class: `btn btn-icon btn-${kind}`, onclick, disabled, title: label, "aria-label": label },
    icon(name),
  );
}

export function chip(text, kind = "", iconName) {
  return h("span", { class: `chip ${kind}`.trim() }, iconName ? icon(iconName) : null, text);
}

// A switch (a checkbox underneath). `label` names it for screen readers when no visible label points at it.
export function toggle(checked, onchange, { label, id, disabled = false } = {}) {
  const input = h("input", { type: "checkbox", role: "switch", checked: Boolean(checked), id, disabled, "aria-label": label });
  input.addEventListener("change", () => onchange(input.checked));
  return h("span", { class: "switch" }, input, h("span", { class: "track", "aria-hidden": "true" }));
}

// Radio buttons in one pill: options = [[value, label, iconName?], ...].
export function segmented(options, value, onchange, { label, name = nextId("seg"), iconsOnly = false } = {}) {
  const group = h("div", { class: `segmented${iconsOnly ? " segmented-icons" : ""}`, role: "radiogroup", "aria-label": label });
  for (const [optionValue, optionLabel, iconName] of options) {
    const input = h("input", { type: "radio", name, value: optionValue, checked: optionValue === value, "aria-label": iconsOnly ? optionLabel : null });
    input.addEventListener("change", () => input.checked && onchange(optionValue));
    group.append(
      h("label", { title: iconsOnly ? optionLabel : null }, input, h("span", {}, iconName ? icon(iconName) : null, iconsOnly ? null : optionLabel)),
    );
  }
  return group;
}

export function select(options, value, onchange, props = {}) {
  const el = h("select", props, options.map(([val, label]) => h("option", { value: val, selected: val === value }, label)));
  el.addEventListener("change", () => onchange(el.value));
  return h("span", { class: "select-wrap" }, el);
}

export function textInput(value, oninput, props = {}) {
  const input = h("input", { type: "text", value: value ?? "", spellcheck: false, autocomplete: "off", ...props });
  input.addEventListener("input", () => oninput(input.value, input));
  return input;
}

// A labelled field: label above, control, hint and an error line below (the error is filled by
// `setError`, which also marks the control invalid for screen readers).
export function field(label, control, { hint, id, hideLabel = false } = {}) {
  const inputEl = control.matches?.("input, select, textarea") ? control : control.querySelector?.("input, select, textarea");
  const controlId = id || inputEl?.id || nextId();
  if (inputEl && !inputEl.id) inputEl.id = controlId;
  const hintEl = hint ? h("span", { class: "field-hint", id: `${controlId}-hint` }, hint) : null;
  const errorEl = h("span", { class: "field-error", id: `${controlId}-error`, hidden: true });
  if (inputEl) inputEl.setAttribute("aria-describedby", [hintEl && hintEl.id, errorEl.id].filter(Boolean).join(" "));
  return h("div", { class: "field" }, h("label", { class: hideLabel ? "visually-hidden" : "field-label", for: controlId }, label), control, hintEl, errorEl);
}

export function setError(fieldEl, message) {
  const errorEl = fieldEl.querySelector(".field-error");
  const inputEl = fieldEl.querySelector("input, select, textarea");
  errorEl.replaceChildren(...(message ? [icon("alert"), message] : []));
  errorEl.hidden = !message;
  if (inputEl) inputEl.setAttribute("aria-invalid", message ? "true" : "false");
}

// A settings row: label and description on the left, the control on the right.
export function row(label, description, control, { forId, stack = false } = {}) {
  return h(
    "div",
    { class: `row${stack ? " stack" : ""}` },
    h("div", { class: "row-text" }, forId ? h("label", { class: "row-label", for: forId }, label) : h("div", { class: "row-label" }, label), description ? h("div", { class: "row-desc" }, description) : null),
    h("div", { class: "row-control" }, control),
  );
}

export function card({ title, description, actions, body, rows, className = "" } = {}) {
  return h(
    "div",
    { class: `card ${className}`.trim() },
    title ? h("div", { class: "card-head" }, h("h2", {}, title), actions ? h("div", { class: "card-actions" }, actions) : null) : null,
    description ? h("p", { class: "card-desc" }, description) : null,
    rows || null,
    body ? h("div", { class: "card-body" }, body) : null,
  );
}

export function panelHead(title, subtitle, actions) {
  return h(
    "header",
    { class: "panel-head" },
    h("div", { class: "panel-head-row" }, h("div", {}, h("h1", {}, title), subtitle ? h("p", { class: "panel-sub" }, subtitle) : null), actions || null),
  );
}

export function note(kind, iconName, ...content) {
  return h("div", { class: `note ${kind}`.trim() }, icon(iconName), h("div", {}, ...content));
}

export function empty(iconName, title, text, action) {
  return h("div", { class: "empty" }, h("span", { class: "empty-icon" }, icon(iconName)), h("h3", {}, title), h("p", {}, text), action || null);
}

// A shell command shown with a copy button.
export function command(text, copyLabel, onCopied) {
  return h("div", { class: "cmd" }, h("code", {}, text), iconBtn("copy", copyLabel, () => copyText(text).then(onCopied)));
}

export async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

// One side of a word diff (logic.js `wordDiff`): the words both texts share and this side's own ones,
// a run of changed words marked as one <del> ("before") or <ins> ("after").
export function diffSide(parts, side) {
  const own = side === "before" ? "del" : "ins";
  const runs = [];
  for (const p of parts) {
    if (p.kind !== "same" && p.kind !== own) continue;
    const last = runs[runs.length - 1];
    const gap = runs.length && p.space ? " " : "";
    if (last && last.kind === p.kind) last.text += gap + p.text;
    else runs.push({ kind: p.kind, gap, text: p.text });
  }
  return runs.map((r) => [r.gap || null, r.kind === "same" ? r.text : h(own, { class: `mark-${own}` }, r.text)]);
}

// Inline-code segments in a translated string: "Run `pleed pair`" -> text + <code>.
export function richText(text) {
  return String(text)
    .split(/(`[^`]+`)/)
    .filter(Boolean)
    .map((part) => (part.startsWith("`") && part.endsWith("`") ? h("code", {}, part.slice(1, -1)) : part));
}
