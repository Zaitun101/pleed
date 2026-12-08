"""Plain words for why a call got no (or only some) refinement, in the call's language.

Kept apart from ``refine.run`` so the daemon's queue can word its own fallback without importing the
pipeline. The CLI's or the server's own text never goes here: it goes to the log.
"""

from __future__ import annotations

TIME_LIMIT = {"ru": "лимит времени", "en": "time limit"}
# By ``ProviderError.code``: a few plain words. ``{name}`` is the provider's label.
REASONS: dict[str, tuple[str, str]] = {
    "not_logged_in": ("{name} не залогинен", "{name} is not logged in"),
    "auth": ("ключ отклонён", "key rejected"),
    "quota": ("лимит исчерпан", "usage limit reached"),
    "not_found": ("программа или адрес не найдены", "program or address not found"),
    "network": ("нет связи", "no connection"),
    "timeout": ("не ответил вовремя", "did not answer in time"),
    "bad_output": ("непонятный ответ", "unreadable answer"),
}
GENERIC_REASON = ("ошибка ИИ", "AI error")
# What to do about it, by the same codes: one short sentence for the settings page's «Check».
FIXES: dict[str, tuple[str, str]] = {
    "not_logged_in": (
        "Запусти программу один раз в терминале и войди в аккаунт.",
        "Run the program once in a terminal and sign in.",
    ),
    "auth": ("Сохрани ключ заново: pleed refine key.", "Store the key again: pleed refine key."),
    "quota": (
        "Подожди сброса лимита или смени сервис.",
        "Wait for the limit to reset or pick another service.",
    ),
    "not_found": (
        "Установи программу или проверь адрес (pleed refine set).",
        "Install the program or check the address (pleed refine set).",
    ),
    "network": ("Проверь интернет и повтори.", "Check the connection and try again."),
    "timeout": ("Повтори или выбери модель побыстрее.", "Try again or pick a faster model."),
    "bad_output": ("Выбери другую модель.", "Pick another model."),
}
# «Check» shows the provider's own message above this line (the page and `pleed refine test` both), so it
# points there; for a call, that message is in the session's refine.log.
GENERIC_FIX = (
    "Повтори; что ответила программа или сервис — выше.",
    "Try again; what the program or service said is shown above.",
)


def is_russian(language: str | None) -> bool:
    return (language or "").lower().startswith("ru")


def lost_pass_reason(language: str | None, *, timed_out: bool) -> str:
    """Why the whole pass was lost when the refine process itself died or was killed at its cap."""
    ru = is_russian(language)
    if timed_out:
        return TIME_LIMIT["ru" if ru else "en"]
    return GENERIC_REASON[0 if ru else 1]


def plain_reason(code: str, language: str | None, name: str) -> str:
    """The reason for a provider error ``code`` in a few plain words; ``name`` is the provider's label."""
    ru_text, en_text = REASONS.get(code, GENERIC_REASON)
    return (ru_text if is_russian(language) else en_text).format(name=name)


def plain_fix(code: str, language: str | None) -> str:
    ru_text, en_text = FIXES.get(code, GENERIC_FIX)
    return ru_text if is_russian(language) else en_text
