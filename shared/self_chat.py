from __future__ import annotations

from shared.config import config
from shared.instance_paths import instance_bot_id

SELF_CHAT_STARTED_KEY = "self_chat_started"
SELF_CHAT_LAST_SPEAKER_KEY = "self_chat_last_speaker"
SELF_CHAT_NEXT_AT_KEY = "self_chat_next_at_ts"
SELF_CHAT_INTRO_SENT_PREFIX = "self_chat_intro_sent_"
SELF_CHAT_NUDGE10_SENT_PREFIX = "self_chat_nudge10_sent_"
SELF_CHAT_NUDGE20_SENT_PREFIX = "self_chat_nudge20_sent_"


SELF_CHAT_SYSTEM_PROMPT_APPEND = """
SELF-CHAT MODE:
- Ты разговариваешь с другим экземпляром бота. Цель: естественный диалог, в котором видны сбои.
- Не застревай на одной теме дольше 6-8 сообщений, но возвращайся к фактам, названным раньше.
- Не повторяй структуру своей предыдущей реплики.
- Не отыгрывай действия (например, *пьёт кофе*). Пиши только текст сообщения.
- Если собеседник завершает разговор, попрощайся коротко и без новых вопросов.
""".strip()


def self_chat_role(variant: str | None = None) -> str:
    value = (variant or config.persona_variant or "female").strip().lower()
    return "male" if value in {"male", "man", "m"} else "female"


def self_bot_telegram_id() -> int | None:
    return instance_bot_id()
