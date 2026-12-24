"""Several workers on one database. Needs PostgreSQL, because the guarantees come from its locks."""

import asyncio
import os
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.types import Chat, Message
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from bot.bot import task_worker
from bot.bot.core.messaging import save_message
from bot.bot.core.reset import wipe_user_conversation_state
from bot.bot.core.turn import Turn, row
from bot.bot.task_worker import claim_task, process_pending_tasks
from bot.bot.worker import claim_users
from bot.llm.response_model import Response
from shared.models import Base, MessageRole, Task, TaskStatus, User
from shared.models import Message as SavedMessage
from tests.conftest import FakeBot, FakeStorage

NOW = 1_000_000


def with_database(test):
    def run(monkeypatch):
        async def main():
            engine = create_async_engine(os.environ["TEST_DATABASE_URL"], pool_size=20)
            try:
                async with engine.begin() as connection:
                    await connection.run_sync(Base.metadata.drop_all)
                    await connection.run_sync(Base.metadata.create_all)
                await test(async_sessionmaker(engine, expire_on_commit=False), monkeypatch)
            finally:
                await engine.dispose()

        asyncio.run(main())

    run.__name__ = test.__name__
    return run


async def add_users(pool, count, **values):
    async with pool.begin() as session:
        users = [
            User(telegram_id=i, telegram_username=None, first_name="U", last_name=None, **values)
            for i in range(1, count + 1)
        ]
        session.add_all(users)
        await session.flush()
        return [user.id for user in users]


async def receive(session, user_id):
    message = Message(
        message_id=1,
        date=datetime.now(UTC),
        chat=Chat(id=1, type="private"),
        text="Hello",
    )
    user = await session.get_one(User, user_id)
    await save_message(user, message, session, None, None, role=MessageRole.user)


async def add_tasks(pool, count, scheduled_at_ts=NOW - 5):
    [user_id] = await add_users(pool, 1)
    async with pool.begin() as session:
        session.add_all(
            Task(user_id=user_id, scheduled_at_ts=scheduled_at_ts, prompt=str(i))
            for i in range(count)
        )


@with_database
async def test_each_waiting_user_goes_to_one_worker(pool, _):
    ids = await add_users(pool, 30, last_updated_at_ts=NOW - 10)
    claims = await asyncio.gather(*(claim_users(pool, NOW) for _ in range(8)))
    assert sorted(user_id for claim in claims for user_id in claim) == sorted(ids)


@with_database
async def test_user_is_claimed_again_only_after_a_new_message(pool, _):
    [user_id] = await add_users(pool, 1, last_updated_at_ts=NOW - 10)
    assert await claim_users(pool, NOW) == [user_id]
    assert await claim_users(pool, NOW + 5) == []
    sent_at = int(time.time())
    async with pool.begin() as session:
        await receive(session, user_id)
    assert await claim_users(pool, sent_at) == []  # the user may still be typing
    assert await claim_users(pool, sent_at + 5) == [user_id]


@with_database
async def test_message_saved_just_after_a_claim_is_answered(pool, _):
    [user_id] = await add_users(pool, 1, last_updated_at_ts=NOW)
    now = int(time.time())
    # The message was received before the claim but is committed after it.
    assert await claim_users(pool, now + 10) == [user_id]
    async with pool.begin() as session:
        await receive(session, user_id)
    assert await claim_users(pool, now + 20) == [user_id]


@with_database
async def test_each_task_goes_to_one_worker(pool, _):
    await add_tasks(pool, 10)
    claims = await asyncio.gather(*(claim_task(pool, NOW) for _ in range(20)))
    claimed = [task_id for task_id in claims if task_id]
    assert len(claimed) == len(set(claimed))
    while task_id := await claim_task(pool, NOW):
        claimed.append(task_id)
    assert len(claimed) == len(set(claimed)) == 10


@with_database
async def test_future_task_waits(pool, _):
    await add_tasks(pool, 1, scheduled_at_ts=NOW + 1)
    assert await claim_task(pool, NOW) is None


@with_database
async def test_failed_task_does_not_stop_the_others(pool, monkeypatch):
    await add_tasks(pool, 3)
    sent = []

    async def generate(messages, **_):
        text = messages[-1].parts[0].text
        if text.endswith("1"):
            raise RuntimeError("model is down")
        return text

    async def send(response, *_):
        sent.append(response)
        return [RuntimeError("the user blocked the bot")] if response.endswith("2") else []

    monkeypatch.setattr(task_worker, "generate_response", generate)
    monkeypatch.setattr(task_worker, "process_response", send)
    workers = [process_pending_tasks(SimpleNamespace(), pool, SimpleNamespace()) for _ in range(3)]
    await asyncio.gather(*workers)

    assert sorted(sent) == ["[INTERNAL TASK] 0", "[INTERNAL TASK] 2"]
    async with pool() as session:
        tasks = {task.prompt: task for task in await session.scalars(select(Task))}
    assert tasks["1"].status is TaskStatus.failed
    assert tasks["1"].error_message == "model is down"
    assert tasks["2"].status is TaskStatus.failed
    assert tasks["2"].error_message == "the user blocked the bot"
    assert tasks["0"].status is TaskStatus.completed


pytestmark = pytest.mark.skipif(
    "TEST_DATABASE_URL" not in os.environ, reason="set TEST_DATABASE_URL to a PostgreSQL database"
)


@with_database
async def test_a_task_is_done_after_an_edit_but_not_after_the_memory_is_cleared(pool, monkeypatch):
    await add_tasks(pool, 2)
    bot, edited = FakeBot(), False

    async def generate(**_):
        nonlocal edited
        async with pool.begin() as session:
            if edited:
                await wipe_user_conversation_state(session, await session.scalar(select(User)))
            else:
                await session.execute(delete(SavedMessage))
                edited = True
                return Response(actions=[{"type": "answer_text", "text": "after an edit"}])
        return Response(actions=[{"type": "answer_text", "text": "after clearing"}])

    async with pool.begin() as session:
        await receive(session, await session.scalar(select(User.id)))
    monkeypatch.setattr(task_worker, "generate_response", generate)
    monkeypatch.setattr(task_worker, "build_history", AsyncMock(return_value=[]))
    await process_pending_tasks(bot, pool, FakeStorage())
    assert bot.sent == [("send_message", "after an edit")]


@with_database
async def test_clearing_waits_for_the_message_that_is_being_saved(pool, _):
    [user_id] = await add_users(pool, 1)
    async with pool.begin() as session:
        await receive(session, user_id)

    async def clear():
        async with pool.begin() as session:
            await wipe_user_conversation_state(session, await session.get_one(User, user_id))

    async with pool.begin() as session:
        user = await session.get_one(User, user_id)
        said = await session.scalar(select(SavedMessage))
        await Turn(FakeBot(), session, user, FakeStorage(), 1, row(said)).say("reply")
        clearing = asyncio.create_task(clear())
        await asyncio.sleep(0.3)
        assert not clearing.done()
    await clearing
    async with pool() as session:
        assert await session.scalar(select(SavedMessage)) is None
