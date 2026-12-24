import asyncio
import logging
from datetime import UTC, datetime

from aiogram import Bot
from google.genai.types import Content, Part
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from bot.bot.core.actions import process_response
from bot.bot.core.messaging import get_last_message
from bot.llm import generate_response
from bot.llm.preprocessors_genai import build_history
from shared.models import MessageRole, Task, TaskStatus
from shared.models import User as DbUser
from shared.storage import Storage
from shared.user_state import is_user_muted

logger = logging.getLogger(__name__)


async def claim_task(session_pool: async_sessionmaker[AsyncSession], now_ts: int) -> int | None:
    """Take one due task. A task is started once: after a crash it is not sent again."""
    due = (
        select(Task.id)
        .where(
            Task.status == TaskStatus.pending,
            Task.executed_at_ts.is_(None),
            Task.scheduled_at_ts <= now_ts,
        )
        .order_by(Task.scheduled_at_ts)
        .limit(1)
        .with_for_update(skip_locked=True)
        .scalar_subquery()
    )
    async with session_pool.begin() as session:
        return await session.scalar(
            update(Task)
            .where(Task.id == due)
            .values(executed_at_ts=now_ts)
            .returning(Task.id)
            .execution_options(synchronize_session=False)
        )


async def execute_task(
    task_id: int, bot: Bot, session_pool: async_sessionmaker[AsyncSession], storage: Storage
) -> None:
    error = None
    try:
        status = await _send(task_id, bot, session_pool, storage)
    except Exception as exc:
        logger.exception("Task %s failed", task_id)
        status, error = TaskStatus.failed, str(exc)
    async with session_pool.begin() as session:
        await session.execute(
            update(Task).where(Task.id == task_id).values(status=status, error_message=error)
        )
    logger.info("Task %s: %s", task_id, status.value)


async def _send(
    task_id: int, bot: Bot, session_pool: async_sessionmaker[AsyncSession], storage: Storage
) -> TaskStatus:
    async with session_pool() as session:
        task = await session.get_one(Task, task_id)
        user = await session.get_one(DbUser, task.user_id)
        if await is_user_muted(session, user.id):
            return TaskStatus.cancelled
        await session.refresh(user, attribute_names=["messages"])
        last = await get_last_message(user.id, MessageRole.user, session)
        messages = await build_history(user, storage)
        messages.append(Content(role="user", parts=[Part(text=f"[INTERNAL TASK] {task.prompt}")]))
        response = await generate_response(messages=messages, user=user, session=session)
        errors = await process_response(response, bot, session, user, storage, last and last.id)
        await session.commit()
        if errors:
            raise errors[0]
    return TaskStatus.completed


async def process_pending_tasks(
    bot: Bot, session_pool: async_sessionmaker[AsyncSession], storage: Storage
) -> None:
    while task_id := await claim_task(session_pool, int(datetime.now(UTC).timestamp())):
        await execute_task(task_id, bot, session_pool, storage)


async def task_worker_loop(
    bot: Bot,
    session_pool: async_sessionmaker[AsyncSession],
    storage: Storage,
    check_interval: int = 60,
) -> None:
    logger.info("Task worker started (check interval: %ss)", check_interval)
    while True:
        try:
            await process_pending_tasks(bot, session_pool, storage)
        except Exception:
            logger.exception("Error in task worker")
        await asyncio.sleep(check_interval)


def start_task_worker(
    bot: Bot,
    session_pool: async_sessionmaker[AsyncSession],
    storage: Storage,
    check_interval: int = 60,
) -> asyncio.Task:
    return asyncio.create_task(task_worker_loop(bot, session_pool, storage, check_interval))
