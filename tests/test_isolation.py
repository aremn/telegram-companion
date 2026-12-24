"""One user's conversation must not affect another user."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from bot.bot import persona_worker
from bot.bot.core.actions import process_action
from bot.llm import tool_execution
from bot.llm.activity import load_latest_activity
from bot.llm.response_model import ActionSetPreference, ToolGoogleSearch, ToolUserContext
from shared.models import Base, PersonaState, User
from shared.user_state import get_user_preferences


@pytest.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        yield session
    await engine.dispose()


@pytest.fixture
async def user(session):
    user = User(telegram_id=1, telegram_username=None, first_name="U", last_name=None)
    user.timezone = "Europe/Moscow"
    session.add(user)
    await session.flush()
    return user


@pytest.mark.parametrize(
    ("key", "stored"),
    [
        ("persona_name", True),
        ("last_chat_id", False),
        ("Persona_Reference_Dir", False),
        ("self_chat_started", False),
    ],
)
async def test_model_cannot_change_internal_preferences(session, user, key, stored):
    action = ActionSetPreference(type="set_preference", key=key, value="42")
    await process_action(action, None, session, user, None)
    assert await get_user_preferences(session, user.id) == ({key: "42"} if stored else {})


def test_activity_belongs_to_one_user(tmp_path):
    entry = {"ts": datetime.now(UTC).isoformat(), "activity": "reading", "busy_level": 2}
    (tmp_path / "2.json").write_text(json.dumps([entry]), encoding="utf-8")
    assert load_latest_activity(1, tmp_path) is None
    assert load_latest_activity(2, tmp_path).activity == "reading"


async def test_persona_state_is_created_after_a_reset(session, user, monkeypatch):
    async def generate(**_):
        return SimpleNamespace(
            activity="reading",
            busy_level=2,
            status_note="",
            mini_goal="",
            emotion_nuance="",
            place="",
            people=[],
        )

    async def skip(*_):
        pass

    monkeypatch.setattr(persona_worker, "generate_activity_state", generate)
    monkeypatch.setattr(persona_worker, "_append_episode", skip)
    await persona_worker.update_persona_state_for_user(user, session)
    assert (await session.scalar(select(PersonaState))).mood_reason == "reading"


async def test_tools_share_a_session_and_search_uses_the_query(session, user, monkeypatch):
    async def search(query):
        return f"found {query}"

    monkeypatch.setattr(tool_execution, "search_web", search)
    tools = [
        ToolUserContext(type="user_context"),
        ToolGoogleSearch(type="google_search", query="news"),
    ]
    context, found = await tool_execution.execute_tools(tools, user=user, session=session)
    assert json.loads(context["output"])["timezone"] == "Europe/Moscow"
    assert found["output"] == "found news"
