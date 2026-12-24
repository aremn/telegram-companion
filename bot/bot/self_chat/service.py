"""A conversation between two bots.

Telegram does not deliver messages of one bot to another. So each bot has the other one as a user
in its own database and also writes its replies into the database of the other.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from functools import cache

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from bot.bot.core.reset import wipe_user_conversation_state
from bot.bot.prefs import LAST_CHAT_ID_KEY
from shared.config import config
from shared.db import async_engine_kwargs
from shared.instance_paths import instance_bot_id
from shared.models import Message, MessageRole, User, UserPreference
from shared.self_chat import SELF_CHAT_PREFIX, SELF_CHAT_STARTED_KEY
from shared.sqlite_pragmas import configure_sqlite_pragmas_for_engine
from shared.user_state import get_user_preferences, set_user_preference


def missing_setting() -> str | None:
    if not config.self_chat_mode:
        return "BOT_SELF_CHAT_MODE"
    if not config.self_chat_partner_bot_id:
        return "SELF_CHAT_PARTNER_BOT_ID"
    if not config.other_bot_db_url:
        return "OTHER_BOT_DB_URL"
    return None


async def is_started(session: AsyncSession, user_id: int) -> bool:
    return (await get_user_preferences(session, user_id)).get(SELF_CHAT_STARTED_KEY) == "true"


async def started_partner(session: AsyncSession) -> User | None:
    partner = await session.scalar(
        select(User).where(User.telegram_id == config.self_chat_partner_bot_id)
    )
    return partner if partner and await is_started(session, partner.id) else None


async def start(session: AsyncSession, chat_id: int, *, fresh: bool = False) -> bool:
    """Return False if the bots are already talking. A fresh start forgets the old conversation."""
    if not fresh and await started_partner(session):
        return False
    await _set_both(session, chat_id, started=True, wipe=fresh)
    return True


async def stop(session: AsyncSession, chat_id: int) -> None:
    await _set_both(session, chat_id, started=False, wipe=False)


async def tell_partner(texts: list[str], chat_id: int) -> None:
    now = int(datetime.now(UTC).timestamp())
    async with _other_database() as other:
        me = await _get_or_create_bot(other, instance_bot_id())
        await set_user_preference(other, me.id, LAST_CHAT_ID_KEY, str(chat_id))
        for number, text in enumerate(texts):
            message = Message(role=MessageRole.user, text=text, user_id=me.id)
            message.created_at_ts = now + number
            other.add(message)


async def _set_both(session: AsyncSession, chat_id: int, *, started: bool, wipe: bool) -> None:
    me, partner = instance_bot_id(), config.self_chat_partner_bot_id
    # The other database goes first: if it is not available, nothing changes here either.
    async with _other_database() as other:
        await _set_up(other, me, chat_id, started=started, wipe=wipe, owner=partner)
    await _set_up(session, partner, chat_id, started=started, wipe=wipe, owner=me)
    await session.commit()


async def _set_up(
    session: AsyncSession, bot_id: int, chat_id: int, *, started: bool, wipe: bool, owner: int
) -> None:
    """Prepare the conversation with a bot in the database of the owner, the bot it talks to."""
    user = await _get_or_create_bot(session, bot_id)
    if wipe:
        await wipe_user_conversation_state(session, user, bot_id=owner)
    user.processing_started_at_ts = None
    user.last_updated_at_ts = None
    await session.execute(
        delete(UserPreference).where(
            UserPreference.user_id == user.id,
            UserPreference.key.startswith(SELF_CHAT_PREFIX, autoescape=True),
        )
    )
    await set_user_preference(session, user.id, LAST_CHAT_ID_KEY, str(chat_id))
    if started:
        await set_user_preference(session, user.id, SELF_CHAT_STARTED_KEY, "true")


async def _get_or_create_bot(session: AsyncSession, bot_id: int) -> User:
    user = await session.scalar(select(User).where(User.telegram_id == bot_id))
    if user is None:
        user = User(
            telegram_id=bot_id,
            telegram_username=f"bot_{bot_id}",
            first_name="Bot",
            last_name=None,
        )
        session.add(user)
        await session.flush()
    return user


@asynccontextmanager
async def _other_database() -> AsyncIterator[AsyncSession]:
    async with _sessions(config.other_bot_db_url).begin() as session:
        yield session


@cache
def _sessions(url: str) -> async_sessionmaker[AsyncSession]:
    engine = create_async_engine(url, **async_engine_kwargs(url))
    configure_sqlite_pragmas_for_engine(engine.sync_engine)
    return async_sessionmaker(engine, expire_on_commit=False)
