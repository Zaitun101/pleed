"""Texts of ``pleed doctor`` in English and Russian (same keys, ``str.format`` placeholders).

The JSON output and the check ids stay English and stable; only the words a person reads change.
"""

from __future__ import annotations

from typing import Any

__all__ = ["TEXT", "DoctorTexts"]

_EN: dict[str, str] = {
    "tag_ok": "ok  ",
    "tag_warn": "warn",
    "tag_fail": "FAIL",
    "fix_label": "fix",
    "deps_ok": "every package pleed needs is installed",
    "deps_missing": "{name} is not installed (needs {requirement})",
    "deps_wrong": "{name} {installed} is installed (needs {requirement})",
    "deps_fix": "reinstall pleed: `{command}`",
    "deps_fix_generic": "reinstall pleed the way it was installed, with the same extras",
    "import_failed": "cannot load the package {module}",
    "daemon_ok": "daemon answers on 127.0.0.1:{port}",
    "daemon_old": "the daemon on 127.0.0.1:{port} still runs pleed {running}; {installed} is installed",
    "daemon_old_fix": "run `pleed setup`: it restarts the service with the installed version",
    "daemon_down": "nothing answers on 127.0.0.1:{port}",
    "daemon_down_fix": "run `pleed setup` (installs the background service), or `pleed serve` in a terminal",
    "service_unsupported": "background service is not supported on this OS yet",
    "service_query_failed": "cannot query the service manager: {error}",
    "service_query_fix": "run `pleed setup` to reinstall the service, or start the daemon with `pleed serve`",
    "service_running": "background service is installed and running",
    "service_stopped": "background service is installed but not running",
    "service_stopped_fix": "run `pleed setup` to reinstall it; the log is {log}",
    "service_missing": "background service is not installed",
    "service_missing_fix": "run `pleed setup`",
    "port_ours": "port {port} is held by the pleed daemon",
    "port_free": "port {port} is free",
    "port_taken": "port {port} is taken by another program{owner}",
    "port_taken_fix": "stop that program, or set `[server] port` in {path} to a free port",
    "config_ok": "settings are valid ({path})",
    "config_invalid": "{error}",
    "config_fix": "fix the setting named above in {path} (or delete the file to start from the defaults)",
    "engine_blocked": "cannot check: the settings file is invalid",
    "engine_blocked_fix": "fix the settings first, see `config_valid`",
    "platform_prefix": "platform {platform}: ",
    "engines_list_fix": "run `pleed engines list`",
    "no_engine_to_check": "no engine to check",
    "no_usable_engine": "no transcription engine is usable: {reasons}",
    "no_usable_engine_fix": "run `pleed engines list`, then `pleed setup`",
    "no_usable_engine_model": "no usable engine to check",
    "engine_usable": "engine {name} is usable",
    "model_none": "{name} needs no downloaded model",
    "model_cached": "the {name} model is downloaded",
    "model_missing": "the {name} model is not downloaded yet",
    "model_missing_fix": "run `pleed setup` (downloads it) or `pleed engines test {name}`",
    "disk_low": "only {gb} GB free where recordings are stored",
    "disk_low_fix": "free up space; recordings are removed after `recording.retention_days`",
    "disk_ok": "{gb} GB free where recordings are stored",
    "paired_ok": "{count} browser(s) paired",
    "paired_none": "no browser is paired with the daemon",
    "paired_none_fix": "run `pleed pair` and enter the code in the extension",
    "build_ok": "every browser that reported its extension build ({count}) runs the installed one",
    "build_unknown": "no paired browser has reported its extension build yet",
    "build_no_bundle": "this pleed carries no extension build id to compare with",
    "build_stale": (
        "{browsers}: runs an older (or other) extension build than the installed one, "
        "so calls may not be recorded"
    ),
    "build_stale_fix": (
        "reload the extension in that browser (Extensions page → pleed → Reload), then reload the call tab; "
        "if its version is newer than this pleed (the browser updated it from its store), "
        "update pleed instead: uv tool upgrade pleed, then pleed setup"
    ),
    "sessions_unreadable": "cannot read the sessions: {error}",
    "sessions_unreadable_fix": "check that {path} exists and is readable by your user",
    "sessions_none": "no sessions recorded yet",
    "session_state": "last session {id} is {state}",
    "state_recording": "recording",
    "state_ended": "ended",
    "state_queued": "queued",
    "state_processing": "processing",
    "state_done": "done",
    "state_failed": "failed",
    "session_failed": "last session {id} is failed: {error}",
    "session_no_error": "no error recorded",
    "session_retry_fix": "run `pleed retry {id}`",
    "calendars_none": "no calendars configured (titles come from the call page)",
    "calendar_name": "calendar {label} ({id})",
    "calendar_no_secret": "{name}: no secret link in the system keychain",
    "calendar_never_synced": "{name}: never synced",
    "calendar_test_fix": "`pleed calendar test {id}`",
    "calendar_failed": "{name}: {error}",
    "calendar_kept": "; titles come from the last good copy ({count} event(s))",
    "calendar_relink_fix": "copy the secret iCal address of {label} again from the calendar's settings, "
    "store it with `pleed calendar add --id {id}`, then check `pleed calendar test {id}`",
    "calendar_network_fix": "check the network connection, then `pleed calendar test {id}`; if it keeps "
    "failing, copy the secret iCal address of {label} again from the calendar's settings, store it with "
    "`pleed calendar add --id {id}`",
    "calendars_ok": "{count} calendar(s) synced",
}

_RU: dict[str, str] = {
    "tag_ok": " ок ",
    "tag_warn": " !! ",
    "tag_fail": "СБОЙ",
    "fix_label": "исправить",
    "deps_ok": "все пакеты, нужные pleed, установлены",
    "deps_missing": "{name} не установлен (нужен {requirement})",
    "deps_wrong": "установлен {name} {installed} (нужен {requirement})",
    "deps_fix": "переустановите pleed: `{command}`",
    "deps_fix_generic": "переустановите pleed тем же способом, каким ставили, с теми же дополнениями",
    "import_failed": "не загружается пакет {module}",
    "daemon_ok": "фоновая программа отвечает на 127.0.0.1:{port}",
    "daemon_old": "фоновая программа на 127.0.0.1:{port} ещё работает на pleed {running}, а установлен "
    "{installed}",
    "daemon_old_fix": "выполните `pleed setup`: служба перезапустится с установленной версией",
    "daemon_down": "на 127.0.0.1:{port} никто не отвечает",
    "daemon_down_fix": "выполните `pleed setup` (установит фоновую службу) или `pleed serve` в терминале",
    "service_unsupported": "фоновая служба на этой системе пока не поддерживается",
    "service_query_failed": "не удалось опросить менеджер служб: {error}",
    "service_query_fix": "выполните `pleed setup`, чтобы переустановить службу, или запустите `pleed serve`",
    "service_running": "фоновая служба установлена и работает",
    "service_stopped": "фоновая служба установлена, но не запущена",
    "service_stopped_fix": "выполните `pleed setup`, чтобы переустановить её; журнал: {log}",
    "service_missing": "фоновая служба не установлена",
    "service_missing_fix": "выполните `pleed setup`",
    "port_ours": "порт {port} занят фоновой программой pleed (это нормально)",
    "port_free": "порт {port} свободен",
    "port_taken": "порт {port} занят другой программой{owner}",
    "port_taken_fix": "остановите эту программу или укажите свободный порт в `[server] port` в {path}",
    "config_ok": "настройки в порядке ({path})",
    "config_invalid": "файл настроек с ошибкой: {error}",
    "config_fix": "исправьте указанную настройку в {path} (или удалите файл, чтобы начать с настроек по "
    "умолчанию)",
    "engine_blocked": "проверить нельзя: файл настроек с ошибкой",
    "engine_blocked_fix": "сначала исправьте настройки, см. `config_valid`",
    "platform_prefix": "платформа {platform}: ",
    "engines_list_fix": "выполните `pleed engines list`",
    "no_engine_to_check": "нет движка для проверки",
    "no_usable_engine": "ни один движок распознавания не работает: {reasons}",
    "no_usable_engine_fix": "выполните `pleed engines list`, затем `pleed setup`",
    "no_usable_engine_model": "нет рабочего движка для проверки",
    "engine_usable": "движок {name} работает",
    "model_none": "движку {name} не нужна скачанная модель",
    "model_cached": "модель {name} скачана",
    "model_missing": "модель {name} ещё не скачана",
    "model_missing_fix": "выполните `pleed setup` (скачает её) или `pleed engines test {name}`",
    "disk_low": "там, где хранятся записи, свободно всего {gb} ГБ",
    "disk_low_fix": "освободите место; записи удаляются через `recording.retention_days` дней",
    "disk_ok": "там, где хранятся записи, свободно {gb} ГБ",
    "paired_ok": "подключено браузеров: {count}",
    "paired_none": "ни один браузер не подключён",
    "paired_none_fix": "выполните `pleed pair` и введите код в расширении",
    "build_ok": "все браузеры, приславшие сборку расширения ({count}), работают с установленной",
    "build_unknown": "ни один подключённый браузер ещё не прислал сборку расширения",
    "build_no_bundle": "в этом pleed нет номера сборки расширения, сравнивать не с чем",
    "build_stale": (
        "{browsers}: работает старая (или другая) сборка расширения, не установленная, "
        "и созвоны могут не записываться"
    ),
    "build_stale_fix": (
        "перезагрузите расширение в этом браузере (страница расширений → pleed → «Обновить»), "
        "затем перезагрузите вкладку созвона; если его версия новее этого pleed (браузер обновил его "
        "из каталога), обновите pleed: uv tool upgrade pleed, затем pleed setup"
    ),
    "sessions_unreadable": "не удаётся прочитать сессии: {error}",
    "sessions_unreadable_fix": "проверьте, что {path} существует и доступна вашему пользователю",
    "sessions_none": "записанных сессий пока нет",
    "session_state": "последняя сессия {id}: {state}",
    "state_recording": "запись идёт",
    "state_ended": "запись завершена",
    "state_queued": "в очереди",
    "state_processing": "расшифровывается",
    "state_done": "готова",
    "state_failed": "ошибка",
    "session_failed": "последняя сессия {id} завершилась ошибкой: {error}",
    "session_no_error": "ошибка не записана",
    "session_retry_fix": "выполните `pleed retry {id}`",
    "calendars_none": "календари не подключены (названия берутся со страницы созвона)",
    "calendar_name": "календарь {label} ({id})",
    "calendar_no_secret": "{name}: в системной связке ключей нет секретной ссылки",
    "calendar_never_synced": "{name}: ещё не синхронизирован",
    "calendar_test_fix": "`pleed calendar test {id}`",
    "calendar_failed": "{name}: {error}",
    "calendar_kept": "; названия берутся из последней удачной копии (событий: {count})",
    "calendar_relink_fix": "заново скопируйте секретный iCal-адрес календаря {label} в его настройках, "
    "сохраните командой `pleed calendar add --id {id}` и проверьте `pleed calendar test {id}`",
    "calendar_network_fix": "проверьте подключение к сети, затем `pleed calendar test {id}`; если не "
    "помогает, заново скопируйте секретный iCal-адрес календаря {label} и сохраните командой "
    "`pleed calendar add --id {id}`",
    "calendars_ok": "синхронизировано календарей: {count}",
}

TEXT: dict[str, dict[str, str]] = {"en": _EN, "ru": _RU}


class DoctorTexts:
    def __init__(self, lang: str) -> None:
        self.lang = lang if lang in TEXT else "en"
        self._table = TEXT[self.lang]

    def __call__(self, key: str, **values: Any) -> str:
        return self._table[key].format(**values)

    def __contains__(self, key: str) -> bool:
        return key in self._table
