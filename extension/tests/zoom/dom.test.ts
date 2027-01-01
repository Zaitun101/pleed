// @vitest-environment jsdom
import { afterEach, describe, expect, it } from "vitest";
import {
  ACTIVE_SELECTORS,
  AUDIO_BUTTON_SELECTORS,
  BOT_WALL_TEXTS,
  MUTED_LABEL,
  OTHERS_LABEL,
  UNMUTED_LABEL,
  NAME_SELECTORS,
  activeSpeakerName,
  botWall,
  meetingId,
  micMuted,
  participantCount,
  selfName,
  soundJoined,
} from "../../src/page/adapters/zoom/dom";

const root = (html: string): HTMLElement => {
  const el = document.createElement("div");
  el.innerHTML = html;
  document.body.append(el);
  return el;
};
const footer = (label: string | null) =>
  `<div class="footer__inner"><button class="join-audio-container__btn"${label === null ? "" : ` aria-label="${label}"`}>x</button></div>`;

afterEach(() => document.body.replaceChildren());

describe("constants", () => {
  it("keep the documented selectors and bot-wall patterns", () => {
    expect(ACTIVE_SELECTORS).toEqual([".speaker-active-container__wrap", '[class*="video-frame--active"]']);
    expect(NAME_SELECTORS).toEqual([".video-avatar__avatar-footer", '[class*="avatar-name"]', '[class*="display-name"]']);
    expect(BOT_WALL_TEXTS).toHaveLength(3);
  });
});

describe("activeSpeakerName", () => {
  it("active speaker in speaker view", () => {
    const r = root(
      `<div class="speaker-active-container__wrap"><div class="video-avatar__avatar-footer"> Анна </div></div>
       <div class="speaker-bar-container__video-frame--active"><span class="video-avatar__avatar-footer">Борис</span></div>`,
    );
    expect(activeSpeakerName(r)).toBe("Анна");
  });

  it("active speaker in gallery view", () => {
    const r = root(
      `<div class="gallery-video-container__video-frame"><span class="video-avatar__avatar-footer">Борис</span></div>
       <div class="gallery-video-container__video-frame--active"><span class="video-avatar__avatar-footer">Анна</span></div>`,
    );
    expect(activeSpeakerName(r)).toBe("Анна");
  });

  it("probe class alone, name from a fallback label", () => {
    const r = root(`<div class="speaker-bar-container__video-frame--active"><i class="display-name">Борис</i></div>`);
    expect(activeSpeakerName(r)).toBe("Борис");
  });

  it("no active tile during screen share gives null", () => {
    const r = root(
      `<div class="sharing-layout"><div class="gallery-video-container__video-frame"><span class="video-avatar__avatar-footer">Анна</span></div></div>`,
    );
    expect(activeSpeakerName(r)).toBeNull();
  });

  it("an active tile without any name gives null", () => {
    expect(activeSpeakerName(root(`<div class="speaker-active-container__wrap"></div>`))).toBeNull();
  });

  it("a nameless active tile does not hide a later one that has a name", () => {
    const r = root(
      `<div class="speaker-active-container__wrap"><video></video></div>
       <div class="speaker-bar-container__video-frame--active"><span class="video-avatar__avatar-footer">Борис</span></div>`,
    );
    expect(activeSpeakerName(r)).toBe("Борис");
  });

  it("a nameless first match of a selector does not hide a later match of the same selector", () => {
    const r = root(
      `<div class="gallery-video-container__video-frame--active"></div>
       <div class="speaker-bar-container__video-frame--active"><span class="video-avatar__avatar-footer">Анна</span></div>`,
    );
    expect(activeSpeakerName(r)).toBe("Анна");
  });

  it("name falls back to aria-label", () => {
    const r = root(`<div class="speaker-active-container__wrap" aria-label="  Ведущий "><video></video></div>`);
    expect(activeSpeakerName(r)).toBe("Ведущий");
  });

  it("self suffix removed", () => {
    const r = root(`<div class="speaker-active-container__wrap"><span class="video-avatar__avatar-footer">Анна (You)</span></div>`);
    expect(activeSpeakerName(r)).toBe("Анна");
  });

  it("names are cleaned and capped at 100 characters", () => {
    const long = "Б".repeat(150);
    const r = root(`<div class="speaker-active-container__wrap"><span class="video-avatar__avatar-footer">${long}</span></div>`);
    expect(activeSpeakerName(r)).toBe("Б".repeat(100));
    document.body.replaceChildren();
    const spaced = root(`<div class="speaker-active-container__wrap"><span class="video-avatar__avatar-footer">Анна\n   Петрова</span></div>`);
    expect(activeSpeakerName(spaced)).toBe("Анна Петрова");
  });
});

describe("selfName", () => {
  it("a label ending in a self marker, suffix removed", () => {
    for (const [label, name] of [["Анна (You)", "Анна"], ["Борис (Me)", "Борис"], ["Ведущий (Я)", "Ведущий"], ["Гость (you) ", "Гость"]]) {
      document.body.replaceChildren();
      const r = root(
        `<span class="video-avatar__avatar-footer">Другой</span><span class="video-avatar__avatar-footer">${label}</span>`,
      );
      expect(selfName(r)).toBe(name);
    }
  });

  it("null when no label carries a marker", () => {
    expect(selfName(root(`<span class="video-avatar__avatar-footer">Анна</span>`))).toBeNull();
    expect(selfName(root(`<span class="video-avatar__avatar-footer">(You)</span>`))).toBeNull();
  });
});

describe("micMuted", () => {
  it("English labels", () => {
    expect(micMuted(root(footer("unmute my microphone")))).toBe(true);
    document.body.replaceChildren();
    expect(micMuted(root(footer("Mute my microphone")))).toBe(false);
  });

  it("Russian labels", () => {
    expect(micMuted(root(footer("Включить звук")))).toBe(true);
    document.body.replaceChildren();
    expect(micMuted(root(footer("Включить микрофон")))).toBe(true);
    document.body.replaceChildren();
    expect(micMuted(root(footer("Выключить звук")))).toBe(false);
    document.body.replaceChildren();
    expect(micMuted(root(footer("Выключить микрофон")))).toBe(false);
  });

  it("no audio button, or an unrelated one, is null", () => {
    expect(micMuted(root(`<div class="footer__inner"></div>`))).toBeNull();
    document.body.replaceChildren();
    expect(micMuted(root(footer("start video")))).toBeNull();
    document.body.replaceChildren();
    expect(micMuted(root(footer(null)))).toBeNull();
  });

  it("a button outside the footer is ignored", () => {
    expect(micMuted(root(`<div class="participants-item"><button aria-label="Mute">x</button></div>`))).toBeNull();
  });

  it("Russian «Отключить» wording and short forms", () => {
    for (const [label, muted] of [
      ["Отключить звук", false],
      ["Отключить микрофон", false],
      ["Откл. звук", false],
      ["Выкл звук", false],
      ["Включить звук", true],
      ["Вкл. микрофон", true],
    ] as const) {
      document.body.replaceChildren();
      expect(micMuted(root(footer(label))), label).toBe(muted);
    }
  });

  it("Join Audio («Подключить звук») and a state word are null", () => {
    expect(micMuted(root(footer("Подключить звук")))).toBeNull();
    document.body.replaceChildren();
    expect(micMuted(root(footer("Muted")))).toBeNull();
    document.body.replaceChildren();
    expect(micMuted(root(footer("Join Audio")))).toBeNull();
  });

  it("the dedicated audio button wins over a participants-panel «Mute All» placed before it", () => {
    for (const all of ["Mute All", "Отключить звук всем"]) {
      document.body.replaceChildren();
      const r = root(
        `<div class="participants-section-container__participants-footer"><button aria-label="${all}">x</button></div>` + footer("Unmute"),
      );
      expect(micMuted(r), all).toBe(true);
    }
  });

  it("buttons acting on everyone are skipped", () => {
    for (const all of ["Mute All", "Ask All to Unmute", "Отключить звук всем", "Попросить всех включить звук"]) {
      document.body.replaceChildren();
      expect(micMuted(root(`<div class="footer__inner"><button aria-label="${all}">x</button></div>`)), all).toBeNull();
    }
  });

  it("without the audio button, footer candidates inside participants or avatar containers are skipped", () => {
    const r = root(
      `<div class="participants-section-container__participants-footer"><button aria-label="Mute">x</button></div>
       <div class="video-avatar__avatar-footer"><button aria-label="Unmute">x</button></div>
       <div class="footer__inner"><button class="other" aria-label="Mute my microphone">x</button></div>`,
    );
    expect(micMuted(r)).toBe(false);
  });

  it("without the audio button, footer candidates that disagree give null", () => {
    const r = root(
      `<div class="footer__inner"><button aria-label="Mute">x</button></div>
       <div class="footer__other"><button aria-label="Unmute">x</button></div>`,
    );
    expect(micMuted(r)).toBeNull();
  });

  it("label patterns are exported", () => {
    expect(AUDIO_BUTTON_SELECTORS.length).toBeGreaterThan(0);
    expect(MUTED_LABEL.test("Unmute")).toBe(true);
    expect(UNMUTED_LABEL.test("Mute")).toBe(true);
    expect(OTHERS_LABEL.test("Отключить звук всем")).toBe(true);
  });
});

describe("meetingId", () => {
  it("both path shapes", () => {
    expect(meetingId("/wc/81234567890/join")).toBe("81234567890");
    expect(meetingId("/wc/join/81234567890")).toBe("81234567890");
    expect(meetingId("/wc/join/81234567890/")).toBe("81234567890");
  });

  it("the host's start path", () => {
    expect(meetingId("/wc/81234567890/start")).toBe("81234567890");
    expect(meetingId("/wc/81234567890/start/")).toBe("81234567890");
  });

  it("anything else is empty", () => {
    expect(meetingId("/wc/abc/join")).toBe("");
    expect(meetingId("/j/81234567890")).toBe("");
    expect(meetingId("")).toBe("");
  });
});

describe("botWall", () => {
  it("detected from its text, a normal page is not", () => {
    expect(botWall(root(`<main><h1>Sorry</h1><p>Automated bots aren't allowed in this meeting.</p></main>`))).toBe(true);
    document.body.replaceChildren();
    expect(botWall(root(`<p>We detected you may be a bot</p>`))).toBe(true);
    document.body.replaceChildren();
    expect(botWall(root(`<p>This meeting must use Zoom RTMS</p>`))).toBe(true);
    document.body.replaceChildren();
    expect(botWall(root(`<main><p>Waiting for the host to let you in</p></main>`))).toBe(false);
  });

  it("ignores script, style, noscript and template text", () => {
    const r = root(
      `<script>var i18n = {wall: "Automated bots aren't allowed"};</script>
       <style>.x::after { content: "We detected you may be a bot"; }</style>
       <noscript>This meeting must use Zoom RTMS</noscript>
       <template><p>Automated bots aren't allowed</p></template>
       <main><p>Waiting for the host</p></main>`,
    );
    expect(botWall(r)).toBe(false);
    expect(botWall(document)).toBe(false);
  });

  it("reads a whole document", () => {
    document.body.innerHTML = "<p>Automated bots aren’t allowed</p>";
    expect(botWall(document)).toBe(true);
  });
});

describe("a tile that says its owner is connecting audio", () => {
  // the markup of Zoom web 7.3.0
  const tile = (role: string, text: string) =>
    `<div class="speaker-active-container__wrap"><div class="video-avatar__avatar-footer" style="bottom: 0px;"><div class="video-avatar__avatar-footer--main"><span role="${role}" title="${text}">${text}</span></div></div></div>`;

  it("is not taken for a name; the name itself is", () => {
    expect(activeSpeakerName(root(tile("alert", "Пользователь Test подключил звук")))).toBeNull();
    document.body.replaceChildren();
    expect(activeSpeakerName(root(tile("none", "Test")))).toBe("Test");
  });
});

describe("soundJoined", () => {
  it("true while the audio button offers mute or unmute, false while it offers to join, null without one", () => {
    for (const [label, joined] of [
      ["mute my microphone", true], // these three labels were seen live (Zoom web 7.3.0, Russian page)
      ["unmute my microphone", true],
      ["join audio", false],
      ["Выключить звук", true],
      [null, false],
    ] as const) {
      document.body.replaceChildren();
      expect(soundJoined(root(footer(label))), String(label)).toBe(joined);
    }
    document.body.replaceChildren();
    expect(soundJoined(root(`<div class="footer__inner"></div>`))).toBeNull();
  });
});

describe("participantCount", () => {
  it("reads the number in the participants button, null without one", () => {
    const button = (label: string) => `<div class="footer__inner"><button aria-label="${label}">x</button></div>`;
    expect(participantCount(root(button("open the participants list pane, 12 participants")))).toBe(12);
    document.body.replaceChildren();
    expect(participantCount(root(button("open the participants list pane, 0 participants")))).toBe(0);
    document.body.replaceChildren();
    expect(participantCount(root(`<div id="participant"><button aria-label="Список участников, 3">x</button></div>`))).toBe(3);
    document.body.replaceChildren();
    expect(participantCount(root(button("Participants Settings")))).toBeNull();
    document.body.replaceChildren();
    expect(participantCount(root(button("open the chat panel, 5 unread")))).toBeNull();
  });
});
