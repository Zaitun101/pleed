// Icons only the settings page uses, on top of the shared set in icons.js. Kept apart because the
// extension bundles icons.js: any change there changes the extension's build id, and `pleed doctor`
// would then ask every browser to reload an extension that did not change.

import { icon as sharedIcon } from "./icons.js";

const SVG = "http://www.w3.org/2000/svg";

// name -> list of [element, attributes], on the same 24x24 grid as icons.js
const PAGE_ICONS = {
  glossary: [
    ["path", { d: "M5 4.5A1.5 1.5 0 0 1 6.5 3H19v15H6.5A1.5 1.5 0 0 0 5 19.5z" }],
    ["path", { d: "M5 19.5A1.5 1.5 0 0 0 6.5 21H19v-3" }],
    ["path", { d: "M9 7.5h6" }],
    ["path", { d: "M9 11h4" }],
  ],
  sparkle: [
    ["path", { d: "M12 3.5l1.9 5.1 5.1 1.9-5.1 1.9-1.9 5.1-1.9-5.1-5.1-1.9 5.1-1.9z" }],
    ["path", { d: "M18.5 15.5l.7 1.8 1.8.7-1.8.7-.7 1.8-.7-1.8-1.8-.7 1.8-.7z" }],
  ],
  undo: [
    ["path", { d: "M9 14l-4.5-4.5L9 5" }],
    ["path", { d: "M4.5 9.5H14a5.5 5.5 0 0 1 0 11h-3" }],
  ],
};

// Same element and attributes as the shared icons (an unknown name there gives the bare <svg>), with
// this page's shapes inside.
export function icon(name, extraClass = "") {
  const shapes = PAGE_ICONS[name];
  if (!shapes) return sharedIcon(name, extraClass);
  const svg = sharedIcon("", extraClass);
  for (const [tag, attrs] of shapes) {
    const el = document.createElementNS(SVG, tag);
    for (const [key, value] of Object.entries(attrs)) el.setAttribute(key, String(value));
    svg.append(el);
  }
  return svg;
}
