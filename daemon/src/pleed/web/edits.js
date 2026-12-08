// «What was corrected»: the lines the AI refine changed in one call, each as what the main engine heard
// and what the transcript says now, changed words marked; glossary terms it put in are named. From here
// the refinement can be taken back («Undo AI») or run again («Improve again»).

import { api, describeError } from "./api.js";
import { editsActions, formatDuration, sessionTitle, wordDiff } from "./logic.js";
import { state, t } from "./state.js";
import { btn, chip, diffSide, empty, h, iconBtn, note } from "./ui.js";

const KIND_CHIP = { added: "ses.edit_added", removed: "ses.edit_removed" };

function diffLine(parts, side) {
  const words = diffSide(parts, side);
  return words.length ? words : h("span", { class: "edit-empty" }, t("ses.edit_nothing"));
}

function editItem(item) {
  const parts = wordDiff(item.before, item.after);
  return h(
    "li",
    { class: "edit" },
    h(
      "div",
      { class: "edit-head" },
      h("span", { class: "edit-speaker" }, item.speaker || "—"),
      h("span", { class: "edit-time" }, formatDuration(item.start_ms)),
      KIND_CHIP[item.kind] ? chip(t(KIND_CHIP[item.kind]), "outline") : null,
      (item.terms || []).map((term) => chip(t("ses.edit_term", { term }), "accent", "glossary")),
    ),
    h("div", { class: "edit-line before" }, h("span", { class: "edit-label" }, t("ses.edit_before")), h("span", { class: "edit-text" }, diffLine(parts, "before"))),
    h("div", { class: "edit-line after" }, h("span", { class: "edit-label" }, t("ses.edit_after")), h("span", { class: "edit-text" }, diffLine(parts, "after"))),
  );
}

function summary(data) {
  const who = [data.provider, data.model].filter(Boolean).join(" · ");
  const count = t("ses.edits_count", { count: data.items.length });
  return [who, count, data.status === "partial" && data.reason ? t("ses.edits_partial", { reason: data.reason }) : null].filter(Boolean).join(" · ");
}

// `refineSession(session, mode)` runs «Undo AI» / «Improve again» (panels.js) and refreshes the list;
// `refineOn` says whether refine is on in the saved settings («Improve again» only then).
export async function openEdits(session, refineSession, refineOn) {
  const dialog = document.getElementById("edits");
  const title = sessionTitle(session) || t("ses.untitled");
  let busy = false;
  const close = () => dialog.close();

  const paint = (content, actions = []) => {
    dialog.replaceChildren(
      h(
        "div",
        { class: "dialog-body" },
        h(
          "div",
          { class: "dialog-head" },
          h("div", {}, h("h2", { class: "dialog-title", id: "edits-title" }, t("ses.edits_title")), h("p", { class: "dialog-sub" }, title)),
          iconBtn("x", t("common.close"), close),
        ),
        h("div", { class: "edits-content" }, content),
        h("div", { class: "dialog-actions" }, actions, btn(t("common.close"), close, { kind: "primary" })),
      ),
    );
  };

  const act = async (mode) => {
    if (busy) return;
    busy = true;
    paintData(); // the buttons show they are working
    const ok = await refineSession(session, mode);
    busy = false;
    if (ok) close();
    else paintData();
  };

  let data = null;
  const paintData = () => {
    if (!data.items.length) {
      paint(empty("sparkle", t("ses.edits_none_title"), data.status === "reverted" ? t("ses.edits_reverted") : t("ses.edits_none")), actionButtons());
      return;
    }
    paint(
      [
        h("p", { class: "edits-summary" }, summary(data)),
        h("p", { class: "field-hint edits-legend" }, t("ses.edits_legend")),
        h("ol", { class: "edits" }, data.items.map(editItem)),
      ],
      actionButtons(),
    );
  };
  // «Undo AI» while the refinement is in the transcript; «Improve again» once it was taken back.
  const actionButtons = () =>
    editsActions(data.status, session.refinable, refineOn).map((action) =>
      action === "revert"
        ? btn(t("ses.revert"), () => act("revert"), { iconName: "undo", busy, kind: "ghost" })
        : btn(t("ses.refine_again"), () => act("refine"), { iconName: "refresh", busy, kind: "ghost" }),
    );

  paint(h("div", { class: "edits-loading" }, h("div", { class: "sk sk-line" }), h("div", { class: "sk sk-line" }), h("div", { class: "sk sk-line" })));
  if (!dialog.open) dialog.showModal();
  try {
    data = await api(`/v1/sessions/${encodeURIComponent(session.id)}/edits`);
  } catch (error) {
    if (dialog.open) paint(note("bad", "alert", t("ses.edits_failed", { error: describeError(error) })));
    return;
  }
  if (dialog.open) paintData();
}

// The dialog is built only when opened: nothing of a call's text stays in the page after it closes.
export function installEditsDialog() {
  const dialog = document.getElementById("edits");
  dialog.addEventListener("close", () => dialog.replaceChildren());
  // A click on the backdrop (outside the body) closes it, like Escape.
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) dialog.close();
  });
}
