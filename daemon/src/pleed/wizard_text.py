"""Every text of the setup wizard, in English and Russian (same keys; ``str.format`` placeholders).

Commands, paths and product names stay as they are in both languages.
"""

from __future__ import annotations

from typing import Any

__all__ = ["TEXT", "Texts"]

_EN: dict[str, str] = {
    "step": "Step {number}/{total}",
    "size.mb": "{n} MB",
    "size.gb": "{n} GB",
    "size.decimal": ".",
    # step titles
    "welcome.title": "Welcome",
    "system.title": "System check",
    "transcription.title": "Transcription",
    "language.title": "Language and your name",
    "outputs.title": "Where transcripts go",
    "recording.title": "Recording",
    "calendar.title": "Calendar (optional)",
    "service.title": "Background service",
    "extension.title": "Browser extension",
    "summary.title": "All set",
    # 1
    "welcome.heading": "pleed setup",
    "welcome.lead": "Transcripts of your calls, every line labelled with who said it.",
    "welcome.item_engine": "• pick a speech-to-text engine and download its model",
    "welcome.item_outputs": "• choose the folder and the formats of the transcripts",
    "welcome.item_calendar": "• optionally connect a calendar for meeting titles",
    "welcome.item_service": "• start pleed in the background",
    "welcome.item_extension": "• add the browser extension and pair it",
    "welcome.privacy": "Audio stays on this computer unless you choose a cloud engine.",
    "welcome.time": "About 5 minutes plus the model download. Ctrl-C stops at any point; run "
    "`pleed setup` again to continue.",
    "welcome.start": "Press Enter to start",
    # 2
    "system.os": "{os} ({arch})",
    "system.python": "Python {version}",
    "system.ram": "{gb} GB of memory",
    "system.ram_unknown": "memory size unknown",
    "system.gpu_apple": "Apple silicon GPU",
    "system.gpu_nvidia": "NVIDIA GPU",
    "system.gpu_none": "no GPU for speech: the processor does the work",
    "system.disk": "{gb} GB free on disk",
    "system.disk_low": "only {gb} GB free on disk",
    "system.disk_fix": "a model needs 0.5 to 3 GB; free up some space or pick a small model",
    "system.port": "port {port} is free for pleed",
    "system.port_ours": "port {port} is used by the pleed background program (that is fine)",
    "system.port_taken": "the pleed port is busy: {detail}",
    "system.config_invalid": "the settings file cannot be read: {error}",
    "system.config_fix": "fix it in {path}, then choose “Try again” (setup never overwrites it)",
    "system.existing": "Existing install found: {details}.",
    "system.existing_settings": "settings",
    "system.existing_service_running": "service running",
    "system.existing_service_stopped": "service stopped",
    "system.existing_paired": "browsers paired: {count}",
    "system.mode_q": "What should setup do?",
    "system.mode_continue": "Continue where you stopped (step {number})",
    "system.mode_keep": "Keep my settings, update and repair",
    "system.mode_keep_note": "asks nothing, fixes what is missing",
    "system.mode_review": "Go through every step",
    "system.mode_review_note": "your current values are preselected",
    # 3
    "rec.apple": "Apple silicon runs Whisper on its GPU: fast, and nothing leaves the Mac.",
    "rec.nvidia": "Your NVIDIA GPU runs Whisper fast with CUDA, on this computer.",
    "rec.cpu_small": "No speech GPU and under 12 GB of memory: the small model keeps up on the processor.",
    "rec.cpu_medium": "No speech GPU: the medium model is the best balance on the processor.",
    "transcription.recommended": "Recommended here: {engine}. {reason}",
    "transcription.rec_not_installed": "Not installed yet: setup can install it.",
    "transcription.engine_q": "Engine",
    "transcription.note_local": "on this computer",
    "transcription.note_cloud": "cloud: audio leaves your computer to {provider}",
    "transcription.note_not_installed": "not installed yet",
    "transcription.note_russian_only": "Russian only",
    "engine.note.russian_only": (
        "GigaAM transcribes Russian only: set the spoken language to Russian to use it "
        "(with «auto» it is skipped)."
    ),
    "engine.note.heavy_install": "Installing it downloads PyTorch, several GB.",
    "engine.note.unverified_weights": "The model weights come from Sber's servers and are not hash-checked.",
    "transcription.model_hint": "Speed is relative to large-v3; bigger models are more accurate.",
    "transcription.model_q": "Model",
    "transcription.model_note": "{size} download · ~{speed}× speed",
    "transcription.model_cached": "downloaded",
    "transcription.model_current": "{model} (current)",
    "transcription.model_unknown": "unknown model “{model}” for {engine}; choose one of: {choices} "
    "(or a Hugging Face repo id, or a folder)",
    "transcription.privacy_title": "Privacy",
    "transcription.privacy": "With this engine the audio of your calls leaves your computer to {provider} "
    "to be transcribed. Local engines keep it here.",
    "transcription.privacy_q": "Send call audio to {provider}?",
    "transcription.privacy_note": "Privacy: with this engine the audio of your calls leaves your computer "
    "to {provider}.",
    "transcription.key_q": "API key for {provider} (hidden)",
    "transcription.key_q_stored": "A {provider} key is already in the keychain",
    "transcription.key_keep": "Keep the stored key",
    "transcription.key_new": "Enter a new key",
    "transcription.key_empty": "the key is empty",
    "transcription.key_saved": "key stored in the system keychain ({where})",
    "transcription.verify_q": "Check the key now by sending one second of silence to {provider}?",
    "transcription.verified": "{provider} accepted the key",
    "transcription.not_verified": "key not checked; the first call will tell "
    "(or `pleed engines test {engine}`)",
    "transcription.verify_failed": "{provider} refused: {error}",
    "transcription.verify_fix": "choose “Answer differently” to enter another key",
    "transcription.no_key": "no {provider} API key in the keychain",
    "transcription.no_key_fix": "store it with `pleed engines key {engine}`, then run setup again",
    "transcription.unavailable": "{engine} cannot run here: {reason}",
    "transcription.unavailable_fix": "pick another engine (“Answer differently”)",
    "transcription.not_installed": "{engine} is not installed yet",
    "transcription.install_command": "it installs with: {command}",
    "transcription.install_q": "Install {engine} now?",
    "transcription.installing": "installing {engine}…",
    "transcription.installed": "{engine} installed",
    "transcription.install_must_finish": (
        "the installation must finish: stopping it now would remove pleed itself. It takes a minute "
        "or two. Press Ctrl-C again to stop it anyway."
    ),
    "transcription.install_stopped": (
        "installation stopped. If `pleed` no longer runs, reinstall it in a terminal: {command}"
    ),
    "transcription.install_broke": (
        "the installation of {engine} failed (exit code {code}) and removed pleed itself"
    ),
    "transcription.install_broke_fix": (
        "reinstall it in a terminal: {command}, then run `pleed setup` again"
    ),
    "transcription.install_failed": "the installation of {engine} failed (exit code {code})",
    "transcription.install_still_missing": "{engine} still cannot be loaded after the installation",
    "transcription.install_fix": "run it yourself: {command}, then “Try again”; or “Answer differently” to "
    "pick another engine",
    "transcription.install_fix_auto": "run {command}, or run setup again with --yes to let it install",
    "transcription.download_q": "Download {model} now ({size})?",
    "transcription.downloading": "{model}",
    "transcription.download_later": "the model downloads before the first transcript; to do it now:",
    "transcription.download_failed": "the download stopped: {error}",
    "transcription.download_fix": "check the connection and try again (finished files are kept), "
    "or pick a smaller model",
    "transcription.disk_tight": "the disk is nearly full for a {size} model",
    "transcription.model_ready": "{model} is ready",
    "transcription.saved": "transcripts will use {engine} ({model})",
    # 4
    "language.q": "Language of your calls",
    "language.auto": "detect automatically",
    "language.other": "another language (type its code)",
    "language.code_q": "Language code (ISO 639-1, like pl or ja)",
    "language.code_bad": "two or three lowercase letters, like pl",
    "language.name_hint": "Your name labels your own microphone in transcripts. Type - for none "
    "(the name from the call page is used).",
    "language.name_q": "Your name",
    "language.no_name": "from the call page",
    "language.saved_language": "language: {language}",
    "language.saved_name": "your name: {name}",
    # 5
    "outputs.folder_q": "Folder for transcripts",
    "outputs.folder_empty": "type a folder",
    "outputs.template_hint": "File name template; placeholders: {{date}} {{time}} {{platform}} {{title}} "
    "{{code}} {{session}}",
    "outputs.example": "Example: {name}",
    "outputs.template_q": "File name",
    "outputs.sample_title": "Weekly sync",
    "outputs.formats_q": "Formats",
    "outputs.formats_hint": "Enter keeps the marked ones; or type the numbers you want, like 1 3",
    "outputs.formats_none": "pick at least one format",
    "outputs.format_markdown": "readable, with speakers and times",
    "outputs.format_json": "for scripts and other tools",
    "outputs.format_srt": "subtitles",
    "outputs.format_vtt": "subtitles for web players",
    "outputs.format_txt": "plain text",
    "outputs.mixed": "your outputs use different folders or names; change them on the settings page",
    "outputs.folder_failed": "cannot write to {folder}: {error}",
    "outputs.folder_fix": "pick another folder or check its permissions",
    "outputs.saved_folder": "folder: {folder}",
    "outputs.saved_files": "files like: {names}",
    # 6
    "recording.explain_ask": "ask: asks at the start of each call (recommended)",
    "recording.explain_always": "always: records every call on that platform",
    "recording.explain_manual": "manual: only when you press Record in the extension",
    "recording.col_platform": "Platform",
    "recording.col_mode": "Start",
    "recording.soon": "soon",
    "recording.mode_ask": "ask",
    "recording.mode_always": "always",
    "recording.mode_manual": "manual",
    "recording.mode_off": "off",
    "recording.keep_q": "Keep these?",
    "recording.platform_q": "{platform}",
    # 7
    "calendar.lead": "A calendar names your calls after their meetings. It is read through a secret "
    "iCal link, kept only in the system keychain.",
    "calendar.q": "Calendar",
    "calendar.skip": "Skip for now",
    "calendar.ical": "secret iCal link",
    "calendar.google": "Google Calendar",
    "calendar.yandex": "Yandex Calendar",
    "calendar.outlook": "Outlook",
    "calendar.other": "Other calendar",
    "calendar.google_steps": "1. Open calendar.google.com on a computer, click the gear icon, then "
    "“Settings”.\n"
    "2. On the left, under “Settings for my calendars”, click the calendar.\n"
    "3. Click “Integrate calendar”.\n"
    "4. Copy “Secret address in iCal format”.",
    # Yandex's help is in Russian only: the English steps name no button they cannot quote.
    "calendar.yandex_steps": "1. Open calendar.yandex.ru.\n"
    "2. Hover over the calendar on the left, click the three dots next to it and open its settings.\n"
    "3. Open the export tab.\n"
    "4. Copy the iCal link.",
    # Labels as in Microsoft's help ("Share your calendar in Outlook on the web" and "… in Outlook.com").
    # The help names neither the detail levels nor how to copy the link: those steps say what to do
    # without a label.
    "calendar.outlook_steps": "1. In Outlook on the web, select “Settings” (the gear), then “Shared "
    "calendars” (Outlook.com: “Settings”, “Calendar”, “Shared calendars”).\n"
    "2. Under “Publish a calendar”, choose the calendar and a level of detail that shows event titles.\n"
    "3. Select “Publish”.\n"
    "4. Outlook then shows an HTML and an ICS link: copy the ICS link.\n"
    "Work or school account without “Publish a calendar”: your organization has turned publishing off. "
    "Use another calendar or ask your admin.",
    "calendar.other_steps": "Find the private or secret iCal (ICS) address in the calendar's sharing or "
    "export settings and copy it.",
    "calendar.url_q": "Secret iCal link (hidden)",
    "calendar.url_empty": "paste the link",
    "calendar.existing": "calendar “{label}” is connected",
    "calendar.skipped": "no calendar; add one any time:",
    "calendar.failed": "this link does not work: {error}",
    "calendar.failed_fix": "copy the link again (“Answer differently”) or skip",
    "calendar.added": "calendar “{label}” added",
    "calendar.next": "next: {when} {title} {link}",
    "calendar.with_link": "(call link)",
    "calendar.untitled": "(no title)",
    "calendar.no_events": "no events in the next two weeks",
    # 8
    "service.lead": "The daemon receives audio from the browser and writes transcripts; as a service "
    "it starts with your login.",
    "service.q": "Install and start the background service?",
    "service.skipped": "no service; start the daemon yourself when you need it:",
    "service.unsupported": "a background service is not available on this system yet; run in a terminal:",
    "service.installed": "service installed, it starts at login",
    "service.no_answer": "the daemon does not answer on 127.0.0.1:{port} yet",
    "service.no_answer_fix": "wait a moment and try again; the log is {log}",
    "service.version": "the running daemon is version {running}, this is {installed}",
    "service.version_fix": "restart it: run `pleed setup` again or log out and in",
    "service.healthy": "daemon answers on 127.0.0.1:{port} (version {version})",
    # 9
    "extension.another_q": "Browsers already paired: {count}. Pair another one?",
    "extension.paired_before": "browsers paired: {count}",
    "extension.missing": "pleed is not installed in {name} any more: installing it again",
    "extension.refreshed": (
        "extension files updated: reload pleed on the browser's extensions page (Firefox-family "
        "browsers that installed an .xpi: install the file listed below again)"
    ),
    "extension.skipped": "You can add the extension later:",
    "extension.no_browser": "No supported browser found (Chrome, Edge, Brave, Firefox, Zen and others)",
    "extension.no_browser_fix": "install one and try again, or later run `pleed extension open "
    "--browser <name>`",
    "extension.browsers_q": "Browsers",
    "extension.browsers_hint": "Enter takes the marked one; or type numbers, like 1 2",
    "extension.family_chromium": "Chrome build",
    "extension.family_firefox": "Firefox build",
    "extension.loaded_q": "Press Enter when the extension shows in the browser",
    "extension.daemon_down": "the pleed background program does not answer on 127.0.0.1:{port}, so the "
    "extension cannot pair",
    "extension.daemon_gone": "the pleed background program stopped answering while we waited",
    "extension.daemon_fix": "start it in another terminal with `pleed serve`, then “Try again”",
    "extension.enter_code": "Click the pleed icon in the browser toolbar (in Chrome: the puzzle icon, "
    "then pin pleed) and enter this code:",
    "extension.code_title": "Pairing code",
    "extension.code_subtitle": "valid 10 minutes, once",
    "extension.waiting": "waiting for the extension… {left} left",
    "extension.hint": "Ctrl-C stops waiting",
    "extension.pair_stopped": "pairing skipped; pair later with:",
    "extension.expired": "the code expired before the extension used it",
    "extension.expired_fix": "“Try again” shows a new code",
    "extension.paired": "Paired with {browsers}. pleed is ready for your next call.",
    # 10
    "summary.tip_title": "Make a test call",
    "summary.tip_call": (
        "Open a call in Google Meet (meet.new), Telemost, Discord or Zoom, "
        "say a few sentences, leave the call."
    ),
    "summary.tip_sessions": (
        "`pleed sessions` lists it; the transcript is written about two minutes after the call ends "
        "(plus the transcription time)."
    ),
    "summary.tip_folder": "Transcripts: {folder}",
    "summary.tip_settings": "Everything else: `pleed settings` opens the settings page.",
    "summary.unfinished": "not finished: {steps}",
    "summary.rerun": "run `pleed setup` again: it keeps your settings and continues",
    "summary.done": "Setup finished.",
    # failures and interruption
    "failed.what": "What now?",
    "failed.retry": "Try again",
    "failed.change": "Answer differently",
    "failed.skip": "Skip this step",
    "failed.quit": "Stop setup",
    "failed.skipped": "skipped; `pleed setup` can finish it later",
    "failed.unexpected": "unexpected error; try again or skip, and please report it",
    "paused.title": "Setup paused",
    "paused.body": "Stopped at step {number}/{total}. Everything finished before it is saved.",
    "paused.resume": "Run `pleed setup` to continue: your settings are kept.",
    "quit.body": "Setup stopped: the settings file must be fixed first.",
    "quit.fix": "fix the file, then run `pleed setup` again",
    # express setup and menus
    "menu.type_number": "Type a number",
    "express.settings_title": "Settings",
    "express.settings_lead": (
        "No questions here: what you set before stays, the rest takes the default. The settings page "
        "changes any of it."
    ),
    "express.what": (
        "Setup picks the recommended settings, downloads the speech model and starts pleed in the "
        "background. The one thing it needs from you: load the browser extension and type the pairing"
        " code it shows."
    ),
    "express.later": (
        "Engine, language, your name, folders, formats, recording and calendar are changed on the "
        "settings page, which opens at the end. `pleed setup --custom` asks about each of them here "
        "instead."
    ),
    "system.gpu_none_short": "speech on the processor",
    "system.ready": "This computer is ready: {os}, {gpu}, {gb} GB free",
    "system.express_keep": (
        "Your settings stay as they are; setup only fills in what is missing and repairs the rest."
    ),
    "transcription.model_present": "{model} is already downloaded",
    "transcription.download_express": "downloading {model} ({size})",
    "summary.pair_more": "To link another browser:",
    "summary.settings_page": (
        "Engine and model, language, your name, folders, formats, recording per platform and "
        "calendar: change them on the settings page."
    ),
    "summary.settings_opened": "it is open in your browser now; later: `pleed settings`",
    "summary.settings_open": "open it with `pleed settings`",
    "extension.others": "Other browsers found: {names}. To load pleed there:",
    "extension.none_found": "No browser setup knows was found; here are the steps for both kinds of browser.",
    "extension.generic_chromium": "Chromium family: Chrome, Edge, Brave, Arc, Vivaldi, Opera, Yandex Browser",
    "extension.generic_firefox": "Firefox family: Firefox, Zen, LibreWolf, Floorp",
    "extension.paired_any": "Browser paired. pleed is ready for your next call.",
    "transcription.unknown_engines": (
        "this version has no engine named {names}; it uses the next one in your list, {engine} (your "
        "list stays as it is)"
    ),
    "transcription.no_known_engine": (
        "this version has none of the engines in your list ({names}); your list stays as it is"
    ),
    "transcription.no_known_engine_fix": (
        "pick an engine on the settings page (`pleed settings`), or choose “Answer differently”"
    ),
    "transcription.disk_short": (
        "not enough free disk for {model} ({size}): {free} free, {missing} more needed; not downloaded"
    ),
    "transcription.disk_short_fix": (
        "free some space and run `pleed setup` again, or pick a smaller model on the settings page or"
        " with `pleed setup --custom`; the model can also download later: `pleed engines test "
        "{engine}`"
    ),
    "outputs.off": "no transcript files: every output is turned off (the settings page turns them on)",
}

_RU: dict[str, str] = {
    "step": "Шаг {number}/{total}",
    "size.mb": "{n} МБ",
    "size.gb": "{n} ГБ",
    "size.decimal": ",",
    "welcome.title": "Добро пожаловать",
    "system.title": "Проверка системы",
    "transcription.title": "Распознавание речи",
    "language.title": "Язык и ваше имя",
    "outputs.title": "Куда сохранять",
    "recording.title": "Запись",
    "calendar.title": "Календарь (по желанию)",
    "service.title": "Фоновая служба",
    "extension.title": "Расширение браузера",
    "summary.title": "Готово",
    "welcome.heading": "Настройка pleed",
    "welcome.lead": "Расшифровки созвонов, где каждая реплика подписана правильным именем.",
    "welcome.item_engine": "• выберем движок распознавания и скачаем модель",
    "welcome.item_outputs": "• выберем папку и форматы расшифровок",
    "welcome.item_calendar": "• по желанию подключим календарь для названий встреч",
    "welcome.item_service": "• запустим pleed в фоне",
    "welcome.item_extension": "• добавим расширение в браузер и подключим его",
    "welcome.privacy": "Звук не покидает компьютер, если вы не выберете облачный движок.",
    "welcome.time": "Около 5 минут плюс скачивание модели. Ctrl-C прерывает в любой момент; "
    "`pleed setup` продолжит.",
    "welcome.start": "Нажмите Enter, чтобы начать",
    "system.os": "{os} ({arch})",
    "system.python": "Python {version}",
    "system.ram": "{gb} ГБ памяти",
    "system.ram_unknown": "объём памяти неизвестен",
    "system.gpu_apple": "GPU Apple silicon",
    "system.gpu_nvidia": "видеокарта NVIDIA",
    "system.gpu_none": "подходящей видеокарты нет: работает процессор",
    "system.disk": "{gb} ГБ свободно на диске",
    "system.disk_low": "на диске свободно всего {gb} ГБ",
    "system.disk_fix": "модели нужно от 0,5 до 3 ГБ; освободите место или выберите маленькую модель",
    "system.port": "порт {port} свободен для pleed",
    "system.port_ours": "порт {port} занят фоновой программой pleed (это нормально)",
    "system.port_taken": "порт pleed занят: {detail}",
    "system.config_invalid": "файл настроек не читается: {error}",
    "system.config_fix": "исправьте его в {path} и выберите «Повторить» (настройка его не перезаписывает)",
    "system.existing": "Найдена установка: {details}.",
    "system.existing_settings": "настройки",
    "system.existing_service_running": "служба работает",
    "system.existing_service_stopped": "служба остановлена",
    "system.existing_paired": "подключено браузеров: {count}",
    "system.mode_q": "Что сделать?",
    "system.mode_continue": "Продолжить с места остановки (шаг {number})",
    "system.mode_keep": "Оставить настройки, обновить и починить",
    "system.mode_keep_note": "без вопросов, исправит недостающее",
    "system.mode_review": "Пройти все шаги",
    "system.mode_review_note": "текущие значения уже выбраны",
    "rec.apple": "Apple silicon считает Whisper на встроенной видеокарте (GPU): быстро, и ничего не уходит "
    "с Mac.",
    "rec.nvidia": "Видеокарта NVIDIA быстро считает Whisper через CUDA, прямо на компьютере.",
    "rec.cpu_small": "Подходящей видеокарты нет и памяти меньше 12 ГБ: модель small успевает на процессоре.",
    "rec.cpu_medium": "Подходящей видеокарты нет: модель medium — лучший баланс на процессоре.",
    "transcription.recommended": "Рекомендуем здесь: {engine}. {reason}",
    "transcription.rec_not_installed": "Ещё не установлен: настройка может его установить.",
    "transcription.engine_q": "Движок",
    "transcription.note_local": "на этом компьютере",
    "transcription.note_cloud": "облако: звук уходит в {provider}",
    "transcription.note_not_installed": "ещё не установлен",
    "transcription.note_russian_only": "только русский",
    "engine.note.russian_only": (
        "GigaAM распознаёт только русский: чтобы им пользоваться, задайте русский язык речи "
        "(при «auto» он пропускается)."
    ),
    "engine.note.heavy_install": "Установка скачивает PyTorch, несколько ГБ.",
    "engine.note.unverified_weights": "Веса модели скачиваются с серверов Сбера без проверки хеша.",
    "transcription.model_hint": "Скорость указана относительно large-v3; модели крупнее точнее.",
    "transcription.model_q": "Модель",
    "transcription.model_note": "скачать {size} · скорость ~{speed}×",
    "transcription.model_cached": "уже скачана",
    "transcription.model_current": "{model} (текущая)",
    "transcription.model_unknown": "неизвестная модель «{model}» для {engine}; выберите одну из: {choices} "
    "(или id репозитория Hugging Face, или папку)",
    "transcription.privacy_title": "Приватность",
    "transcription.privacy": "С этим движком звук ваших созвонов уходит с компьютера в {provider} "
    "для распознавания. Локальные движки оставляют его здесь.",
    "transcription.privacy_q": "Отправлять звук созвонов в {provider}?",
    "transcription.privacy_note": "Приватность: с этим движком звук ваших созвонов уходит с компьютера в "
    "{provider}.",
    "transcription.key_q": "API-ключ {provider} (скрыт)",
    "transcription.key_q_stored": "Ключ {provider} уже есть в связке ключей",
    "transcription.key_keep": "Оставить сохранённый ключ",
    "transcription.key_new": "Ввести новый ключ",
    "transcription.key_empty": "ключ пустой",
    "transcription.key_saved": "ключ сохранён в системной связке ключей ({where})",
    "transcription.verify_q": "Проверить ключ сейчас, отправив в {provider} секунду тишины?",
    "transcription.verified": "{provider} принял ключ",
    "transcription.not_verified": "ключ не проверен; это покажет первый созвон "
    "(или `pleed engines test {engine}`)",
    "transcription.verify_failed": "{provider} отказал: {error}",
    "transcription.verify_fix": "выберите «Ответить иначе», чтобы ввести другой ключ",
    "transcription.no_key": "в связке ключей нет API-ключа {provider}",
    "transcription.no_key_fix": "сохраните его командой `pleed engines key {engine}` и запустите "
    "настройку снова",
    "transcription.unavailable": "{engine} здесь не запускается: {reason}",
    "transcription.unavailable_fix": "выберите другой движок («Ответить иначе»)",
    "transcription.not_installed": "{engine} не установлен",
    "transcription.install_command": "устанавливается командой: {command}",
    "transcription.install_q": "Установить {engine} сейчас?",
    "transcription.installing": "устанавливаем {engine}…",
    "transcription.installed": "{engine} установлен",
    "transcription.install_must_finish": (
        "установка должна завершиться: если прервать её сейчас, удалится сам pleed. Это займёт "
        "минуту-две. Нажмите Ctrl-C ещё раз, чтобы всё же прервать."
    ),
    "transcription.install_stopped": (
        "установка прервана. Если `pleed` больше не запускается, переустановите его в терминале: {command}"
    ),
    "transcription.install_broke": (
        "установить {engine} не удалось (код выхода {code}), и сам pleed при этом удалился"
    ),
    "transcription.install_broke_fix": (
        "переустановите его в терминале: {command}, затем снова запустите `pleed setup`"
    ),
    "transcription.install_failed": "установить {engine} не удалось (код выхода {code})",
    "transcription.install_still_missing": "{engine} всё ещё не загружается после установки",
    "transcription.install_fix": "выполните сами: {command}, затем «Повторить»; или «Ответить иначе», чтобы "
    "выбрать другой движок",
    "transcription.install_fix_auto": "выполните {command} или запустите настройку снова с --yes, чтобы она "
    "установила его сама",
    "transcription.download_q": "Скачать {model} сейчас ({size})?",
    "transcription.downloading": "{model}",
    "transcription.download_later": "модель скачается перед первой расшифровкой; скачать сейчас:",
    "transcription.download_failed": "скачивание прервалось: {error}",
    "transcription.download_fix": "проверьте соединение и повторите (скачанные файлы сохраняются) "
    "или выберите модель поменьше",
    "transcription.disk_tight": "для модели {size} на диске почти нет места",
    "transcription.model_ready": "{model} готова",
    "transcription.saved": "расшифровывать будет {engine} ({model})",
    "language.q": "Язык ваших созвонов",
    "language.auto": "определять автоматически",
    "language.other": "другой язык (ввести код)",
    "language.code_q": "Код языка (ISO 639-1, например pl или ja)",
    "language.code_bad": "две-три строчные латинские буквы, например pl",
    "language.name_hint": "Вашим именем будут подписаны реплики с вашего микрофона. Введите -, чтобы не "
    "задавать (возьмётся имя со страницы созвона).",
    "language.name_q": "Ваше имя",
    "language.no_name": "со страницы созвона",
    "language.saved_language": "язык: {language}",
    "language.saved_name": "ваше имя: {name}",
    "outputs.folder_q": "Папка для расшифровок",
    "outputs.folder_empty": "введите папку",
    "outputs.template_hint": "Шаблон имени файла; подстановки: {{date}} {{time}} {{platform}} {{title}} "
    "{{code}} {{session}}",
    "outputs.example": "Пример: {name}",
    "outputs.template_q": "Имя файла",
    "outputs.sample_title": "Еженедельная встреча",
    "outputs.formats_q": "Форматы",
    "outputs.formats_hint": "Enter оставит отмеченные; или введите нужные номера, например 1 3",
    "outputs.formats_none": "выберите хотя бы один формат",
    "outputs.format_markdown": "для чтения, со спикерами и временем",
    "outputs.format_json": "для скриптов и других программ",
    "outputs.format_srt": "субтитры",
    "outputs.format_vtt": "субтитры для веб-плееров",
    "outputs.format_txt": "простой текст",
    "outputs.mixed": "у ваших форматов разные папки или имена; меняйте их на странице настроек",
    "outputs.folder_failed": "не получается писать в {folder}: {error}",
    "outputs.folder_fix": "выберите другую папку или проверьте права на неё",
    "outputs.saved_folder": "папка: {folder}",
    "outputs.saved_files": "файлы вида: {names}",
    "recording.explain_ask": "спрашивать: в начале каждого созвона (рекомендуем)",
    "recording.explain_always": "всегда: записывать каждый созвон на этой платформе",
    "recording.explain_manual": "вручную: только по кнопке «Запись» в расширении",
    "recording.col_platform": "Платформа",
    "recording.col_mode": "Старт",
    "recording.soon": "скоро",
    "recording.mode_ask": "спрашивать",
    "recording.mode_always": "всегда",
    "recording.mode_manual": "вручную",
    "recording.mode_off": "выключено",
    "recording.keep_q": "Оставить так?",
    "recording.platform_q": "{platform}",
    "calendar.lead": "Календарь подписывает созвоны названиями встреч. Он читается по секретной "
    "iCal-ссылке, которая хранится только в системной связке ключей.",
    "calendar.q": "Календарь",
    "calendar.skip": "Пока пропустить",
    "calendar.ical": "секретная iCal-ссылка",
    "calendar.google": "Google Календарь",
    "calendar.yandex": "Яндекс Календарь",
    "calendar.outlook": "Outlook",
    "calendar.other": "Другой календарь",
    "calendar.google_steps": "1. Откройте calendar.google.com на компьютере, значок шестерёнки, "
    "«Настройки».\n"
    "2. Слева в разделе «Настройки моих календарей» выберите календарь.\n"
    "3. Откройте «Интеграция календаря».\n"
    "4. Скопируйте «Закрытый адрес в формате iCal».",
    "calendar.yandex_steps": "1. Откройте calendar.yandex.ru.\n"
    "2. Наведите на календарь слева, три точки, «Открыть настройки».\n"
    "3. Перейдите на вкладку «Экспорт».\n"
    "4. Нажмите «Скопировать в буфер обмена» рядом с iCal.",
    # Labels as in Microsoft's Russian help («Предоставление общего доступа к календарю в Outlook в
    # Интернете»); the help names neither the detail levels nor how to copy the link, and has no Russian
    # Outlook.com path.
    "calendar.outlook_steps": "1. В Outlook в браузере: «Параметры» (шестерёнка) → «Общие календари» "
    "(в Outlook.com этот пункт находится в настройках календаря).\n"
    "2. В разделе «Публикация календаря» выберите календарь и объём сведений, при котором видны "
    "названия событий.\n"
    "3. Нажмите «Опубликовать».\n"
    "4. Outlook покажет ссылки HTML и ICS: скопируйте ссылку ICS.\n"
    "Рабочий или учебный аккаунт без раздела «Публикация календаря»: организация отключила публикацию. "
    "Возьмите другой календарь или обратитесь к администратору.",
    "calendar.other_steps": "Найдите закрытый или секретный адрес iCal (ICS) в настройках доступа или "
    "экспорта календаря и скопируйте его.",
    "calendar.url_q": "Секретная iCal-ссылка (скрыта)",
    "calendar.url_empty": "вставьте ссылку",
    "calendar.existing": "календарь «{label}» подключён",
    "calendar.skipped": "без календаря; добавить можно в любой момент:",
    "calendar.failed": "эта ссылка не работает: {error}",
    "calendar.failed_fix": "скопируйте ссылку заново («Ответить иначе») или пропустите",
    "calendar.added": "календарь «{label}» добавлен",
    "calendar.next": "ближайшее: {when} {title} {link}",
    "calendar.with_link": "(ссылка на созвон)",
    "calendar.untitled": "(без названия)",
    "calendar.no_events": "в ближайшие две недели событий нет",
    "service.lead": "Фоновая программа pleed принимает звук из браузера и пишет расшифровки; как "
    "служба она запускается при входе в систему.",
    "service.q": "Установить и запустить фоновую службу?",
    "service.skipped": "без службы; запускайте фоновую программу сами, когда нужно:",
    "service.unsupported": "фоновая служба на этой системе пока недоступна; запустите в терминале:",
    "service.installed": "служба установлена и запускается при входе",
    "service.no_answer": "фоновая программа пока не отвечает на 127.0.0.1:{port}",
    "service.no_answer_fix": "подождите немного и повторите; журнал: {log}",
    "service.version": "запущена фоновая программа версии {running}, установлена {installed}",
    "service.version_fix": "перезапустите его: снова `pleed setup` или выйдите из системы и войдите",
    "service.healthy": "фоновая программа отвечает на 127.0.0.1:{port} (версия {version})",
    "extension.another_q": "Уже подключено браузеров: {count}. Подключить ещё один?",
    "extension.paired_before": "подключено браузеров: {count}",
    "extension.missing": "pleed больше не установлен в {name}: ставлю заново",
    "extension.refreshed": (
        "файлы расширения обновлены: перезагрузите pleed на странице расширений браузера (браузеры "
        "семейства Firefox, где ставили .xpi: установите заново файл из списка ниже)"
    ),
    "extension.skipped": "Расширение можно добавить позже:",
    "extension.no_browser": "Не найден поддерживаемый браузер (Chrome, Edge, Brave, Firefox, Zen и другие)",
    "extension.no_browser_fix": "установите какой-нибудь и повторите, или позже выполните "
    "`pleed extension open --browser <имя>`",
    "extension.browsers_q": "Браузеры",
    "extension.browsers_hint": "Enter возьмёт отмеченный; или введите номера, например 1 2",
    "extension.family_chromium": "сборка для Chrome",
    "extension.family_firefox": "сборка для Firefox",
    "extension.loaded_q": "Нажмите Enter, когда расширение появится в браузере",
    "extension.daemon_down": "фоновая программа pleed не отвечает на 127.0.0.1:{port}, поэтому "
    "расширение не подключится",
    "extension.daemon_gone": "фоновая программа pleed перестала отвечать, пока мы ждали",
    "extension.daemon_fix": "запустите её в другом терминале командой `pleed serve`, затем «Повторить»",
    "extension.enter_code": "Нажмите значок pleed на панели браузера (в Chrome: значок пазла, затем "
    "закрепите pleed) и введите этот код:",
    "extension.code_title": "Код подключения",
    "extension.code_subtitle": "действует 10 минут, один раз",
    "extension.waiting": "ждём расширение… осталось {left}",
    "extension.hint": "Ctrl-C — перестать ждать",
    "extension.pair_stopped": "подключение пропущено; подключить позже:",
    "extension.expired": "код истёк раньше, чем расширение его использовало",
    "extension.expired_fix": "«Повторить» покажет новый код",
    "extension.paired": "Подключено: {browsers}. pleed готов к следующему созвону.",
    "summary.tip_title": "Сделайте пробный созвон",
    "summary.tip_call": (
        "Откройте звонок в Google Meet (meet.new), Телемосте, Discord или Zoom, скажите пару фраз и выйдите."
    ),
    "summary.tip_sessions": (
        "`pleed sessions` покажет его; расшифровка будет готова примерно через две минуты после "
        "конца созвона (плюс время на распознавание)."
    ),
    "summary.tip_folder": "Расшифровки: {folder}",
    "summary.tip_settings": "Всё остальное: `pleed settings` откроет страницу настроек.",
    "summary.unfinished": "не завершено: {steps}",
    "summary.rerun": "запустите `pleed setup` снова: настройки сохранятся, настройка продолжится с "
    "этого места",
    "summary.done": "Настройка завершена.",
    "failed.what": "Что дальше?",
    "failed.retry": "Повторить",
    "failed.change": "Ответить иначе",
    "failed.skip": "Пропустить шаг",
    "failed.quit": "Прервать настройку",
    "failed.skipped": "пропущено; `pleed setup` закончит это позже",
    "failed.unexpected": "неожиданная ошибка; повторите или пропустите, и, пожалуйста, сообщите о ней",
    "paused.title": "Настройка приостановлена",
    "paused.body": "Остановлено на шаге {number}/{total}. Всё, что завершено до него, сохранено.",
    "paused.resume": "Запустите `pleed setup`, чтобы продолжить: настройки сохранятся.",
    "quit.body": "Настройка остановлена: сначала нужно исправить файл настроек.",
    "quit.fix": "исправьте файл и снова запустите `pleed setup`",
    "menu.type_number": "Введите номер",
    "express.settings_title": "Настройки",
    "express.settings_lead": (
        "Без вопросов: то, что вы уже настроили, остаётся, остальное по умолчанию. Всё это меняется на "
        "странице настроек."
    ),
    "express.what": (
        "Настройка выберет рекомендуемые параметры, скачает модель распознавания и запустит pleed в "
        "фоне. От вас нужно одно: добавить расширение в браузер и ввести код подключения, который оно"
        " покажет."
    ),
    "express.later": (
        "Движок, язык, ваше имя, папки, форматы, запись и календарь меняются на странице настроек: "
        "она откроется в конце. `pleed setup --custom` спросит обо всём этом здесь."
    ),
    "system.gpu_none_short": "распознавание на процессоре",
    "system.ready": "Компьютер готов: {os}, {gpu}, свободно {gb} ГБ",
    "system.express_keep": (
        "Ваши настройки остаются как есть; настройка только дополнит недостающее и починит остальное."
    ),
    "transcription.model_present": "{model} уже скачана",
    "transcription.download_express": "скачиваю {model} ({size})",
    "summary.pair_more": "Подключить ещё один браузер:",
    "summary.settings_page": (
        "Движок и модель, язык, ваше имя, папки, форматы, запись по платформам и календарь меняются "
        "на странице настроек."
    ),
    "summary.settings_opened": "она открыта в браузере; потом: `pleed settings`",
    "summary.settings_open": "откройте её командой `pleed settings`",
    "extension.others": "Найдены и другие браузеры: {names}. Чтобы загрузить pleed туда:",
    "extension.none_found": "Знакомых настройке браузеров не нашлось; вот шаги для обоих видов браузеров.",
    "extension.generic_chromium": (
        "Семейство Chromium: Chrome, Edge, Brave, Arc, Vivaldi, Opera, Яндекс Браузер"
    ),
    "extension.generic_firefox": "Семейство Firefox: Firefox, Zen, LibreWolf, Floorp",
    "extension.paired_any": "Браузер подключён. pleed готов к следующему созвону.",
    "transcription.unknown_engines": (
        "в этой версии нет движка {names}; используется следующий из вашего списка, {engine} (список "
        "остаётся как есть)"
    ),
    "transcription.no_known_engine": (
        "в этой версии нет ни одного движка из вашего списка ({names}); список остаётся как есть"
    ),
    "transcription.no_known_engine_fix": (
        "выберите движок на странице настроек (`pleed settings`) или «Ответить иначе»"
    ),
    "transcription.disk_short": (
        "мало места на диске для {model} ({size}): свободно {free}, нужно ещё {missing}; не скачано"
    ),
    "transcription.disk_short_fix": (
        "освободите место и снова запустите `pleed setup` или выберите модель поменьше на странице "
        "настроек или через `pleed setup --custom`; скачать модель можно и потом: `pleed engines test"
        " {engine}`"
    ),
    "outputs.off": "файлы расшифровок не пишутся: все выходы выключены (их включает страница настроек)",
}

TEXT: dict[str, dict[str, str]] = {"en": _EN, "ru": _RU}


class Texts:
    """``t(key, **values)``: the text in one language (English for an unknown language)."""

    def __init__(self, lang: str) -> None:
        self.lang = lang if lang in TEXT else "en"
        self._table = TEXT[self.lang]

    def __call__(self, key: str, **values: Any) -> str:
        return self._table[key].format(**values)
