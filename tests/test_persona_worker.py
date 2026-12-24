from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from bot.bot import persona_worker
from bot.llm import memory
from bot.llm.persona_activity import ActivityState
from shared.models import Base, Message, MessageRole, PersonaState, User

NOON = datetime(2026, 3, 1, 12, tzinfo=UTC)
NIGHT = datetime(2026, 3, 1, 2, tzinfo=UTC)


@pytest.fixture
async def pool(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "EPISODES_DIR", tmp_path)
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'db').as_posix()}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def add_user(pool, telegram_id, wrote_ago):
    async with pool.begin() as session:
        user = User(telegram_id=telegram_id, telegram_username=None, first_name="U", last_name=None)
        user.timezone = "Europe/London"
        session.add(user)
        await session.flush()
        message = Message(role=MessageRole.user, text="hi", user_id=user.id)
        message.created_at_ts = int((NOON - wrote_ago).timestamp())
        session.add(message)
        return user.id


async def test_a_failure_for_one_user_does_not_stop_the_others(pool, monkeypatch):
    users = [await add_user(pool, number, timedelta(hours=1)) for number in range(3)]
    replies = iter([RuntimeError("model is down"), None, None])

    async def generate(**kwargs):
        if error := next(replies):
            raise error
        return ActivityState(activity="читаю", busy_level=5, status_note="дома")

    monkeypatch.setattr(persona_worker, "generate_activity_state", generate)
    await persona_worker.update_activities(pool, NOON)
    async with pool() as session:
        updated = await session.scalars(select(PersonaState.user_id).order_by(PersonaState.user_id))
        assert list(updated) == users[1:]


async def test_only_people_who_talk_to_the_bot_are_updated_and_not_too_often(pool):
    active = await add_user(pool, 1, timedelta(hours=1))
    await add_user(pool, 2, timedelta(days=30))
    async with pool.begin() as session:
        assert await persona_worker.users_to_update(session, NOON) == [active]
        state = PersonaState(user_id=active)
        session.add(state)
        state.last_updated_ts = int(NOON.timestamp())
        await session.flush()
        hours = [
            await persona_worker.users_to_update(session, NOON + timedelta(hours=h)) for h in (1, 5)
        ]
    assert hours == [[], [active]]


def test_the_bot_does_not_write_first_at_night(monkeypatch):
    monkeypatch.setattr(persona_worker.random, "random", lambda: 0.0)
    assert persona_worker.next_ping(5, "Europe/London", NOON) > NOON
    assert persona_worker.next_ping(5, "Europe/London", NIGHT) is None
    assert persona_worker.next_ping(5, "Asia/Tokyo", NIGHT) is not None
