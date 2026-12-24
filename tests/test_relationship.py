"""What one exchange changes: the scores, the stage and the quests."""

from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from bot.bot.core import relationship
from bot.bot.core.relationship import get_persona_state, unlock_quests, update_relationship
from bot.llm.relationship import QuestCompletion, RelationshipDelta
from bot.llm.response_model import Response
from shared.models import (
    Base,
    Message,
    MessageRole,
    Quest,
    QuestCategory,
    QuestStatus,
    RelationshipStage,
    User,
    UserQuest,
)

REPLY = Response(type="return_response", actions=[{"type": "answer_text", "text": "Привет"}])


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, *, chat_id, text, parse_mode):
        self.sent.append(text)


@pytest.fixture
async def exchange(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        user = User(telegram_id=1, telegram_username=None, first_name="U", last_name=None)
        session.add_all([user, quest("hello", RelationshipStage.stranger)])
        session.add(quest("secret", RelationshipStage.acquaintance))
        await session.commit()
        bot = FakeBot()
        offered = []

        async def run(delta=0, completed=()):
            async def analyze_change(*_):
                if isinstance(delta, Exception):
                    raise delta
                return RelationshipDelta(
                    reasoning="", closeness_delta=delta, trust_delta=delta, affection_delta=delta
                )

            async def analyze_quests(_, quests):
                offered.append({quest.quest_key for quest in quests})
                return [QuestCompletion(quest_key=key, evidence="e") for key in completed]

            monkeypatch.setattr(relationship, "analyze_relationship_change", analyze_change)
            monkeypatch.setattr(relationship, "analyze_quest_completion", analyze_quests)
            message = Message(role=MessageRole.user, text="Я Петя", user_id=user.id)
            await update_relationship(bot, 1, user, message, REPLY, session)
            return await get_persona_state(session, user.id)

        yield SimpleNamespace(run=run, bot=bot, session=session, user=user, offered=offered)
    await engine.dispose()


def quest(key, stage):
    return Quest(
        quest_key=key,
        title=key,
        description="d",
        achievement_name=key,
        category=QuestCategory.humor,
        trigger_hints="t",
        required_stage=stage,
        closeness_reward=10,
        trust_reward=10,
        affection_reward=10,
    )


async def test_one_message_moves_a_stranger_by_one_point_up_but_by_five_down(exchange):
    assert (await exchange.run(delta=5)).closeness == 6
    assert (await exchange.run(delta=-5)).closeness == 1
    assert (await exchange.run(delta=-5)).closeness == 0


@pytest.mark.parametrize(
    ("score", "stage"),
    [(24, "acquaintance"), (44, "friend"), (64, "close_friend"), (84, "romantic")],
)
async def test_the_stage_follows_the_scores(exchange, score, stage):
    state = await get_persona_state(exchange.session, exchange.user.id)
    state.closeness = state.trust = state.affection = score
    assert (await exchange.run(delta=1)).relationship_stage == RelationshipStage[stage]


async def test_a_quest_is_rewarded_once_and_repeated_or_invented_keys_are_ignored(exchange):
    state = await exchange.run(completed=["hello", "hello", "secret", "invented"])
    assert state.closeness == 5 + 5  # half of the reward for a stranger
    assert exchange.offered == [{"hello"}]  # "secret" needs a closer stage
    assert len(exchange.bot.sent) == 1
    await exchange.run(completed=["hello"])
    assert len(exchange.bot.sent) == 1


async def test_quests_of_a_new_stage_are_unlocked_while_old_ones_are_open(exchange):
    state = await get_persona_state(exchange.session, exchange.user.id)
    state.closeness = state.trust = state.affection = 24
    await exchange.run(delta=1)
    assert exchange.offered == [{"hello", "secret"}]


async def test_unlocking_twice_adds_nothing(exchange):
    for _ in range(2):
        await unlock_quests(exchange.session, exchange.user.id, RelationshipStage.romantic)
    statuses = (await exchange.session.scalars(select(UserQuest.status))).all()
    assert statuses == [QuestStatus.available] * 2


async def test_a_failed_analysis_is_logged_and_changes_nothing(exchange, caplog):
    await exchange.run(delta=1)
    state = await exchange.run(delta=RuntimeError("model is gone"))
    assert state.closeness == 6
    assert "model is gone" in caplog.text
