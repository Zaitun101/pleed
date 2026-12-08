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


def is_russian(language: str | None) -> bool:
    return (language or "").lower().startswith("ru")


def lost_pass_reason(language: str | None, *, timed_out: bool) -> str:
    """Why the whole pass was lost when the refine process itself died or was killed at its cap."""
    ru = is_russian(language)
    if timed_out:
        return TIME_LIMIT["ru" if ru else "en"]
    return GENERIC_REASON[0 if ru else 1]
