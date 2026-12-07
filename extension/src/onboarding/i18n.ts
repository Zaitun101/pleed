/** Onboarding page strings, English and Russian. The Russian UI says «фоновая программа pleed»,
 *  never «демон». */

import { fill, type Lang } from "../popup/i18n";

const en = {
  page_title: "Welcome to pleed",
  title: "Welcome to pleed",
  lede: "Every participant of a call recorded separately, transcribed on this computer, each line signed with who said it. Three steps and you are set.",
  privacy: "Nothing leaves this computer unless you set up a cloud engine or a webhook.",
  step: "Step {n}",

  daemon_title: "Install and start pleed",
  daemon_desc: "pleed runs in the background on this computer: it keeps the recordings and writes the transcripts.",
  os_label: "Your system",
  os_mac: "macOS",
  os_win: "Windows",
  install_and: "and",
  install_help: "Only have the extension? Install pleed",
  install_mac: "In Terminal, run the command below. It uses",
  install_win: "In PowerShell, run the command below. It uses",
  daemon_setup: "Once the installation finishes, run setup to start the background program.",
  install_finish: "Return to this page. Run pleed pair in your terminal and enter the code above.",
  install_more: "More details on GitHub",
  daemon_help_hint: "You can find the installation instructions below, in the browser pairing step.",
  daemon_note_unsupported: "pleed runs on macOS and Windows; this system is not supported.",
  check_checking: "Checking…",
  check_daemon_fail: "Not running yet",
  check_daemon_ok: "pleed {version} is running",

  pair_title: "Pair this browser",
  pair_desc: "Enter the 6-digit code here once pleed is running.",
  pair_other: "Already set up pleed? Run this command in your terminal for a code. It works for 10 minutes.",
  check_pair_wait: "Waiting for the code",
  check_pair_ok: "Paired",
  check_locked: "After step {n}",

  test_title: "Try a call",
  test_desc: "Open a test call, join it and press «Record» on the pleed banner. The pleed icon in the toolbar turns red while it records.",
  test_open: "Open meet.new",
  test_any: "Any call in Google Meet, Telemost, Discord or Zoom works too.",
  check_test_wait: "Waiting for a recording",
  check_test_ok: "Recording works",

  done_title: "You are all set",
  done_desc: "Transcripts appear a few minutes after a call ends. You find them, and every setting, on the settings page.",
  done_settings: "Open settings",
  settings_open_failed: "Could not open the settings: {reason}",
  error_generic: "Something went wrong: {reason}",
} as const;

export type OnboardingKey = keyof typeof en;

const ru: Record<OnboardingKey, string> = {
  page_title: "Добро пожаловать в pleed",
  title: "Добро пожаловать в pleed",
  lede: "Каждый участник созвона записывается отдельно, расшифровка делается на этом компьютере, у каждой реплики подписано, кто её сказал. Три шага, и всё готово.",
  privacy: "Ничего не покидает этот компьютер, пока вы сами не подключите облачный движок или вебхук.",
  step: "Шаг {n}",

  daemon_title: "Установите и запустите pleed",
  daemon_desc: "Фоновая программа pleed работает на этом компьютере: хранит записи и пишет расшифровки.",
  os_label: "Ваша система",
  os_mac: "macOS",
  os_win: "Windows",
  install_and: "и",
  install_help: "Только расширение? Как установить pleed",
  install_mac: "Выполните команду в Терминале. Для установки нужны",
  install_win: "Выполните команду в PowerShell. Для установки нужны",
  daemon_setup: "Когда установка завершится, запустите настройку фоновой программы.",
  install_finish: "Вернитесь на эту страницу. Выполните pleed pair в терминале и введите полученный код выше.",
  install_more: "Подробнее на GitHub",
  daemon_help_hint: "Инструкция по установке находится ниже, в шаге подключения браузера.",
  daemon_note_unsupported: "pleed работает на macOS и Windows; эта система не поддерживается.",
  check_checking: "Проверяю…",
  check_daemon_fail: "Пока не запущена",
  check_daemon_ok: "pleed {version} работает",

  pair_title: "Подключите браузер к pleed",
  pair_desc: "Когда программа запустится, введите сюда шестизначный код.",
  pair_other: "Программа pleed уже настроена? Выполните команду в терминале, чтобы получить код на 10 минут.",
  check_pair_wait: "Жду код",
  check_pair_ok: "Подключён",
  check_locked: "После шага {n}",

  test_title: "Попробуйте созвон",
  test_desc: "Откройте тестовый созвон, зайдите в него и нажмите «Записать» на плашке pleed. Пока идёт запись, значок pleed на панели браузера красный.",
  test_open: "Открыть meet.new",
  test_any: "Подойдёт и любой звонок в Google Meet, Телемосте, Discord или Zoom.",
  check_test_wait: "Жду запись",
  check_test_ok: "Запись работает",

  done_title: "Всё готово",
  done_desc: "Расшифровки появляются через несколько минут после конца созвона. Их и все настройки вы найдёте на странице настроек.",
  done_settings: "Открыть настройки",
  settings_open_failed: "Не удалось открыть настройки: {reason}",
  error_generic: "Что-то пошло не так: {reason}",
};

export const strings: Record<Lang, Record<OnboardingKey, string>> = { en, ru };

export function ot(lang: Lang, key: OnboardingKey, params: Record<string, string | number> = {}): string {
  return fill(strings[lang][key], params);
}
