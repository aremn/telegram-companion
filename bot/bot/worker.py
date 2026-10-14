import asyncio
import logging
from datetime import UTC, datetime

from aiogram import Bot
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from bot.bot.handlers.message import reply
from shared.models import User
from shared.storage import Storage

logger = logging.getLogger(__name__)

DEBOUNCE_SLEEP_SECONDS = 1


async def process_generation_tasks(
    bot: Bot, session_pool: async_sessionmaker[AsyncSession], storage: Storage
):
    while True:
        try:
            user_ids_to_process = []
            async with session_pool() as session, session.begin():
                now_ts = int(datetime.now(UTC).timestamp())

                users = await session.execute(
                    select(User).where(
                        (
                            (User.processing_started_at_ts.is_(None))
                            | (User.processing_started_at_ts <= User.last_updated_at_ts)
                        ),
                        now_ts > User.last_updated_at_ts + DEBOUNCE_SLEEP_SECONDS,
                    )
                )
                users = users.scalars().all()
                user_ids_to_process = [user.id for user in users]
                if user_ids_to_process:
                    await session.execute(
                        update(User)
                        .where(User.id.in_(user_ids_to_process))
                        .values(processing_started_at_ts=now_ts)
                    )

            for user_id in user_ids_to_process:
                logger.info(f"Processing user {user_id}")
                asyncio.create_task(reply(bot, session_pool, storage, user_id))

        except Exception as e:
            logger.error(f"Error in task processing loop: {e}")
        finally:
            await asyncio.sleep(0.2)
