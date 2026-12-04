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
  os_linux: "Linux",
  os_win: "Windows",
  daemon_install: "Install pleed",
  daemon_uv: "needs uv",
  daemon_setup: "Set it up: it picks a speech engine, downloads the model and starts pleed at login",
  daemon_setup_linux: "Set it up: it picks a speech engine and downloads the model",
  daemon_note_linux: "On Linux pleed does not start by itself yet: keep {command} running in a terminal.",
  daemon_note_win: "Windows is not supported yet: the background service and file locking work on macOS and Linux only.",
  check_checking: "Checking…",
  check_daemon_fail: "Not running yet",
  check_daemon_ok: "pleed {version} is running",

  pair_title: "Pair this browser",
  pair_desc: "Setup ends with a 6-digit code. Type or paste it here: the boxes fill themselves.",
  pair_other: "No code, or it expired? Run this and use the new one:",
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
  os_linux: "Linux",
  os_win: "Windows",
  daemon_install: "Установите pleed",
  daemon_uv: "нужен uv",
  daemon_setup: "Настройте: команда выберет движок распознавания, скачает модель и включит запуск pleed при входе в систему",
  daemon_setup_linux: "Настройте: команда выберет движок распознавания и скачает модель",
  daemon_note_linux: "На Linux pleed пока не запускается сам: держите {command} запущенной в терминале.",
  daemon_note_win: "Windows пока не поддерживается: фоновая служба и блокировка файлов работают только на macOS и Linux.",
  check_checking: "Проверяю…",
  check_daemon_fail: "Пока не запущена",
  check_daemon_ok: "pleed {version} работает",

  pair_title: "Подключите браузер к pleed",
  pair_desc: "В конце настройки появится 6-значный код. Введите или вставьте его сюда, клетки заполнятся сами.",
  pair_other: "Кода нет или он истёк? Выполните эту команду и введите новый:",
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
