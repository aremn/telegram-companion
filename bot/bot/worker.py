import asyncio
import logging
from datetime import UTC, datetime

from aiogram import Bot
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from bot.bot.core.reply import reply
from shared.models import User
from shared.storage import Storage

logger = logging.getLogger(__name__)

DEBOUNCE_SLEEP_SECONDS = 1


async def claim_users(session_pool: async_sessionmaker[AsyncSession], now_ts: int) -> list[int]:
    """Take the users who wait for a reply. Of several workers, only one gets each user."""
    async with session_pool.begin() as session:
        claimed = await session.scalars(
            update(User)
            .where(
                User.processing_started_at_ts.is_(None),  # every new message clears it
                User.last_updated_at_ts + DEBOUNCE_SLEEP_SECONDS < now_ts,
            )
            .values(processing_started_at_ts=now_ts)
            .returning(User.id)
            .execution_options(synchronize_session=False)
        )
        return list(claimed)


async def process_generation_tasks(
    bot: Bot, session_pool: async_sessionmaker[AsyncSession], storage: Storage
) -> None:
    """Runs until it is cancelled, then finishes the replies in progress."""
    # The event loop keeps only weak references to tasks.
    replies: set[asyncio.Task[None]] = set()
    try:
        while True:
            try:
                now_ts = int(datetime.now(UTC).timestamp())
                for user_id in await claim_users(session_pool, now_ts):
                    logger.info("Processing user %s", user_id)
                    task = asyncio.create_task(reply(bot, session_pool, storage, user_id, now_ts))
                    replies.add(task)
                    task.add_done_callback(replies.discard)
            except Exception:
                logger.exception("Error in task processing loop")
            await asyncio.sleep(0.2)
    finally:
        # Nobody claims these users again until they write something new.
        if replies:
            logger.info("Finishing %d replies before the bot stops", len(replies))
            await asyncio.wait(replies)
