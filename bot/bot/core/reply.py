from __future__ import annotations

import logging

from aiogram import Bot
from aiogram.utils.chat_action import ChatActionSender
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from bot.bot.core.actions import process_response
from bot.bot.core.messaging import (
    _resolve_chat_id_from_prefs,
    get_last_assistant_message,
    get_last_user_message,
)
from bot.bot.core.relationship import (
    send_achievement_notifications,
    update_relationship_after_response,
)
from bot.bot.prefs import (
    TINDER_MODE_BROWSE,
    TINDER_MODE_KEY,
    TINDER_MODE_MATCHED,
    TINDER_MODE_STOPPED,
)
from bot.llm import ContentFilterError, generate_response
from bot.llm.agent_log import log_agent_event
from bot.llm.preprocessors_genai import build_messages
from shared.models import User as DbUser
from shared.self_chat import SELF_CHAT_STARTED_KEY
from shared.storage import Storage
from shared.user_state import get_user_preferences, is_user_muted

logger = logging.getLogger(__name__)


async def generate_assistant_reply_content(user, storage: Storage, session: AsyncSession):
    llm_messages = await build_messages(user.messages, storage)
    try:
        next_message = await generate_response(llm_messages, user, session)
    except ContentFilterError as exc:
        logger.warning("LLM blocked content for user %s: %s", user.id, exc)
        raise

    try:
        await log_agent_event(
            user.id,
            {
                "stage": "final_sent",
                "actions": [
                    getattr(action, "model_dump", lambda action=action: {"type": action.type})()
                    for action in next_message.actions
                ],
            },
        )
    except Exception:
        pass

    return next_message


async def reply(
    bot: Bot,
    session_pool: async_sessionmaker[AsyncSession],
    storage: Storage,
    user_id: int,
) -> None:
    async with session_pool() as session:
        user = await session.get(DbUser, user_id)
        if not user:
            logger.error("User with id %s not found.", user_id)
            return
        if await is_user_muted(session, user.id):
            logger.info("User %s is muted; skipping reply.", user.telegram_id)
            return

        preferences = await get_user_preferences(session, user.id)
        if preferences.get(SELF_CHAT_STARTED_KEY) == "true":
            logger.debug("User %s is in self-chat; skipping standard reply.", user.telegram_id)
            return

        chat_id = _resolve_chat_id_from_prefs(preferences, user.telegram_id)
        if preferences.get(TINDER_MODE_KEY) in {
            TINDER_MODE_BROWSE,
            TINDER_MODE_MATCHED,
            TINDER_MODE_STOPPED,
        }:
            logger.debug("User %s is in tinder mode; skipping reply.", user.telegram_id)
            return

        last_user_message = await get_last_user_message(user.id, session)
        last_assistant_message = await get_last_assistant_message(user.id, session)
        if last_user_message and last_assistant_message:
            if last_assistant_message.created_at_ts >= last_user_message.created_at_ts:
                logger.info(
                    "Skipping reply for user %s: already responded after last user message.",
                    user.telegram_id,
                )
                return

        async with ChatActionSender.typing(bot=bot, chat_id=chat_id):
            await session.refresh(user, attribute_names=["messages"])
            content = await generate_assistant_reply_content(user, storage, session)

            last_message = await get_last_user_message(user.id, session)
            assert last_message
            if user.messages and last_message.created_at_ts > user.messages[-1].created_at_ts:
                logger.info(
                    "New message arrived; skipping current response for user %s.", user.telegram_id
                )
                return

            await process_response(content, bot, session, user, storage)

            completed_quests = await update_relationship_after_response(
                user=user,
                last_user_message=last_message,
                response=content,
                session=session,
            )
            if completed_quests:
                await send_achievement_notifications(
                    bot=bot,
                    chat_id=chat_id,
                    completed_quests=completed_quests,
                    session=session,
                )
