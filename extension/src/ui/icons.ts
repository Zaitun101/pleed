/** The settings page's icon set, shared as it is (`daemon/src/pleed/web/icons.js`): one set of
 *  DOM-built SVG icons for every pleed surface. */

import { icon as build } from "../../../daemon/src/pleed/web/icons.js";

/** The icons the extension uses; tests/icons.test.ts checks each exists in icons.js. */
export const ICONS_USED = [
  "logo", "recording", "sessions", "about", "check", "x", "alert", "refresh", "play", "copy",
  "external", "terminal", "link", "lock", "spinner", "dot", "video", "mic", "key", "chip",
] as const;
export type IconName = (typeof ICONS_USED)[number];

export function icon(name: IconName, extraClass = ""): SVGSVGElement {
  return build(name, extraClass) as SVGSVGElement;
}
