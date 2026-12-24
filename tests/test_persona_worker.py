from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from google.genai import types
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from bot.bot import persona_worker
from bot.llm import activity, memory
from bot.llm.activity import Activity, current_activity
from shared.models import Base, Message, MessageRole, PersonaState, User

NOON = datetime(2026, 3, 1, 12, tzinfo=UTC)
NIGHT = datetime(2026, 3, 1, 2, tzinfo=UTC)
WALK = Activity(
    activity="гуляю",
    busy_level=2,
    status_note="Вышла за кофе.",
    mini_goal="дойти до парка",
    emotion_nuance="бодрая",
    place="набережная",
    people=["подруга Алина"],
)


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

    async def generate(*_):
        if error := next(replies):
            raise error
        return WALK

    monkeypatch.setattr(persona_worker, "generate_activity", generate)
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


async def test_the_next_activity_follows_the_last_one_and_is_never_made_up(pool, monkeypatch):
    user_id = await add_user(pool, 1, timedelta(hours=1))
    answers, prompts = iter([WALK.model_dump_json(), '{"activity": "сплю"}']), []

    async def generate_content(*, contents, **_):
        prompts.append(contents)
        content = types.Content(parts=[types.Part(text=next(answers))])
        return types.GenerateContentResponse(candidates=[types.Candidate(content=content)])

    models = SimpleNamespace(generate_content=generate_content)
    client = SimpleNamespace(aio=SimpleNamespace(models=models))
    monkeypatch.setattr(activity, "genai_client", client)
    await persona_worker.update_activities(pool, NOON)
    later = NOON + timedelta(hours=4)
    await persona_worker.update_activities(pool, later)

    assert "Предыдущее занятие" not in prompts[0]
    assert "началось 4 ч назад" in prompts[1]
    assert "Где: набережная" in prompts[1]
    assert "С кем: подруга Алина" in prompts[1]
    # The second answer was incomplete, so she is still walking, but not forever.
    assert current_activity(user_id, later).startswith("гуляю")
    assert current_activity(user_id, NOON + timedelta(days=3)) is None


def test_the_bot_does_not_write_first_at_night(monkeypatch):
    monkeypatch.setattr(persona_worker.random, "random", lambda: 0.0)
    assert persona_worker.next_ping(5, "Europe/London", NOON) > NOON
    assert persona_worker.next_ping(5, "Europe/London", NIGHT) is None
    assert persona_worker.next_ping(5, "Asia/Tokyo", NIGHT) is not None
