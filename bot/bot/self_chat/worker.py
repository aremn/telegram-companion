from __future__ import annotations

import asyncio
import logging
import re
import secrets
from datetime import UTC, datetime

from aiogram import Bot
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from bot.bot.core.actions import process_response
from bot.bot.core.messaging import _resolve_chat_id_from_prefs
from bot.bot.core.relationship import (
    send_achievement_notifications,
    update_relationship_after_response,
)
from bot.bot.self_chat.bridge import (
    reset_self_chat_user_in_other_bot_db,
    write_message_to_other_bot_db,
)
from bot.llm import generate_response
from bot.llm.preprocessors_genai import build_messages
from bot.llm.response_model import ActionAnswerText
from shared.config import config
from shared.models import Message as DbMessage
from shared.models import MessageRole, User, UserPreference
from shared.self_chat import (
    SELF_CHAT_INTRO_SENT_PREFIX,
    SELF_CHAT_NUDGE10_SENT_PREFIX,
    SELF_CHAT_NUDGE20_SENT_PREFIX,
    SELF_CHAT_STARTED_KEY,
    SELF_CHAT_SYSTEM_PROMPT_APPEND,
    self_chat_role,
)
from shared.storage import Storage
from shared.user_state import get_user_preferences, set_user_preference

logger = logging.getLogger(__name__)

_FAREWELL_END_RE = re.compile(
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

_SELF_CHAT_INTRO_SCENES: tuple[str, ...] = (
    "Ты листаешь Тиндер. Видишь девушку, у которой на фото огромный рыжий кот, который смотрит на пиццу с ненавистью.",
    "Ты листаешь Тиндер. У девушки на фото такса в очках сидит за столом, как будто пришла на собеседование вместо неё.",
    "Ты листаешь Тиндер. На фото девушка держит багет как меч и выглядит так, будто сейчас вызовет кого-то на дуэль за круассан.",
    "Ты листаешь Тиндер. На фото девушка в караоке орёт в микрофон так, что на фоне у человека в кадре явно начался внутренний кризис.",
    "Ты листаешь Тиндер. На фото девушка и огромная миска рамена, и видно, что рамен выигрывает по харизме.",
    "Ты листаешь Тиндер. На фото кот в переноске с лицом «я не подписывался на это», а рядом подпись про путешествия.",
    "Ты листаешь Тиндер. У девушки на фото кактус с бантом и подпись «мой самый стабильный мужчина».",
    "Ты листаешь Тиндер. На фото девушка в лифте делает селфи, а рядом табличка «НЕ РАЗГОВАРИВАЙТЕ СО МНОЙ ДО КОФЕ».",
)


def _build_self_chat_intro_prompt(_chat_id: int) -> str:
    scene = secrets.choice(_SELF_CHAT_INTRO_SCENES)
    return f"""
{scene}
Напиши первое сообщение.
- НЕ здоровайся формально ("Привет, я Макс") и не представляйся.
- НЕ пиши: "Привет, как дела?", "Красивые фото", "Давай знакомиться".
- НЕ начинай с комплиментов внешности/фото (включая "понравились фото").
- Сразу пошути или подколи по поводу детали из сцены.
- Тон: дерзкий, веселый, как будто вы уже знакомы.
- Коротко: 1 предложение (можно закончить вопросом, но не обязательно).
""".strip()


def _self_chat_system_nudge(
    *,
    preferences: dict[str, str],
    chat_id: int,
    next_message_index: int,
) -> tuple[str | None, str | None]:
    key20 = f"{SELF_CHAT_NUDGE20_SENT_PREFIX}{chat_id}"
    if preferences.get(key20) != "true" and next_message_index >= 20:
        return (
            "[System note: Вы друг другу нравитесь. Попробуй пригласить на свидание или намекнуть на встречу.]",
            key20,
        )

    key10 = f"{SELF_CHAT_NUDGE10_SENT_PREFIX}{chat_id}"
    if preferences.get(key10) != "true" and next_message_index >= 10:
        return (
            "[System note: Вы уже достаточно пошутили. Пора узнать друг друга получше. Смени тему с котов на что-то личное.]",
            key10,
        )

    return None, None


def _is_farewell(text: str) -> bool:
    tail = text.strip()[-220:]
    return bool(_FAREWELL_END_RE.search(tail))


async def _is_self_chat_started(session: AsyncSession, user_id: int) -> bool:
    value = await session.scalar(
        select(UserPreference.value)
        .where(UserPreference.user_id == user_id)
        .where(UserPreference.key == SELF_CHAT_STARTED_KEY)
    )
    return str(value) == "true"


async def _load_self_chat_user_ids(session: AsyncSession) -> list[int]:
    if not config.self_chat_partner_bot_id:
        return []

    rows = await session.scalars(
        select(User.id)
        .join(UserPreference, UserPreference.user_id == User.id)
        .where(User.telegram_id == config.self_chat_partner_bot_id)
        .where(UserPreference.key == SELF_CHAT_STARTED_KEY)
        .where(UserPreference.value == "true")
    )
    return [int(value) for value in rows if value is not None]


async def _maybe_initiate_empty_dialogue(
    user: User,
    bot: Bot,
    session: AsyncSession,
    storage: Storage,
    *,
    chat_id: int,
    preferences: dict[str, str],
) -> bool:
    identity = sa_inspect(user).identity
    if not identity:
        return False
    user_id = int(identity[0])

    last_user_msg = await session.scalar(
        select(DbMessage)
        .where(DbMessage.user_id == user_id)
        .where(DbMessage.role == MessageRole.user)
        .order_by(DbMessage.created_at_ts.desc())
        .limit(1)
    )
    last_assistant_msg = await session.scalar(
        select(DbMessage)
        .where(DbMessage.user_id == user_id)
        .where(DbMessage.role == MessageRole.assistant)
        .order_by(DbMessage.created_at_ts.desc())
        .limit(1)
    )

    if last_user_msg or last_assistant_msg:
        return False

    if self_chat_role() != "male":
        return False

    intro_key = f"{SELF_CHAT_INTRO_SENT_PREFIX}{chat_id}"
    if preferences.get(intro_key) == "true":
        return True

    from google.genai.types import Content, Part

    prompt = _build_self_chat_intro_prompt(chat_id)
    messages = [Content(role="user", parts=[Part(text=prompt)])]

    response = await generate_response(
        messages=messages,
        user=user,
        session=session,
        additional_system_prompt=SELF_CHAT_SYSTEM_PROMPT_APPEND,
    )
    if not await _is_self_chat_started(session, user_id):
        logger.info(
            "Self-chat was stopped while generating intro; skipping send/bridge (user_id=%s).",
            user_id,
        )
        return True

    await process_response(response, bot, session, user, storage)
    await set_user_preference(session, user_id, intro_key, "true")

    await session.commit()

    if not await _is_self_chat_started(session, user_id):
        logger.info(
            "Self-chat was stopped after intro send; skipping cross-db bridge (user_id=%s).",
            user_id,
        )
        await session.commit()
        return True

    bridge_ts = int(datetime.now(UTC).timestamp())
    bridge_offset = 0
    for action in response.actions:
        if not isinstance(action, ActionAnswerText) or not action.text:
            continue
        await write_message_to_other_bot_db(
            text=action.text,
            chat_id=chat_id,
            telegram_message_id=0,
            created_at_ts=bridge_ts + bridge_offset,
        )
        bridge_offset += 1

    await session.commit()
    return True


async def _process_user(user: User, bot: Bot, session: AsyncSession, storage: Storage) -> None:
    identity = sa_inspect(user).identity
    if not identity:
        return
    user_id = int(identity[0])
    telegram_id = int(user.telegram_id)

    preferences = await get_user_preferences(session, user_id)
    chat_id = _resolve_chat_id_from_prefs(preferences, telegram_id)
    if not chat_id:
        return

    if await _maybe_initiate_empty_dialogue(
        user,
        bot,
        session,
        storage,
        chat_id=chat_id,
        preferences=preferences,
    ):
        return

    last_user_msg = await session.scalar(
        select(DbMessage)
        .where(DbMessage.user_id == user_id)
        .where(DbMessage.role == MessageRole.user)
        .order_by(DbMessage.created_at_ts.desc())
        .limit(1)
    )
    last_assistant_msg = await session.scalar(
        select(DbMessage)
        .where(DbMessage.user_id == user_id)
        .where(DbMessage.role == MessageRole.assistant)
        .order_by(DbMessage.created_at_ts.desc())
        .limit(1)
    )

    if last_user_msg and last_assistant_msg:
        if last_assistant_msg.created_at_ts >= last_user_msg.created_at_ts:
            return

    if not last_user_msg:
        return

    await session.refresh(user, attribute_names=["messages"])
    next_message_index = len(user.messages) + 1
    messages = await build_messages(user.messages, storage)

    nudge_text, nudge_key = _self_chat_system_nudge(
        preferences=preferences,
        chat_id=chat_id,
        next_message_index=next_message_index,
    )
    additional_system_prompt = SELF_CHAT_SYSTEM_PROMPT_APPEND
    if nudge_text:
        additional_system_prompt = f"{additional_system_prompt.rstrip()}\n\n{nudge_text.strip()}\n"

    response = await generate_response(
        messages=messages,
        user=user,
        session=session,
        additional_system_prompt=additional_system_prompt,
    )
    if not await _is_self_chat_started(session, user_id):
        logger.info(
            "Self-chat was stopped while generating response; skipping send/bridge (user_id=%s).",
            user_id,
        )
        return

    await process_response(response, bot, session, user, storage)
    if nudge_key:
        await set_user_preference(session, user_id, nudge_key, "true")

    try:
        await session.refresh(user)
    except Exception:
        pass

    if not await _is_self_chat_started(session, user_id):
        logger.info(
            "Self-chat was stopped after sending response; skipping cross-db bridge (user_id=%s).",
            user_id,
        )
        await session.commit()
        return

    try:
        completed_quests = await update_relationship_after_response(
            user=user,
            last_user_message=last_user_msg,
            response=response,
            session=session,
        )
        if completed_quests:
            await send_achievement_notifications(
                bot=bot,
                chat_id=chat_id,
                completed_quests=completed_quests,
                session=session,
            )
    except Exception as exc:
        logger.error(
            "Self-chat relationship update failed for user %s: %s", user_id, exc, exc_info=True
        )

    answer_texts = [
        action.text.strip()
        for action in response.actions
        if isinstance(action, ActionAnswerText) and action.text and action.text.strip()
    ]
    if answer_texts and _is_farewell(answer_texts[-1]):
        logger.info("Self-chat farewell detected; stopping (user_id=%s).", user_id)
        await set_user_preference(session, user_id, SELF_CHAT_STARTED_KEY, "false")
        user.processing_started_at_ts = None
        user.last_updated_at_ts = None

        await session.commit()
        try:
            await reset_self_chat_user_in_other_bot_db(chat_id=chat_id, start=False, wipe=False)
        except Exception as exc:
            logger.warning("Failed to stop other bot self-chat after farewell: %s", exc)
        return

    bridge_ts = int(datetime.now(UTC).timestamp())
    bridge_offset = 0
    for action in response.actions:
        if not isinstance(action, ActionAnswerText) or not action.text:
            continue
        await write_message_to_other_bot_db(
            text=action.text,
            chat_id=chat_id,
            telegram_message_id=0,
            created_at_ts=bridge_ts + bridge_offset,
        )
        bridge_offset += 1

    await session.commit()


async def self_chat_worker_loop(
    bot: Bot,
    session_pool: async_sessionmaker[AsyncSession],
    storage: Storage,
    check_interval: int = 4,
) -> None:
    logger.info(
        "Self-chat worker started (my_role=%s, check interval: %ss)",
        self_chat_role(),
        check_interval,
    )
    while True:
        try:
            if not config.self_chat_mode:
                await asyncio.sleep(check_interval)
                continue
            async with session_pool() as session:
                user_ids = await _load_self_chat_user_ids(session)
                for user_id in user_ids:
                    try:
                        user = await session.get(User, user_id)
                        if not user:
                            continue
                        await _process_user(user, bot, session, storage)
                    except Exception as exc:
                        logger.error("Self-chat user %s failed: %s", user_id, exc, exc_info=True)
                        try:
                            await session.rollback()
                        except Exception:
                            pass
        except Exception as exc:
            logger.error("Self-chat worker error: %s", exc, exc_info=True)
        finally:
            await asyncio.sleep(check_interval)


def start_self_chat_worker(
    bot: Bot,
    session_pool: async_sessionmaker[AsyncSession],
    storage: Storage,
    check_interval: int = 4,
) -> asyncio.Task:
    return asyncio.create_task(self_chat_worker_loop(bot, session_pool, storage, check_interval))
