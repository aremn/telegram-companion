from __future__ import annotations

import logging

from aiogram import Bot
from aiogram.utils.chat_action import ChatActionSender
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from bot.bot.core.actions import process_response
from bot.bot.core.messaging import (
    chat_id_from,
    get_last_message,
)
from bot.bot.core.relationship import update_relationship
from bot.llm import ContentFilterError, generate_response
from bot.llm.agent_log import log_agent_event
from bot.llm.preprocessors_genai import build_messages
from shared.models import MessageRole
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

        chat_id = chat_id_from(preferences, user)
        async with ChatActionSender.typing(bot=bot, chat_id=chat_id):
            await session.refresh(user, attribute_names=["messages"])
            if not user.messages:
                return
            content = await generate_assistant_reply_content(user, storage, session)

            last_message = await get_last_message(user.id, MessageRole.user, session)
            assert last_message
            if last_message.id > max(message.id for message in user.messages):
                logger.info(
                    "New message arrived; skipping current response for user %s.", user.telegram_id
                )
                return

            await process_response(content, bot, session, user, storage)

            await update_relationship(bot, chat_id, user, last_message, content, session)
