/**
 * «Cannot record»: shown on the call page when the user is in a call whose sound pleed cannot reach
 * (`AdapterContext.soundMissing`). The same place and island as the consent banner, amber instead of
 * the accent, and the same rules: a closed shadow root, styles through the CSSOM only (the page's CSP),
 * it never takes the focus. It is an alert (read out at once): every minute it goes unnoticed is lost.
 */

import { pickLang, type Lang } from "../shared/lang";
import { animateIn, bannerHost, islandBox, logoMark, platformAfterPreposition, styled } from "./consent";

export interface AlertOptions {
  doc: Document;
  /** `navigator.language` of the page. */
  language: string;
  platform: string;
  /** Another banner of ours that is already on the page: this one goes under it. */
  below?: HTMLElement;
}

export interface AlertBanner {
  host: HTMLElement;
  /** The closed shadow root, exposed to the creator only. */
  root: ShadowRoot;
  close(): void;
}

const AMBER_RGB = "249,171,0";
const GAP_PX = 12;

const TEXT: Record<Lang, { title: string; body(platform: string): string; dismiss: string }> = {
  en: {
    title: "Cannot record",
    body: (platform) => `You are in a call in ${platform}, but pleed does not hear it. Reload the tab and join again. If that does not help, record this call another way.`,
    dismiss: "Got it",
  },
  ru: {
    title: "Не могу записать",
    body: (platform) => `Вы в созвоне в ${platform}, но pleed его не слышит. Перезагрузите вкладку и войдите снова. Если не поможет, запишите этот созвон другим способом.`,
    dismiss: "Понятно",
  },
};

export function showNoSoundAlert(options: AlertOptions): AlertBanner {
  const { doc } = options;
  const lang = pickLang(options.language);
  const text = TEXT[lang];
  const host = bannerHost(doc);
  if (options.below?.isConnected) host.style.top = `${Math.round(options.below.getBoundingClientRect().bottom) + GAP_PX}px`;
  const root = host.attachShadow({ mode: "closed" });
  const close = () => host.remove();

  const box = islandBox(doc, `0 18px 48px rgba(0,0,0,0.5), 0 0 0 3px rgba(${AMBER_RGB},0.6)`);
  box.setAttribute("role", "alert");
  const row = styled(doc, "div", { display: "flex", alignItems: "center", gap: "12px" });
  const words = styled(doc, "div", { flex: "1 1 auto", minWidth: "0" });
  const title = styled(doc, "div", { fontSize: "17px", fontWeight: "650", lineHeight: "1.2", color: `rgb(${AMBER_RGB})` });
  title.textContent = text.title;
  const body = styled(doc, "div", { marginTop: "4px", fontSize: "13.5px", lineHeight: "1.35", color: "rgba(255,255,255,0.85)" });
  body.textContent = text.body(platformAfterPreposition(options.platform, lang));
  words.append(title, body);
  const dismiss = styled(doc, "button", {
    flex: "none",
    height: "44px",
    padding: "0 18px",
    border: "0",
    borderRadius: "999px",
    background: "rgba(255,255,255,0.12)",
    color: "#ffffff",
    font: "inherit",
    fontWeight: "650",
    cursor: "pointer",
  });
  dismiss.type = "button";
  dismiss.textContent = text.dismiss;
  dismiss.addEventListener("click", close);
  row.append(logoMark(doc), words, dismiss);
  box.append(row);
  root.append(box);
  (doc.body ?? doc.documentElement).append(host);
  try {
    animateIn(doc, host, box, AMBER_RGB);
  } catch {
    // Decorative: a browser that rejects the keyframes must not cost the user the warning.
  }
  return { host, root, close };
}
