// Inline SVG icons, built as DOM nodes (no markup strings, nothing fetched). 24x24 grid, stroked with
// currentColor, so an icon takes the colour and size of the text around it.

const SVG = "http://www.w3.org/2000/svg";

// name -> list of [element, attributes]
const ICONS = {
  logo: [
    ["rect", { x: 2.5, y: 2.5, width: 19, height: 19, rx: 5.5 }],
    ["line", { x1: 7.5, y1: 10, x2: 7.5, y2: 14 }],
    ["line", { x1: 10.5, y1: 7.5, x2: 10.5, y2: 16.5 }],
    ["line", { x1: 13.5, y1: 9, x2: 13.5, y2: 15 }],
    ["line", { x1: 16.5, y1: 11, x2: 16.5, y2: 13 }],
  ],
  recording: [
    ["circle", { cx: 12, cy: 12, r: 9 }],
    ["circle", { cx: 12, cy: 12, r: 3.5, fill: "currentColor" }],
  ],
  mic: [
    ["rect", { x: 9, y: 3, width: 6, height: 11, rx: 3 }],
    ["path", { d: "M5.5 11.5a6.5 6.5 0 0 0 13 0" }],
    ["path", { d: "M12 18v3" }],
  ],
  transcription: [
    ["path", { d: "M4 6h10" }],
    ["path", { d: "M4 10h16" }],
    ["path", { d: "M4 14h7" }],
    ["path", { d: "M15 14v6" }],
    ["path", { d: "M18 12v10" }],
    ["path", { d: "M21 15v4" }],
  ],
  outputs: [
    ["path", { d: "M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z" }],
    ["path", { d: "M14 3v5h5" }],
    ["path", { d: "M9 13h6" }],
    ["path", { d: "M9 17h4" }],
  ],
  calendar: [
    ["rect", { x: 3.5, y: 5, width: 17, height: 15.5, rx: 2.5 }],
    ["path", { d: "M3.5 10h17" }],
    ["path", { d: "M8 3v4" }],
    ["path", { d: "M16 3v4" }],
  ],
  names: [
    ["circle", { cx: 9, cy: 8, r: 3.5 }],
    ["path", { d: "M2.5 20c.8-3.5 3.4-5.5 6.5-5.5s5.7 2 6.5 5.5" }],
    ["path", { d: "M16 4.8a3.5 3.5 0 0 1 0 6.4" }],
    ["path", { d: "M18.5 14.8c1.5.8 2.6 2.6 3 5.2" }],
  ],
  hooks: [
    ["path", { d: "M10 14a4 4 0 0 0 5.66 0l3-3a4 4 0 0 0-5.66-5.66l-1 1" }],
    ["path", { d: "M14 10a4 4 0 0 0-5.66 0l-3 3a4 4 0 0 0 5.66 5.66l1-1" }],
  ],
  sessions: [
    ["rect", { x: 3.5, y: 4, width: 17, height: 16, rx: 2.5 }],
    ["path", { d: "M7.5 9h9" }],
    ["path", { d: "M7.5 12.5h9" }],
    ["path", { d: "M7.5 16h5" }],
  ],
  about: [
    ["circle", { cx: 12, cy: 12, r: 9 }],
    ["path", { d: "M12 11v5.5" }],
    ["circle", { cx: 12, cy: 7.8, r: 0.6, fill: "currentColor" }],
  ],
  sun: [
    ["circle", { cx: 12, cy: 12, r: 4 }],
    ["path", { d: "M12 2.5v2M12 19.5v2M2.5 12h2M19.5 12h2M5.3 5.3l1.4 1.4M17.3 17.3l1.4 1.4M5.3 18.7l1.4-1.4M17.3 6.7l1.4-1.4" }],
  ],
  moon: [["path", { d: "M20 14.5A8 8 0 1 1 9.5 4a6.5 6.5 0 0 0 10.5 10.5z" }]],
  system: [
    ["rect", { x: 3, y: 4.5, width: 18, height: 12, rx: 2 }],
    ["path", { d: "M8.5 20h7" }],
    ["path", { d: "M12 16.5V20" }],
  ],
  check: [["path", { d: "M5 12.5l4.5 4.5L19 7.5" }]],
  x: [["path", { d: "M6 6l12 12M18 6L6 18" }]],
  alert: [
    ["path", { d: "M10.3 4.3L2.6 18a2 2 0 0 0 1.7 3h15.4a2 2 0 0 0 1.7-3L13.7 4.3a2 2 0 0 0-3.4 0z" }],
    ["path", { d: "M12 9.5v4" }],
    ["circle", { cx: 12, cy: 17, r: 0.6, fill: "currentColor" }],
  ],
  refresh: [
    ["path", { d: "M20 11a8 8 0 0 0-14.3-4.9L4 8" }],
    ["path", { d: "M4 3.5V8h4.5" }],
    ["path", { d: "M4 13a8 8 0 0 0 14.3 4.9L20 16" }],
    ["path", { d: "M20 20.5V16h-4.5" }],
  ],
  play: [["path", { d: "M7 4.5v15l12.5-7.5z" }]],
  folder: [["path", { d: "M3 7a2 2 0 0 1 2-2h4l2 2.5h8a2 2 0 0 1 2 2V17a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" }]],
  copy: [
    ["rect", { x: 8.5, y: 8.5, width: 12, height: 12, rx: 2 }],
    ["path", { d: "M15.5 8.5V5.5a2 2 0 0 0-2-2h-8a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h3" }],
  ],
  grip: [
    ["circle", { cx: 9, cy: 6, r: 1.2, fill: "currentColor", stroke: "none" }],
    ["circle", { cx: 15, cy: 6, r: 1.2, fill: "currentColor", stroke: "none" }],
    ["circle", { cx: 9, cy: 12, r: 1.2, fill: "currentColor", stroke: "none" }],
    ["circle", { cx: 15, cy: 12, r: 1.2, fill: "currentColor", stroke: "none" }],
    ["circle", { cx: 9, cy: 18, r: 1.2, fill: "currentColor", stroke: "none" }],
    ["circle", { cx: 15, cy: 18, r: 1.2, fill: "currentColor", stroke: "none" }],
  ],
  up: [["path", { d: "M6 14.5l6-6 6 6" }]],
  down: [["path", { d: "M6 9.5l6 6 6-6" }]],
  trash: [
    ["path", { d: "M4 7h16" }],
    ["path", { d: "M9.5 7V4.5h5V7" }],
    ["path", { d: "M6.5 7l1 13h9l1-13" }],
  ],
  plus: [["path", { d: "M12 5v14M5 12h14" }]],
  external: [
    ["path", { d: "M14 4h6v6" }],
    ["path", { d: "M20 4l-9 9" }],
    ["path", { d: "M18 14v4a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4" }],
  ],
  cloud: [["path", { d: "M7 18.5a4.5 4.5 0 0 1-.6-9 6 6 0 0 1 11.5 1.5A3.75 3.75 0 0 1 17.5 18.5z" }]],
  chip: [
    ["rect", { x: 6, y: 6, width: 12, height: 12, rx: 2 }],
    ["path", { d: "M9.5 2.5v3.5M14.5 2.5v3.5M9.5 18v3.5M14.5 18v3.5M2.5 9.5H6M2.5 14.5H6M18 9.5h3.5M18 14.5h3.5" }],
  ],
  key: [
    ["circle", { cx: 8, cy: 15, r: 4 }],
    ["path", { d: "M11 12l8.5-8.5" }],
    ["path", { d: "M16.5 6.5l2.5 2.5" }],
  ],
  video: [
    ["rect", { x: 2.5, y: 6, width: 13, height: 12, rx: 2 }],
    ["path", { d: "M15.5 10.5l6-3.5v10l-6-3.5" }],
  ],
  terminal: [
    ["rect", { x: 3, y: 4.5, width: 18, height: 15, rx: 2 }],
    ["path", { d: "M7 9.5l3 2.5-3 2.5" }],
    ["path", { d: "M12.5 15h4.5" }],
  ],
  link: [
    ["path", { d: "M10 14a4 4 0 0 0 5.66 0l3-3a4 4 0 0 0-5.66-5.66l-1 1" }],
    ["path", { d: "M14 10a4 4 0 0 0-5.66 0l-3 3a4 4 0 0 0 5.66 5.66l1-1" }],
  ],
  lock: [
    ["rect", { x: 5, y: 10.5, width: 14, height: 10, rx: 2 }],
    ["path", { d: "M8 10.5V7.5a4 4 0 0 1 8 0v3" }],
  ],
  spinner: [["path", { d: "M12 3a9 9 0 1 0 9 9" }]],
  dot: [["circle", { cx: 12, cy: 12, r: 4, fill: "currentColor", stroke: "none" }]],
};

export function icon(name, extraClass = "") {
  const svg = document.createElementNS(SVG, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.8");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("focusable", "false");
  svg.setAttribute("class", `icon ${extraClass}`.trim());
  for (const [tag, attrs] of ICONS[name] || []) {
    const el = document.createElementNS(SVG, tag);
    for (const [key, value] of Object.entries(attrs)) el.setAttribute(key, String(value));
    svg.append(el);
  }
  return svg;
}

export const ICON_NAMES = Object.keys(ICONS);
