"""How close the persona feels to a user: three scores, a stage they add up to, and quests."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from aiogram import Bot
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from bot.bot.core.messaging import formatted
from bot.llm import Response, analyze_quest_completion, analyze_relationship_change
from bot.llm.response_model import ActionAnswerText, ActionAnswerVoice
from shared.models import (
    Message,
    PersonaState,
    Quest,
    QuestStatus,
    RelationshipStage,
    User,
    UserQuest,
)
from shared.persona import load_persona_profile
from shared.user_state import get_user_preferences

logger = logging.getLogger(__name__)

STAGES = list(RelationshipStage)
STAGE_STARTS_AT = (0, 25, 45, 65, 85)


async def update_relationship(
    bot: Bot,
    chat_id: int,
    user: User,
    last_user_message: Message,
    response: Response,
    session: AsyncSession,
) -> None:
    """Runs after the reply was sent, so a failure is logged and must not stop the conversation."""
    try:
        async with session.begin_nested():  # a full rollback would also expire `user`
            completed = await _apply_exchange(user.id, last_user_message, response, session)
        await session.commit()
        for quest in completed:
            text, entities = formatted(
                f"🏆 **Достижение разблокировано!**\n\n{quest.achievement_name}\n\n_{quest.title}_"
            )
            await bot.send_message(chat_id=chat_id, text=text, entities=entities)
    except Exception:
        logger.exception("Relationship update failed for user %s", user.id)


async def get_persona_state(
    session: AsyncSession, user_id: int, *, lock: bool = False
) -> PersonaState:
    now = int(datetime.now(UTC).timestamp())
    await session.execute(
        insert(PersonaState)
        .values(user_id=user_id, created_at_ts=now, last_updated_ts=now)
        .on_conflict_do_nothing(index_elements=["user_id"])
    )
    query = select(PersonaState).where(PersonaState.user_id == user_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return (await session.scalars(query)).one()


async def unlock_quests(session: AsyncSession, user_id: int, stage: RelationshipStage) -> None:
    reached = STAGES[: STAGES.index(stage) + 1]
    known = select(UserQuest.quest_id).where(UserQuest.user_id == user_id)
    quest_ids = await session.scalars(
        select(Quest.id).where(Quest.required_stage.in_(reached), Quest.id.not_in(known))
    )
    now = int(datetime.now(UTC).timestamp())
    rows = [
        {
            "user_id": user_id,
            "quest_id": quest_id,
            "status": QuestStatus.available,
            "created_at_ts": now,
        }
        for quest_id in quest_ids
    ]
    if rows:  # /achievements may unlock the same quests at the same moment
        await session.execute(
            insert(UserQuest)
            .values(rows)
            .on_conflict_do_nothing(index_elements=["user_id", "quest_id"])
        )


async def _apply_exchange(
    user_id: int, last_user_message: Message, response: Response, session: AsyncSession
) -> list[Quest]:
    reply = " ".join(
        action.text
        for action in response.actions
        if isinstance(action, ActionAnswerText | ActionAnswerVoice)
    )
    if not reply:
        return []
    message = last_user_message.text or "[медиа]"
    # Two quick replies must not reward one quest twice or overwrite each other's scores.
    state = await get_persona_state(session, user_id, lock=True)
    preferences = await get_user_preferences(session, user_id)
    persona_name = load_persona_profile(preferences).name

    delta = await analyze_relationship_change(message, reply, state, persona_name)
    limit = _largest_gain(state)
    _change_scores(
        state,
        min(delta.closeness_delta, limit),
        min(delta.trust_delta, limit),
        min(delta.affection_delta, limit),
    )

    await unlock_quests(session, user_id, state.relationship_stage)
    completed = await _complete_quests(session, state, f"Пользователь: {message}", reply)
    await unlock_quests(session, user_id, state.relationship_stage)
    return completed


async def _complete_quests(
    session: AsyncSession, state: PersonaState, message: str, reply: str
) -> list[Quest]:
    rows = await session.scalars(
        select(UserQuest)
        .options(joinedload(UserQuest.quest))
        .where(
            UserQuest.user_id == state.user_id,
            UserQuest.status.in_([QuestStatus.available, QuestStatus.in_progress]),
        )
    )
    open_quests = {row.quest.quest_key: row for row in rows}
    if not open_quests:
        return []

    completed = []
    found = await analyze_quest_completion(
        f"{message}\n\nОтвет: {reply}", [row.quest for row in open_quests.values()]
    )
    for completion in found:
        # The model may repeat a key or invent one.
        row = open_quests.pop(completion.quest_key, None)
        if row is None:
            continue
        row.status = QuestStatus.completed
        row.completed_at_ts = int(datetime.now(UTC).timestamp())
        row.progress_notes = completion.evidence
        share = _reward_share(state.relationship_stage)
        _change_scores(
            state,
            round(row.quest.closeness_reward * share),
            round(row.quest.trust_reward * share),
            round(row.quest.affection_reward * share),
        )
        completed.append(row.quest)
        logger.info("Quest %s completed for user %s", row.quest.quest_key, state.user_id)
    return completed


def _change_scores(state: PersonaState, closeness: int, trust: int, affection: int) -> None:
    state.closeness = _clamp(state.closeness + closeness)
    state.trust = _clamp(state.trust + trust)
    state.affection = _clamp(state.affection + affection)
    average = _average(state)
    state.relationship_stage = STAGES[sum(average >= start for start in STAGE_STARTS_AT) - 1]


def _average(state: PersonaState) -> float:
    return (state.closeness + state.trust + state.affection) / 3


def _largest_gain(state: PersonaState) -> int:
    """One message moves strangers less than friends. Losses are not limited."""
    average = _average(state)
    return 1 if average < 45 else 2 if average < 65 else 3


def _reward_share(stage: RelationshipStage) -> float:
    if stage in (RelationshipStage.stranger, RelationshipStage.acquaintance):
        return 0.5
    return 0.75 if stage == RelationshipStage.friend else 1


def _clamp(score: int) -> int:
    return max(0, min(100, score))
