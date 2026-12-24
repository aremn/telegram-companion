"""Writes this bot's side of a conversation with another bot."""

import asyncio
import logging
import random
import re

from aiogram import Bot
from google.genai.types import Content, Part
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from bot.bot.core.actions import process_response
from bot.bot.core.messaging import chat_id_from, get_last_message
from bot.bot.core.relationship import update_relationship
from bot.bot.core.turn import row
from bot.bot.self_chat.service import is_started, started_partner, stop, tell_partner
from bot.llm import generate_response
from bot.llm.preprocessors_genai import build_history
from bot.llm.response_model import ActionAnswerText
from shared.config import config
from shared.models import MessageRole, User
from shared.self_chat import SELF_CHAT_PREFIX, SELF_CHAT_SYSTEM_PROMPT_APPEND
from shared.storage import Storage
from shared.user_state import get_user_preferences, set_user_preference

logger = logging.getLogger(__name__)

FAREWELL = re.compile(
    r"(?:^|[\s,;:.!?])("
    r"пока(?:\s+пока)?"
    r"|до\s+завтра"
    r"|до\s+связи"
    r"|увидим(?:ся)?"
    r"|спокойной\s+ночи"
    r"|доброй\s+ночи"
    r"|мне\s+пора"
    r"|я\s+пош[её]л"
    r"|я\s+пойду"
    r")(?:\s*[.!?…]+)?\s*$",
    flags=re.IGNORECASE,
)

INTRO_SCENES: tuple[str, ...] = (
    "Ты листаешь Тиндер. Видишь девушку, у которой на фото огромный рыжий кот, который смотрит на пиццу с ненавистью.",
    "Ты листаешь Тиндер. У девушки на фото такса в очках сидит за столом, как будто пришла на собеседование вместо неё.",
    "Ты листаешь Тиндер. На фото девушка держит багет как меч и выглядит так, будто сейчас вызовет кого-то на дуэль за круассан.",
    "Ты листаешь Тиндер. На фото девушка в караоке орёт в микрофон так, что на фоне у человека в кадре явно начался внутренний кризис.",
    "Ты листаешь Тиндер. На фото девушка и огромная миска рамена, и видно, что рамен выигрывает по харизме.",
    "Ты листаешь Тиндер. На фото кот в переноске с лицом «я не подписывался на это», а рядом подпись про путешествия.",
    "Ты листаешь Тиндер. У девушки на фото кактус с бантом и подпись «мой самый стабильный мужчина».",
    "Ты листаешь Тиндер. На фото девушка в лифте делает селфи, а рядом табличка «НЕ РАЗГОВАРИВАЙТЕ СО МНОЙ ДО КОФЕ».",
)

INTRO_RULES = """
Напиши первое сообщение.
- НЕ здоровайся формально ("Привет, я Макс") и не представляйся.
- НЕ пиши: "Привет, как дела?", "Красивые фото", "Давай знакомиться".
- НЕ начинай с комплиментов внешности/фото (включая "понравились фото").
- Сразу пошути или подколи по поводу детали из сцены.
- Тон: дерзкий, веселый, как будто вы уже знакомы.
- Коротко: 1 предложение (можно закончить вопросом, но не обязательно).
""".strip()

# After so many messages the bot gets a hint, once each.
NUDGES = {
    20: "[System note: Разговор идёт давно. Подведи к естественному завершению.]",
    10: "[System note: Вы уже достаточно пошутили. Пора узнать друг друга получше. "
    "Смени тему с котов на что-то личное.]",
}


def is_farewell(text: str) -> bool:
    return bool(FAREWELL.search(text.strip()[-220:]))


def next_nudge(preferences: dict[str, str], messages: int) -> int | None:
    """The number in NUDGES of the hint that is due."""
    due = next((limit for limit in NUDGES if messages >= limit), None)
    return None if due is None or f"{SELF_CHAT_PREFIX}nudge{due}" in preferences else due


async def take_turn(partner: User, bot: Bot, session: AsyncSession, storage: Storage) -> None:
    """Answer the partner, or open the conversation. Do nothing if it is the partner's turn."""
    said = await get_last_message(partner.id, MessageRole.user, session)
    answered = await get_last_message(partner.id, MessageRole.assistant, session)
    if answered and (said is None or answered.id > said.id):
        return
    if said is None and config.persona_variant != "male":
        return

    preferences = await get_user_preferences(session, partner.id)
    chat_id = chat_id_from(preferences, partner)
    instructions, nudge = SELF_CHAT_SYSTEM_PROMPT_APPEND, None
    if said is None:
        intro = f"{random.choice(INTRO_SCENES)}\n{INTRO_RULES}"
        history = [Content(role="user", parts=[Part(text=intro)])]
    else:
        await session.refresh(partner, attribute_names=["messages"])
        history = await build_history(partner, storage)
        nudge = next_nudge(preferences, len(partner.messages) + 1)
        if nudge:
            instructions += f"\n\n{NUDGES[nudge]}"

    response = await generate_response(
        messages=history, user=partner, session=session, additional_system_prompt=instructions
    )
    latest = await get_last_message(partner.id, MessageRole.user, session)
    if latest is not said or not await is_started(session, partner.id):
        logger.info("The conversation was stopped or reset while the reply was written")
        return

    await process_response(response, bot, session, partner, storage, said and row(said))
    if nudge:
        await set_user_preference(session, partner.id, f"{SELF_CHAT_PREFIX}nudge{nudge}", "true")
    if said:
        await session.refresh(said)  # a failed action has made its fields unreadable
        await update_relationship(bot, chat_id, partner, said, response, session)
    # Sent messages are saved first, so an error below does not send them again.
    await session.commit()

    texts = [
        action.text.strip()
        for action in response.actions
        if isinstance(action, ActionAnswerText) and action.text.strip()
    ]
    if said and texts and is_farewell(texts[-1]):
        logger.info("The bots said goodbye")
        await stop(session, chat_id)
    else:
        await tell_partner(texts, chat_id)


async def self_chat_worker_loop(
    bot: Bot,
    session_pool: async_sessionmaker[AsyncSession],
    storage: Storage,
    check_interval: int,
) -> None:
    logger.info("Self-chat worker started as %s", config.persona_variant)
    while True:
        try:
            async with session_pool() as session:
                if partner := await started_partner(session):
                    await take_turn(partner, bot, session, storage)
        except Exception:
            logger.exception("Self-chat turn failed")
        await asyncio.sleep(check_interval)


def start_self_chat_worker(
    bot: Bot,
    session_pool: async_sessionmaker[AsyncSession],
    storage: Storage,
    check_interval: int = 4,
) -> asyncio.Task[None]:
    return asyncio.create_task(self_chat_worker_loop(bot, session_pool, storage, check_interval))
