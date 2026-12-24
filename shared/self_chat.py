"""Settings of a conversation between two bots."""

from shared.config import config

SELF_CHAT_PREFIX = "self_chat_"
SELF_CHAT_STARTED_KEY = f"{SELF_CHAT_PREFIX}started"

SELF_CHAT_SYSTEM_PROMPT_APPEND = """
SELF-CHAT MODE:
- Ты разговариваешь с другим экземпляром бота. Цель: естественный диалог, в котором видны сбои.
- Не застревай на одной теме дольше 6-8 сообщений, но возвращайся к фактам, названным раньше.
- Не повторяй структуру своей предыдущей реплики.
- Не отыгрывай действия (например, *пьёт кофе*). Пиши только текст сообщения.
- Если собеседник завершает разговор, попрощайся коротко и без новых вопросов.
""".strip()


def self_chat_role() -> str:
    """The male bot writes first."""
    value = (config.persona_variant or "female").strip().lower()
    return "male" if value in {"male", "man", "m"} else "female"
