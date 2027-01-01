/** Popup and badge strings, English and Russian (the browser's UI language decides). The Russian UI
 *  calls the daemon «фоновая программа pleed», never «демон». */

import { PROTOCOL_VERSION } from "../shared/protocol";
import type { DaemonState } from "../background/api";
import { pickLang, type Lang } from "../shared/lang";

export { pickLang, type Lang };

const en = {
  state_ok: "Daemon connected (v{version})",
  state_unpaired: "Not paired: enter the code from «pleed pair»",
  state_unreachable: "Daemon not reachable: is it running? Recording is kept in the extension until it is back",
  state_forbidden: "The daemon refused this extension (wrong origin)",
  state_error: "The daemon answered with an error (HTTP {status})",
  protocol_extension:
    "The daemon speaks protocol {daemon}, this extension {extension}: update the extension.",
  protocol_daemon: "The daemon speaks protocol {daemon}, this extension {extension}: update the daemon.",

  badge_recording: "pleed: recording this call",
  badge_starting: "pleed: waiting for the call's sound: nothing is saved yet",
  badge_no_sound: "pleed: cannot record: it does not hear the call you are in",
  badge_consent: "pleed: waiting for your consent to record",
  badge_disabled: "pleed: switched off for all platforms",
  badge_idle: "pleed: ready",
  badge_permissions: "pleed: not allowed on some call sites: open the popup and press Allow",
  badge_lost_audio: "pleed: audio was lost: the extension's buffer is full (is the daemon running?) or the daemon refused a recording",

  hero_recording: "Recording",
  hero_starting: "Waiting for sound",
  hero_no_sound: "Cannot record",
  hero_consent: "Waiting for consent",
  hero_ready: "Ready",
  hero_offline: "Daemon offline",
  hero_pair: "Pair this browser",
  hero_attention: "Needs attention",
  sub_untitled: "Untitled call",
  sub_starting: "pleed has not received any sound of this call yet.",
  sub_starting_offline: "pleed is not running: the sound is kept in the browser until it is back.",
  sub_no_sound: "You are in a {platform} call, but pleed does not hear it. Reload the tab and join again. If that does not help, record this call another way.",
  refused_no_call: "Nothing to record yet: pleed does not hear a call in this tab. Join the call and turn its sound on. If you already hear the others, reload the tab.",
  refused_closed: "Recording of this call was declined or stopped. To record it, reload the tab and join again.",
  sub_consent: "Answer on the call page, or start recording from here.",
  sub_buffering: "Getting ready: nothing is saved yet.",
  sub_idle: "This call is not being recorded.",
  sub_no_call: "Open a call in Google Meet, Telemost, Discord or Zoom to record it.",
  sub_disabled: "Recording is switched off for {platform}.",
  sub_excluded: "This meeting is on your exclude list.",
  sub_offline: "pleed is not running on this computer. Calls you record meanwhile are kept in the browser until it is back.",
  fix_start: "Start it in a terminal",
  fix_setup: "Not set up yet",
  fix_guide: "Setup guide",
  notice_zoom_blocked: "This Zoom meeting blocks recording tools in the browser, so pleed cannot record it.",
  notice_discord_dropped:
    "Discord disconnected this tab from the call (code {code}). If this account is also in a call in the Discord app or another tab, Discord moves the call there: leave it there to record here.",
  sub_pair: "Enter the 6-digit code that pleed shows.",
  sub_pair_again: "pleed no longer accepts this browser. The recording goes on in the browser: pair again with a new code from «pleed pair».",
  versions_line: "Daemon {daemon} · extension {extension}",
  version_title: "Extension version",
  error_generic: "Something went wrong: {reason}",
  settings_open_failed: "Could not open the settings: {reason}",
  note_lost_audio: "Some audio was lost: the browser's buffer filled up while pleed was away.",
  note_daemon_older:
    "This extension ({extension}) is newer than the pleed program ({daemon}): the browser updated it from its store. Update the program with uv tool upgrade pleed, then run pleed setup.",
  note_build_stale:
    "This browser runs a different pleed extension build than the one installed, so calls may not be recorded. Reload the extension (the browser's Extensions page → pleed → Reload), then reload the call tab.",

  perms_title: "Allow pleed on call sites",
  perms_body: "The browser has not given pleed access to: {list}. Until it does, calls there cannot be recorded.",
  perms_daemon: "the pleed app on this computer",
  perms_allow: "Allow",
  perms_reload: "Reload open call tabs to start recording",
  perms_dismiss: "Dismiss",
  perms_failed: "Could not ask the browser: {reason}",
  sub_no_access: "pleed is not allowed on {platform} yet: press Allow above.",
  sub_no_access_unknown: "If this tab is a call, pleed may not be allowed on its site yet: press Allow above.",

  pair_label: "Pairing code",
  pair_digit: "{label}, digit {n} of 6",
  pair_help: "How do I get a code?",
  pair_checking: "Checking the code…",
  pair_invalid: "That code is wrong or expired.",
  pair_locked: "Too many wrong codes. Wait a few minutes and try again.",
  pair_offline: "pleed is not answering. Is it running?",
  pair_failed: "Pairing failed: {reason}",
  unpair_button: "Unpair",

  record_button: "Record this call",
  stop_button: "Stop recording",

  platforms_title: "Record on",
  platform_meet: "Google Meet",
  platform_telemost: "Yandex Telemost",
  platform_discord: "Discord",
  platform_zoom: "Zoom",
  join_off_title: "Turn off when joining",
  join_off_camera: "Camera",
  join_off_mic: "Microphone",
  join_off_hint: "Google Meet and Telemost. Turn it back on in the call at any time.",
  settings_failed: "Could not change the setting: {reason}",

  sessions_title: "Recent calls",
  sessions_none: "No calls yet. Join a call in Google Meet, Telemost, Discord or Zoom and it shows up here.",
  sessions_failed: "Could not load the recent calls.",
  session_untitled: "Untitled call",
  session_minutes: "{n} min",
  session_state_recording: "recording",
  session_state_ended: "ended",
  session_state_queued: "waiting for transcription",
  session_state_processing: "transcribing",
  session_state_done: "done",
  session_state_failed: "failed",
  session_flag_lost_audio: "audio lost",
  session_flag_incomplete: "incomplete",
  session_flag_excluded: "excluded",

  settings_button: "Settings",
  help_button: "Help",
  copy: "Copy",
  copied: "Copied",
} as const;

export type StringKey = keyof typeof en;

const ru: Record<StringKey, string> = {
  state_ok: "Фоновая программа pleed подключена (v{version})",
  state_unpaired: "Браузер не подключён: введите код подключения из «pleed pair»",
  state_unreachable:
    "Фоновая программа pleed не отвечает: она запущена? Запись хранится в расширении, пока программа не вернётся",
  state_forbidden: "Фоновая программа pleed отклонила это расширение (неверный источник запроса)",
  state_error: "Фоновая программа pleed ответила ошибкой (HTTP {status})",
  protocol_extension:
    "Фоновая программа pleed говорит на протоколе {daemon}, расширение на {extension}: обновите расширение.",
  protocol_daemon:
    "Фоновая программа pleed говорит на протоколе {daemon}, расширение на {extension}: обновите фоновую программу pleed.",

  badge_recording: "pleed: идёт запись этого созвона",
  badge_starting: "pleed: ждёт звук созвона, пока ничего не сохранено",
  badge_no_sound: "pleed: не могу записать: не слышу созвон, в котором вы находитесь",
  badge_consent: "pleed: ждёт вашего согласия на запись",
  badge_disabled: "pleed: выключено для всех платформ",
  badge_idle: "pleed: готово",
  badge_permissions: "pleed: нет доступа к некоторым сайтам звонков: откройте окно расширения и нажмите «Разрешить»",
  badge_lost_audio:
    "pleed: звук потерян: буфер расширения заполнен (фоновая программа pleed запущена?) или программа отказалась принять запись",

  hero_recording: "Идёт запись",
  hero_starting: "Жду звук",
  hero_no_sound: "Не могу записать",
  hero_consent: "Ждёт согласия",
  hero_ready: "Готово к записи",
  hero_offline: "Фоновая программа pleed не запущена",
  hero_pair: "Подключите браузер к pleed",
  hero_attention: "Нужно ваше внимание",
  sub_untitled: "Созвон без названия",
  sub_starting: "pleed ещё не получил звук этого созвона.",
  sub_starting_offline: "pleed не запущен: звук хранится в браузере, пока программа не вернётся.",
  sub_no_sound: "Вы в созвоне {platform}, но pleed его не слышит. Перезагрузите вкладку и войдите снова. Если не поможет, запишите этот созвон другим способом.",
  refused_no_call: "Пока нечего записывать: pleed не слышит созвон в этой вкладке. Войдите в созвон и подключите звук. Если вы уже слышите других, перезагрузите вкладку.",
  refused_closed: "Запись этого созвона отклонена или остановлена. Чтобы записать его, перезагрузите вкладку и войдите снова.",
  sub_consent: "Ответьте на странице созвона или начните запись отсюда.",
  sub_buffering: "Готовится: пока ничего не сохраняется.",
  sub_idle: "Этот созвон не записывается.",
  sub_no_call: "Откройте звонок в Google Meet, Телемосте, Discord или Zoom, чтобы записать его.",
  sub_disabled: "Запись для {platform} выключена.",
  sub_excluded: "Эта встреча в вашем списке исключений.",
  sub_offline:
    "pleed не работает на этом компьютере. Созвоны, записанные за это время, хранятся в браузере, пока программа не вернётся.",
  fix_start: "Запустите её в терминале",
  fix_setup: "Ещё не установлена",
  fix_guide: "Инструкция по установке",
  notice_zoom_blocked: "Эта встреча Zoom запрещает инструменты записи в браузере, pleed не может её записать.",
  notice_discord_dropped:
    "Discord отключил эту вкладку от звонка (код {code}). Если этот аккаунт ещё в звонке в приложении Discord или другой вкладке, Discord переносит звонок туда: выйдите там, чтобы записывать здесь.",
  sub_pair: "Введите 6-значный код, который показывает pleed.",
  sub_pair_again: "pleed больше не принимает этот браузер. Запись продолжается в браузере: подключите его заново новым кодом подключения из «pleed pair».",
  versions_line: "Фоновая программа {daemon} · расширение {extension}",
  version_title: "Версия расширения",
  error_generic: "Что-то пошло не так: {reason}",
  settings_open_failed: "Не удалось открыть настройки: {reason}",
  note_lost_audio: "Часть звука потеряна: буфер браузера заполнился, пока pleed не отвечал.",
  note_daemon_older:
    "Это расширение ({extension}) новее программы pleed ({daemon}): браузер обновил его из каталога. Обновите программу командой uv tool upgrade pleed, затем выполните pleed setup.",
  note_build_stale:
    "В этом браузере работает не та сборка расширения pleed, что установлена, и созвоны могут не записываться. Перезагрузите расширение (страница расширений браузера → pleed → «Обновить»), затем перезагрузите вкладку созвона.",

  perms_title: "Разрешите pleed работать на сайтах звонков",
  perms_body: "Браузер не дал pleed доступ к: {list}. Пока доступа нет, звонки там записать нельзя.",
  perms_daemon: "приложение pleed на этом компьютере",
  perms_allow: "Разрешить",
  perms_reload: "Перезагрузите открытые вкладки звонков, чтобы запись заработала",
  perms_dismiss: "Скрыть",
  perms_failed: "Не удалось спросить браузер: {reason}",
  sub_no_access: "pleed пока не разрешён на {platform}: нажмите «Разрешить» выше.",
  sub_no_access_unknown: "Если эта вкладка — звонок, pleed, возможно, ещё не разрешён на её сайте: нажмите «Разрешить» выше.",

  pair_label: "Код подключения",
  pair_digit: "{label}, цифра {n} из 6",
  pair_help: "Где взять код?",
  pair_checking: "Проверяю код…",
  pair_invalid: "Код неверный или просрочен.",
  pair_locked: "Слишком много неверных кодов. Подождите несколько минут.",
  pair_offline: "pleed не отвечает. Фоновая программа запущена?",
  pair_failed: "Не удалось подключить браузер: {reason}",
  unpair_button: "Отключить",

  record_button: "Записать этот созвон",
  stop_button: "Остановить запись",

  platforms_title: "Записывать в",
  platform_meet: "Google Meet",
  platform_telemost: "Яндекс Телемост",
  platform_discord: "Discord",
  platform_zoom: "Zoom",
  join_off_title: "Выключать при входе",
  join_off_camera: "Камера",
  join_off_mic: "Микрофон",
  join_off_hint: "Google Meet и Телемост. Включить обратно можно в любой момент.",
  settings_failed: "Не удалось изменить настройку: {reason}",

  sessions_title: "Последние созвоны",
  sessions_none: "Звонков пока нет. Зайдите в звонок в Google Meet, Телемосте, Discord или Zoom, и он появится здесь.",
  sessions_failed: "Не удалось загрузить последние созвоны.",
  session_untitled: "Созвон без названия",
  session_minutes: "{n} мин",
  session_state_recording: "идёт запись",
  session_state_ended: "завершён",
  session_state_queued: "ждёт расшифровки",
  session_state_processing: "расшифровывается",
  session_state_done: "готово",
  session_state_failed: "ошибка",
  session_flag_lost_audio: "звук потерян",
  session_flag_incomplete: "неполный",
  session_flag_excluded: "исключён",

  settings_button: "Настройки",
  help_button: "Справка",
  copy: "Скопировать",
  copied: "Скопировано",
};

export const strings: Record<Lang, Record<StringKey, string>> = { en, ru };

/** The browser's UI language (not the page's). */
export function uiLang(): Lang {
  return pickLang(typeof chrome !== "undefined" ? chrome.i18n?.getUILanguage?.() : undefined);
}

/** `{name}` placeholders filled from `params`; unknown ones are left as they are. */
export function fill(template: string, params: Record<string, string | number> = {}): string {
  return template.replace(/\{(\w+)\}/g, (whole, name: string) => (name in params ? String(params[name]) : whole));
}

export function t(lang: Lang, key: StringKey, params: Record<string, string | number> = {}): string {
  return fill(strings[lang][key], params);
}

/** A platform's display name ("Google Meet"); an unknown platform is shown by its id. */
export function platformName(platform: string, lang: Lang): string {
  const key = `platform_${platform}`;
  return key in strings[lang] ? t(lang, key as StringKey) : platform;
}

/** A daemon session state in the UI language (an unknown state is shown as it is). */
export function sessionStateText(state: string, lang: Lang): string {
  const key = `session_state_${state}`;
  return key in strings[lang] ? t(lang, key as StringKey) : state;
}

/** One line describing the connection state. For protocol mismatch it names the side to update. */
export function stateText(state: DaemonState, lang: Lang): string {
  switch (state.kind) {
    case "ok":
      return t(lang, "state_ok", { version: state.version ?? "?" });
    case "unpaired":
      return t(lang, "state_unpaired");
    case "unreachable":
      return t(lang, "state_unreachable");
    case "forbidden":
      return t(lang, "state_forbidden");
    case "error":
      return t(lang, "state_error", { status: state.status });
    case "protocol":
      return t(lang, state.update === "extension" ? "protocol_extension" : "protocol_daemon", {
        daemon: state.daemon ?? "?",
        extension: PROTOCOL_VERSION,
      });
  }
}
