"""Things that happen to one user at the same moment. Needs PostgreSQL."""

import asyncio
from types import SimpleNamespace

from sqlalchemy import select
from test_relationship import REPLY, FakeBot, quest
from test_workers import add_users, with_database

from bot.bot.core import relationship
from bot.bot.core.relationship import get_persona_state, unlock_quests, update_relationship
from bot.bot.handlers.message import create_user
from bot.llm.relationship import QuestCompletion, RelationshipDelta
from shared.models import Message, MessageRole, RelationshipStage, User, UserQuest


async def add_quest(pool):
    async with pool.begin() as session:
        session.add(quest("hello", RelationshipStage.stranger))


@with_database
async def test_two_quick_replies_reward_a_quest_once(pool, monkeypatch):
    [user_id] = await add_users(pool, 1)
    await add_quest(pool)

    async def analyze_change(*_):
        await asyncio.sleep(0.1)
        return RelationshipDelta(reasoning="", closeness_delta=1, trust_delta=1, affection_delta=1)

    async def analyze_quests(_, quests):
        await asyncio.sleep(0.1)
        return [QuestCompletion(quest_key=quest.quest_key, evidence="e") for quest in quests]

    monkeypatch.setattr(relationship, "analyze_relationship_change", analyze_change)
    monkeypatch.setattr(relationship, "analyze_quest_completion", analyze_quests)
    bot = FakeBot()

    async def exchange():
        async with pool() as session:
            user = await session.get_one(User, user_id)
            message = Message(role=MessageRole.user, text="Привет", user_id=user_id)
            await update_relationship(bot, 1, user, message, REPLY, session)

    await asyncio.gather(exchange(), exchange())

    assert len(bot.sent) == 1
    async with pool() as session:
        state = await get_persona_state(session, user_id)
        assert state.closeness == 5 + 1 + 1 + 5  # both messages, and half of the reward once


@with_database
async def test_quests_unlocked_twice_at_once_are_stored_once(pool, monkeypatch):
    [user_id] = await add_users(pool, 1)
    await add_quest(pool)
    async with pool() as first, pool() as second:
        await unlock_quests(first, user_id, RelationshipStage.stranger)
        waiting = asyncio.create_task(unlock_quests(second, user_id, RelationshipStage.stranger))
        await asyncio.sleep(0.2)
        await first.commit()
        await waiting
        await second.commit()
        assert len((await first.scalars(select(UserQuest))).all()) == 1


@with_database
async def test_a_shared_link_lets_everybody_in(pool, monkeypatch):
    async with pool.begin() as session:
        for telegram_id in (1, 2):
            sender = SimpleNamespace(id=telegram_id, username=None, first_name="U", last_name=None)
            await create_user(SimpleNamespace(from_user=sender), session, metrika_id="abc")
        assert (await session.scalars(select(User.metrika_id))).all() == ["abc", "abc"]
