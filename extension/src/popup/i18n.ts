/** Popup and badge strings, English and Russian (the browser's UI language decides). The Russian UI
 *  calls the daemon «фоновая программа pleed», never «демон». */

import { PROTOCOL_VERSION } from "../shared/protocol";
import type { DaemonState } from "../background/api";
import { pickLang, type Lang } from "../shared/lang";

export { pickLang, type Lang };

const en = {
  recorder_choice: "Choose how to record",
  recorder_guest: "Invite a visible recorder",
  recorder_personal: "Record from my tab",
  recorder_notice: "Tell everyone in the call that pleed will record audio for a transcript. Then confirm to start.",
  recorder_invite: "Invite recorder",
  recorder_confirm: "I’ve told the participants. Start recording",
  recorder_joining: "Opening the recorder",
  recorder_waiting: "Waiting for admission",
  recorder_recording: "Recorder is recording",
  recorder_saving: "Saving the recording",
  recorder_stopped: "Recorder stopped",
  recorder_failed: "Recorder stopped with an error",
  recorder_error_busy: "This room already has a recording, or the recorder is in another room.",
  recorder_error_unavailable: "The recording mode is unavailable. Join the call or check the recording settings.",
  recorder_error_chrome_unavailable: "Could not start the bundled recorder in Google Chrome on Windows.",
  recorder_error_device_restriction: "Could not verify that all recording participant devices were off.",
  recorder_error_identity_unverified: "Could not verify the guest form, room or recorder’s display name.",
  recorder_error_admission_denied: "The recorder was denied admission.",
  recorder_error_admission_timeout: "The recorder was not admitted in time.",
  recorder_error_room_unavailable: "The recorder could not reach the Telemost guest call.",
  recorder_error_left_room: "The recorder lost its connection to the room.",
  recorder_error_interrupted: "The daemon restarted. Review any saved portion in recent calls.",
  recorder_error_incomplete: "Some of the recording could not be saved. Check recent calls.",
  recorder_error_excluded: "This meeting is on your exclude list.",
  recorder_error_invalid_room: "Open a supported Telemost room link.",
  state_ok: "Daemon connected (v{version})",
  state_unpaired: "Not paired: enter the code from «pleed pair»",
  state_unreachable: "Daemon not reachable: is it running? Recording is kept in the extension until it is back",
  state_forbidden: "The daemon refused this extension (wrong origin)",
  state_error: "The daemon answered with an error (HTTP {status})",
  protocol_extension:
    "The daemon speaks protocol {daemon}, this extension {extension}: update the extension.",
  protocol_daemon: "The daemon speaks protocol {daemon}, this extension {extension}: update the daemon.",

  badge_recording: "pleed: recording this call",
  badge_consent: "pleed: waiting for your consent to record",
  badge_disabled: "pleed: switched off for all platforms",
  badge_idle: "pleed: ready",
  badge_permissions: "pleed: not allowed on some call sites: open the popup and press Allow",
  badge_lost_audio: "pleed: audio was lost: the extension's buffer is full (is the daemon running?) or the daemon refused a recording",

  hero_recording: "Recording",
  hero_consent: "Waiting for consent",
  hero_ready: "Ready",
  hero_offline: "Daemon offline",
  hero_pair: "Pair this browser",
  hero_attention: "Needs attention",
  sub_untitled: "Untitled call",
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
  recorder_choice: "Выберите способ записи",
  recorder_guest: "Пригласить видимого протоколиста",
  recorder_personal: "Записать из моей вкладки",
  recorder_notice: "Предупредите участников, что pleed запишет звук для стенограммы. Затем подтвердите начало записи.",
  recorder_invite: "Пригласить протоколиста",
  recorder_confirm: "Участники предупреждены. Начать запись",
  recorder_joining: "Запускается протоколист",
  recorder_waiting: "Ожидает допуска",
  recorder_recording: "Протоколист записывает",
  recorder_saving: "Запись сохраняется",
  recorder_stopped: "Протоколист остановлен",
  recorder_failed: "Протоколист остановлен из-за ошибки",
  recorder_error_busy: "В этой комнате уже идёт запись или протоколист занят в другой комнате.",
  recorder_error_unavailable: "Режим записи недоступен. Войдите во встречу или проверьте настройки записи.",
  recorder_error_chrome_unavailable: "Не удалось запустить встроенного протоколиста в Google Chrome на Windows.",
  recorder_error_device_restriction: "Не удалось подтвердить, что микрофон, камера и вывод звука протоколиста отключены.",
  recorder_error_identity_unverified: "Не удалось проверить гостевую форму, комнату или имя протоколиста.",
  recorder_error_admission_denied: "Протоколиста не допустили во встречу.",
  recorder_error_admission_timeout: "Время ожидания допуска истекло.",
  recorder_error_room_unavailable: "Протоколист не смог подключиться к гостевой встрече Телемоста.",
  recorder_error_left_room: "Протоколист потерял подключение к комнате.",
  recorder_error_interrupted: "Фоновая программа перезапустилась. Сохранённая часть записи доступна в недавних встречах.",
  recorder_error_incomplete: "Часть записи могла не сохраниться. Проверьте недавние встречи.",
  recorder_error_excluded: "Эта встреча в списке исключений.",
  recorder_error_invalid_room: "Откройте ссылку на поддерживаемую комнату Телемоста.",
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
  badge_consent: "pleed: ждёт вашего согласия на запись",
  badge_disabled: "pleed: выключено для всех платформ",
  badge_idle: "pleed: готово",
  badge_permissions: "pleed: нет доступа к некоторым сайтам звонков: откройте окно расширения и нажмите «Разрешить»",
  badge_lost_audio:
    "pleed: звук потерян: буфер расширения заполнен (фоновая программа pleed запущена?) или программа отказалась принять запись",

  hero_recording: "Идёт запись",
  hero_consent: "Ждёт согласия",
  hero_ready: "Готово к записи",
  hero_offline: "Фоновая программа pleed не запущена",
  hero_pair: "Подключите браузер к pleed",
  hero_attention: "Нужно ваше внимание",
  sub_untitled: "Созвон без названия",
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

export function recorderErrorText(lang: Lang, code: string): string {
  const key = `recorder_error_${code}`;
  return t(lang, key in strings[lang] ? key as StringKey : "recorder_error_unavailable");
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
