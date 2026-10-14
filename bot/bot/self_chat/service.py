from __future__ import annotations

import logging

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.bot.core.reset import wipe_user_conversation_state
from bot.bot.prefs import LAST_CHAT_ID_KEY
from bot.bot.self_chat.bridge import (
    reset_self_chat_user_in_other_bot_db,
)
from shared.config import config
from shared.models import Message as DbMessage
from shared.models import User as DbUser
from shared.models import UserPreference
from shared.self_chat import (
    SELF_CHAT_INTRO_SENT_PREFIX,
    SELF_CHAT_LAST_SPEAKER_KEY,
    SELF_CHAT_NEXT_AT_KEY,
    SELF_CHAT_NUDGE10_SENT_PREFIX,
    SELF_CHAT_NUDGE20_SENT_PREFIX,
    SELF_CHAT_STARTED_KEY,
    self_bot_telegram_id,
    self_chat_role,
)
from shared.user_state import get_user_preferences, set_user_preference

logger = logging.getLogger(__name__)


async def _get_or_create_self_chat_partner_user(session: AsyncSession) -> DbUser:
    partner_bot_id = config.self_chat_partner_bot_id
    if not partner_bot_id:
        raise ValueError("SELF_CHAT_PARTNER_BOT_ID is not configured")

    user = await session.scalar(select(DbUser).where(DbUser.telegram_id == partner_bot_id))
    if user:
        return user

    user = DbUser(
        telegram_id=partner_bot_id,
        telegram_username=f"bot_{partner_bot_id}",
        first_name="Partner",
        last_name=None,
    )
    session.add(user)
    await session.flush()
    return user


async def _clear_self_chat_preferences(session: AsyncSession, user_id: int) -> None:
    await session.execute(
        delete(UserPreference)
        .where(UserPreference.user_id == user_id)
        .where(
            UserPreference.key.in_(
                [
                    SELF_CHAT_STARTED_KEY,
                    SELF_CHAT_LAST_SPEAKER_KEY,
                    SELF_CHAT_NEXT_AT_KEY,
                ]
            )
        )
    )
    await session.execute(
        delete(UserPreference)
        .where(UserPreference.user_id == user_id)
        .where(UserPreference.key.like(f"{SELF_CHAT_INTRO_SENT_PREFIX}%"))
    )
    await session.execute(
        delete(UserPreference)
        .where(UserPreference.user_id == user_id)
        .where(UserPreference.key.like(f"{SELF_CHAT_NUDGE10_SENT_PREFIX}%"))
    )
    await session.execute(
        delete(UserPreference)
        .where(UserPreference.user_id == user_id)
        .where(UserPreference.key.like(f"{SELF_CHAT_NUDGE20_SENT_PREFIX}%"))
    )


async def start_self_chat(session: AsyncSession, *, chat_id: int) -> str:
    if not config.self_chat_mode:
        raise ValueError("Self-chat mode is disabled")

    user = await _get_or_create_self_chat_partner_user(session)
    await set_user_preference(session, user.id, LAST_CHAT_ID_KEY, str(chat_id))

    preferences = await get_user_preferences(session, user.id)
    if preferences.get(SELF_CHAT_STARTED_KEY) == "true":
        return "already_started"

    has_any_message = await session.scalar(
        select(DbMessage.id).where(DbMessage.user_id == user.id).limit(1)
    )
    if not has_any_message:
        await wipe_user_conversation_state(session, user)
        await _clear_self_chat_preferences(session, user.id)
        await set_user_preference(session, user.id, SELF_CHAT_STARTED_KEY, "true")

        await session.commit()

        try:
            await reset_self_chat_user_in_other_bot_db(chat_id=chat_id, start=True, wipe=True)
        except Exception as exc:
            logger.warning("Failed to start self-chat in other bot DB: %s", exc)
    else:
        await set_user_preference(session, user.id, SELF_CHAT_STARTED_KEY, "true")

        await session.commit()
        try:
            await reset_self_chat_user_in_other_bot_db(chat_id=chat_id, start=True, wipe=False)
        except Exception as exc:
            logger.warning("Failed to start self-chat in other bot DB: %s", exc)

    return self_chat_role()


async def stop_self_chat(session: AsyncSession, *, chat_id: int) -> None:
    partner_bot_id = config.self_chat_partner_bot_id
    if not partner_bot_id:
        raise ValueError("SELF_CHAT_PARTNER_BOT_ID is not configured")

    partner_user = await session.scalar(select(DbUser).where(DbUser.telegram_id == partner_bot_id))
    if partner_user:
        await set_user_preference(session, partner_user.id, LAST_CHAT_ID_KEY, str(chat_id))
        await _clear_self_chat_preferences(session, partner_user.id)
        partner_user.processing_started_at_ts = None
        partner_user.last_updated_at_ts = None
        await session.flush()

    self_id = self_bot_telegram_id()
    if self_id:
        legacy_user = await session.scalar(select(DbUser).where(DbUser.telegram_id == self_id))
        if legacy_user:
            await _clear_self_chat_preferences(session, legacy_user.id)
            legacy_user.processing_started_at_ts = None
            legacy_user.last_updated_at_ts = None
            await session.flush()

    await session.commit()
    try:
        await reset_self_chat_user_in_other_bot_db(chat_id=chat_id, start=False, wipe=False)
    except Exception as exc:
        logger.warning("Failed to stop self-chat in other bot DB: %s", exc)


async def reset_self_chat(session: AsyncSession, *, chat_id: int) -> str:
    if not config.self_chat_mode:
        raise ValueError("Self-chat mode is disabled")

    partner_bot_id = config.self_chat_partner_bot_id
    if not partner_bot_id:
        raise ValueError("SELF_CHAT_PARTNER_BOT_ID is not configured")

    partner_user = await _get_or_create_self_chat_partner_user(session)
    await set_user_preference(session, partner_user.id, LAST_CHAT_ID_KEY, str(chat_id))
    await wipe_user_conversation_state(session, partner_user)
    await _clear_self_chat_preferences(session, partner_user.id)
    await set_user_preference(session, partner_user.id, SELF_CHAT_STARTED_KEY, "true")

    self_id = self_bot_telegram_id()
    if self_id:
        legacy_user = await session.scalar(select(DbUser).where(DbUser.telegram_id == self_id))
        if legacy_user:
            await wipe_user_conversation_state(session, legacy_user)
            await _clear_self_chat_preferences(session, legacy_user.id)

    await session.commit()
    try:
        await reset_self_chat_user_in_other_bot_db(chat_id=chat_id, start=True, wipe=True)
    except Exception as exc:
        logger.warning("Failed to reset self-chat in other bot DB: %s", exc)

    return self_chat_role()
