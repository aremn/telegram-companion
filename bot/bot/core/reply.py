from __future__ import annotations

import logging

from aiogram import Bot
from aiogram.utils.chat_action import ChatActionSender
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from bot.bot.core.actions import process_response
from bot.bot.core.messaging import chat_id_from, get_last_message
from bot.bot.core.relationship import update_relationship
from bot.bot.core.turn import row
from bot.bot.lexicon import Lexicon
from bot.llm import ContentFilterError, generate_response
from bot.llm.preprocessors_genai import build_history
from shared.models import Message, MessageRole
from shared.models import User as DbUser
from shared.self_chat import SELF_CHAT_STARTED_KEY
from shared.storage import Storage
from shared.user_state import get_user_preferences, is_user_muted

logger = logging.getLogger(__name__)


async def reply(
    bot: Bot,
    session_pool: async_sessionmaker[AsyncSession],
    storage: Storage,
    user_id: int,
    claimed_at: int,
) -> None:
    """Answer a user claimed by `claim_users`. A newer message takes the claim away."""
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
            # A message that arrives from now on is not what this reply is about.
            answered = await get_last_message(user.id, MessageRole.user, session)
            answered_id = answered and answered.id
            reason = answered and row(answered)
            failure = None
            try:
                content = await generate_response(await build_history(user, storage), user, session)
            except Exception as error:
                logger.exception("No reply for user %s", user_id)
                await session.rollback()  # the error may have come from the database
                blocked = isinstance(error, ContentFilterError)
                failure = (
                    Lexicon.CONTENT_FILTER_ERROR_MESSAGE
                    if blocked
                    else Lexicon.UNKNOWN_ERROR_MESSAGE
                )

            claim = await session.scalar(
                select(DbUser.processing_started_at_ts).where(DbUser.id == user_id)
            )
            if claim != claimed_at:
                logger.info("User %s wrote again or cleared the memory", user_id)
                return
            if failure:
                await bot.send_message(chat_id=chat_id, text=failure)
                return

            await process_response(content, bot, session, user, storage, reason)

            answered = await session.scalar(select(Message).where(Message.id == answered_id))
            if answered:
                await update_relationship(bot, chat_id, user, answered, content, session)
