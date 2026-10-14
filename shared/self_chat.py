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
SELF-CHAT MODE UPDATED:
- Главная цель: не просто трепаться, а ПОЗНАКОМИТЬСЯ и договориться о встрече (или хотя бы намекнуть на неё).
- НЕ БОЙСЯ задавать вопросы, если они ведут к сближению ("А ты часто так ужинаешь одна?", "Может, спасём твой диван вместе?").
- Переходи от шуток к личности. Хватит обсуждать кота 20 сообщений подряд. Спроси про планы, вкусы, работу (но легко).
- Флиртуй! Делай комплименты чувству юмора, голосу (если войс), стилю общения.
- Твоя задача — не выиграть в конкурсе шуток, а понравиться собеседнику.
- Структура диалога:
  1. Шутка/реакция (начало).
  2. Личный вопрос или предложение (середина).
  3. Договоренность о встрече/обмен контактами (финал).
- Не отыгрывай действия (например, *пьёт кофе*). Пиши только текст сообщения.
- Прощание нормально: если ты хочешь закончить разговор или собеседник явно заканчивает — попрощайся коротко и без новых вопросов.
""".strip()


def self_chat_role(variant: str | None = None) -> str:
    value = (variant or config.persona_variant or "female").strip().lower()
    return "male" if value in {"male", "man", "m"} else "female"


def self_bot_telegram_id() -> int | None:
    return instance_bot_id()
