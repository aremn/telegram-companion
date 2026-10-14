import asyncio
import logging
from datetime import UTC, datetime

from aiogram import Bot
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from bot.bot.handlers.message import process_response
from bot.llm import generate_response
from bot.llm.preprocessors_genai import build_messages
from shared.models import Task, TaskStatus
from shared.models import User as DbUser
from shared.storage import Storage
from shared.user_state import is_user_muted

logger = logging.getLogger(__name__)


async def execute_task(
    task: Task,
    bot: Bot,
    session: AsyncSession,
    storage: Storage,
) -> None:
    try:
        user = await session.get(DbUser, task.user_id)
        if not user:
            raise ValueError(f"User {task.user_id} not found")
        if await is_user_muted(session, user.id):
            logger.info("User %s is muted; cancelling task %s", user.telegram_id, task.id)
            task.status = TaskStatus.cancelled
            task.executed_at_ts = int(datetime.now(UTC).timestamp())
            await session.commit()
            return

        logger.info(f"Executing task {task.id} for user {user.telegram_id}")

        from google.genai.types import Content, Part

        messages = await build_messages(user.messages, storage)

        messages.append(Content(role="user", parts=[Part(text=f"[INTERNAL TASK] {task.prompt}")]))

        response = await generate_response(
            messages=messages,
            user=user,
            session=session,
        )

        await process_response(response, bot, session, user, storage)

        task.status = TaskStatus.completed
        task.executed_at_ts = int(datetime.now(UTC).timestamp())
        await session.commit()

        logger.info(f"Task {task.id} completed successfully")

    except Exception as e:
        logger.error(f"Task {task.id} failed: {e}", exc_info=True)
        task.status = TaskStatus.failed
        task.error_message = str(e)
        task.executed_at_ts = int(datetime.now(UTC).timestamp())
        await session.commit()


async def process_pending_tasks(
    bot: Bot,
    session_pool: async_sessionmaker[AsyncSession],
    storage: Storage,
) -> None:
    async with session_pool() as session:
        now_ts = int(datetime.now(UTC).timestamp())

        tasks = await session.scalars(
            select(Task)
            .where(Task.status == TaskStatus.pending)
            .where(Task.scheduled_at_ts <= now_ts)
            .order_by(Task.scheduled_at_ts.asc())
        )

        for task in tasks:
            try:
                await execute_task(task, bot, session, storage)
            except Exception as e:
                logger.error(f"Failed to execute task {task.id}: {e}", exc_info=True)


async def task_worker_loop(
    bot: Bot,
    session_pool: async_sessionmaker[AsyncSession],
    storage: Storage,
    check_interval: int = 60,
) -> None:
    logger.info(f"Task worker started (check interval: {check_interval}s)")

    while True:
        try:
            await process_pending_tasks(bot, session_pool, storage)
        except Exception as e:
            logger.error(f"Error in task worker: {e}", exc_info=True)

        await asyncio.sleep(check_interval)


def start_task_worker(
    bot: Bot,
    session_pool: async_sessionmaker[AsyncSession],
    storage: Storage,
    check_interval: int = 60,
) -> asyncio.Task:
    task = asyncio.create_task(task_worker_loop(bot, session_pool, storage, check_interval))
    return task
