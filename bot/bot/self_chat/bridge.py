from __future__ import annotations

import logging

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from bot.bot.prefs import LAST_CHAT_ID_KEY
from shared.config import config
from shared.db import async_engine_kwargs
from shared.instance_paths import episodes_dir, memories_dir, profiles_dir
from shared.models import Message as DbMessage
from shared.models import MessageRole, PersonaState, Task, UserMute, UserPreference, UserQuest
from shared.models import User as DbUser
from shared.self_chat import (
    SELF_CHAT_INTRO_SENT_PREFIX,
    SELF_CHAT_LAST_SPEAKER_KEY,
    SELF_CHAT_NEXT_AT_KEY,
    SELF_CHAT_NUDGE10_SENT_PREFIX,
    SELF_CHAT_NUDGE20_SENT_PREFIX,
    SELF_CHAT_STARTED_KEY,
    self_bot_telegram_id,
)
from shared.sqlite_pragmas import configure_sqlite_pragmas_for_engine
from shared.user_state import set_user_preference

logger = logging.getLogger(__name__)


_other_bot_engine = None
_other_bot_session_pool: async_sessionmaker[AsyncSession] | None = None


def _wipe_instance_user_files(*, bot_id: int, user_ids: list[int]) -> None:
    for user_id in user_ids:
        for directory in (
            episodes_dir(bot_id=bot_id),
            memories_dir(bot_id=bot_id),
            profiles_dir(bot_id=bot_id),
        ):
            path = directory / f"{user_id}.json"
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                logger.debug(
                    "Failed to delete %s for bot %s user %s: %s",
                    path,
                    bot_id,
                    user_id,
                    exc,
                )


def _get_other_bot_session_pool() -> async_sessionmaker[AsyncSession] | None:
    global _other_bot_engine, _other_bot_session_pool

    if not config.other_bot_db_url:
        return None

    if _other_bot_session_pool is None:
        _other_bot_engine = create_async_engine(
            config.other_bot_db_url,
            **async_engine_kwargs(config.other_bot_db_url),
        )
        configure_sqlite_pragmas_for_engine(_other_bot_engine.sync_engine)
        _other_bot_session_pool = async_sessionmaker(_other_bot_engine, expire_on_commit=False)

    return _other_bot_session_pool


async def write_message_to_other_bot_db(
    *,
    text: str,
    chat_id: int,
    telegram_message_id: int,
    created_at_ts: int | None = None,
) -> None:
    session_pool = _get_other_bot_session_pool()
    if not session_pool:
        logger.warning("OTHER_BOT_DB_URL not configured, skipping cross-db write")
        return

    try:
        async with session_pool() as session:
            async with session.begin():
                sender_id = self_bot_telegram_id()
                if not sender_id:
                    logger.warning(
                        "Could not resolve sender bot id from token; skipping cross-db write"
                    )
                    return
                if config.self_chat_partner_bot_id and sender_id == config.self_chat_partner_bot_id:
                    logger.warning(
                        "SELF_CHAT_PARTNER_BOT_ID equals this bot id (%s). Check your .env.* configuration.",
                        sender_id,
                    )

                user = await session.scalar(select(DbUser).where(DbUser.telegram_id == sender_id))
                if not user:
                    user = DbUser(
                        telegram_id=sender_id,
                        telegram_username=f"bot_{sender_id}",
                        first_name="Bot",
                        last_name=None,
                    )
                    session.add(user)
                    await session.flush()

                await set_user_preference(session, user.id, LAST_CHAT_ID_KEY, str(chat_id))

                msg = DbMessage(
                    message_telegram_id=telegram_message_id,
                    role=MessageRole.user,
                    text=text,
                    user_id=user.id,
                )
                if created_at_ts is not None:
                    msg.created_at_ts = int(created_at_ts)
                session.add(msg)

                logger.info(
                    "Wrote message to other bot DB as user: sender_telegram_id=%s user_id=%s text=%s...",
                    sender_id,
                    user.id,
                    text[:30],
                )
    except Exception as exc:
        logger.error("Failed to write to other bot's DB: %s", exc, exc_info=True)


async def reset_self_chat_user_in_other_bot_db(*, chat_id: int, start: bool, wipe: bool) -> None:
    session_pool = _get_other_bot_session_pool()
    if not session_pool:
        logger.warning("OTHER_BOT_DB_URL not configured, skipping other-bot reset")
        return

    sender_id = self_bot_telegram_id()
    if not sender_id:
        logger.warning("Could not resolve sender bot id from token; skipping other-bot reset")
        return

    async with session_pool() as session:
        async with session.begin():
            user_ids_to_clean: list[int] = []

            user = await session.scalar(select(DbUser).where(DbUser.telegram_id == sender_id))
            if not user:
                user = DbUser(
                    telegram_id=sender_id,
                    telegram_username=f"bot_{sender_id}",
                    first_name="Bot",
                    last_name=None,
                )
                session.add(user)
                await session.flush()
            user_ids_to_clean.append(user.id)

            if config.self_chat_partner_bot_id:
                legacy_user = await session.scalar(
                    select(DbUser).where(DbUser.telegram_id == config.self_chat_partner_bot_id)
                )
                if legacy_user:
                    user_ids_to_clean.append(legacy_user.id)

            await set_user_preference(session, user.id, LAST_CHAT_ID_KEY, str(chat_id))

            if wipe:
                await session.execute(
                    delete(DbMessage).where(DbMessage.user_id.in_(user_ids_to_clean))
                )
                await session.execute(
                    delete(PersonaState).where(PersonaState.user_id.in_(user_ids_to_clean))
                )
                await session.execute(
                    delete(UserQuest).where(UserQuest.user_id.in_(user_ids_to_clean))
                )
                await session.execute(delete(Task).where(Task.user_id.in_(user_ids_to_clean)))
                await session.execute(
                    delete(UserMute).where(UserMute.user_id.in_(user_ids_to_clean))
                )
                if config.self_chat_partner_bot_id:
                    _wipe_instance_user_files(
                        bot_id=config.self_chat_partner_bot_id, user_ids=user_ids_to_clean
                    )

            await session.execute(
                delete(UserPreference)
                .where(UserPreference.user_id.in_(user_ids_to_clean))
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
                .where(UserPreference.user_id.in_(user_ids_to_clean))
                .where(UserPreference.key.like(f"{SELF_CHAT_INTRO_SENT_PREFIX}%"))
            )
            await session.execute(
                delete(UserPreference)
                .where(UserPreference.user_id.in_(user_ids_to_clean))
                .where(UserPreference.key.like(f"{SELF_CHAT_NUDGE10_SENT_PREFIX}%"))
            )
            await session.execute(
                delete(UserPreference)
                .where(UserPreference.user_id.in_(user_ids_to_clean))
                .where(UserPreference.key.like(f"{SELF_CHAT_NUDGE20_SENT_PREFIX}%"))
            )

            if start:
                await set_user_preference(session, user.id, SELF_CHAT_STARTED_KEY, "true")

            for uid in user_ids_to_clean:
                row = await session.get(DbUser, uid)
                if not row:
                    continue
                row.processing_started_at_ts = None
                row.last_updated_at_ts = None
