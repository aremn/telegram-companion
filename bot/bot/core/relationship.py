from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

from aiogram import Bot
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.llm import analyze_quest_completion, analyze_relationship_change
from bot.llm.response_model import ActionAnswerText, ActionAnswerVoice, Response
from shared.models import Message as DbMessage
from shared.models import (
    Mood,
    PersonaState,
    Quest,
    QuestStatus,
    RelationshipStage,
    UserQuest,
)
from shared.persona import format_persona_name, load_persona_profile
from shared.user_state import get_user_preferences

logger = logging.getLogger(__name__)


def _safe_user_id(user) -> int:
    identity = sa_inspect(user).identity
    if not identity:
        raise ValueError("User has no ORM identity")
    return int(identity[0])


def _safe_user_telegram_id(user) -> int | None:
    try:
        value = user.__dict__.get("telegram_id")
    except Exception:
        return None
    if value is None:
        return None
    try:
        return int(value)
    except Exception:
        return None


async def send_achievement_notifications(
    bot: Bot,
    chat_id: int,
    completed_quests: list[Quest],
    session: AsyncSession,
) -> None:
    for quest in completed_quests:
        achievement_text = (
            f"🏆 *Достижение разблокировано!*\n\n{quest.achievement_name}\n_{quest.title}_"
        )
        try:
            await bot.send_message(
                chat_id=chat_id,
                text=achievement_text,
                parse_mode="Markdown",
            )
            await asyncio.sleep(0.5)
        except Exception as exc:
            logger.error("Failed to send achievement notification: %s", exc)


def _cap_positive_delta(value: int, avg_score: float) -> int:
    if value <= 0:
        return value
    if avg_score < 45:
        return min(value, 1)
    if avg_score < 65:
        return min(value, 2)
    return min(value, 3)


def _tune_relationship_deltas(
    delta: object,
    current_closeness: int,
    current_trust: int,
    current_affection: int,
) -> tuple[int, int, int]:
    avg_score = (current_closeness + current_trust + current_affection) / 3
    closeness_delta = _cap_positive_delta(int(getattr(delta, "closeness_delta", 0)), avg_score)
    trust_delta = _cap_positive_delta(int(getattr(delta, "trust_delta", 0)), avg_score)
    affection_delta = _cap_positive_delta(int(getattr(delta, "affection_delta", 0)), avg_score)
    return closeness_delta, trust_delta, affection_delta


def _calculate_relationship_stage(closeness: int, trust: int, affection: int) -> RelationshipStage:
    avg = (closeness + trust + affection) / 3
    if avg >= 85:
        return RelationshipStage.romantic
    if avg >= 65:
        return RelationshipStage.close_friend
    if avg >= 45:
        return RelationshipStage.friend
    if avg >= 25:
        return RelationshipStage.acquaintance
    return RelationshipStage.stranger


def calculate_relationship_stage(closeness: int, trust: int, affection: int) -> RelationshipStage:
    return _calculate_relationship_stage(closeness, trust, affection)


def _quest_reward_multiplier(stage: RelationshipStage) -> float:
    if stage in (RelationshipStage.stranger, RelationshipStage.acquaintance):
        return 0.5
    if stage == RelationshipStage.friend:
        return 0.75
    return 1.0


def _scale_quest_reward(value: int, multiplier: float) -> int:
    if value <= 0:
        return value
    scaled = int(round(value * multiplier))
    return max(1, scaled)


async def update_relationship_after_response(
    *,
    user,
    last_user_message: DbMessage,
    response: Response,
    session: AsyncSession,
) -> list[Quest]:
    user_id = _safe_user_id(user)
    telegram_id = _safe_user_telegram_id(user) or user_id
    user_text = last_user_message.text or "[медиа]"

    assistant_texts: list[str] = []
    for action in response.actions:
        if isinstance(action, ActionAnswerText):
            assistant_texts.append(action.text)
        elif isinstance(action, ActionAnswerVoice):
            assistant_texts.append(action.text)

    if not assistant_texts:
        return []

    assistant_text = " ".join(assistant_texts)

    persona_state = await session.scalar(
        select(PersonaState).where(PersonaState.user_id == user_id)
    )
    if not persona_state:
        persona_state = PersonaState(
            user_id=user_id,
            current_mood=Mood.neutral,
            energy_level=5,
            closeness=5,
            trust=5,
            affection=5,
            relationship_stage=RelationshipStage.stranger,
        )
        session.add(persona_state)
        try:
            await session.commit()
        except Exception:
            logger.exception(
                "Failed to initialize PersonaState for user %s",
                telegram_id,
            )
            await session.rollback()
            return []

    preferences = await get_user_preferences(session, user_id)
    persona_profile = load_persona_profile(preferences)
    persona_name = format_persona_name(persona_profile)

    delta = await analyze_relationship_change(
        last_user_message=user_text,
        assistant_response=assistant_text,
        current_closeness=persona_state.closeness,
        current_trust=persona_state.trust,
        current_affection=persona_state.affection,
        persona_name=persona_name,
    )

    original_deltas = (
        delta.closeness_delta,
        delta.trust_delta,
        delta.affection_delta,
    )
    closeness_delta, trust_delta, affection_delta = _tune_relationship_deltas(
        delta,
        persona_state.closeness,
        persona_state.trust,
        persona_state.affection,
    )
    if (closeness_delta, trust_delta, affection_delta) != original_deltas:
        logger.info(
            "Adjusted relationship deltas for user %s: %s -> %s",
            telegram_id,
            original_deltas,
            (closeness_delta, trust_delta, affection_delta),
        )

    old_closeness = persona_state.closeness
    old_trust = persona_state.trust
    old_affection = persona_state.affection

    persona_state.closeness = max(0, min(100, persona_state.closeness + closeness_delta))
    persona_state.trust = max(0, min(100, persona_state.trust + trust_delta))
    persona_state.affection = max(0, min(100, persona_state.affection + affection_delta))

    old_stage = persona_state.relationship_stage
    new_stage = _calculate_relationship_stage(
        persona_state.closeness,
        persona_state.trust,
        persona_state.affection,
    )
    if new_stage != old_stage:
        persona_state.relationship_stage = new_stage
        logger.info(
            "Relationship stage changed for user %s: %s -> %s",
            telegram_id,
            old_stage.value,
            new_stage.value,
        )

    try:
        await session.commit()
    except Exception:
        logger.exception(
            "Failed to persist relationship metrics for user %s",
            telegram_id,
        )
        await session.rollback()
        return []

    logger.info(
        "Relationship updated for user %s: closeness %s>%s (%+d), trust %s>%s (%+d), affection %s>%s (%+d).",
        telegram_id,
        old_closeness,
        persona_state.closeness,
        closeness_delta,
        old_trust,
        persona_state.trust,
        trust_delta,
        old_affection,
        persona_state.affection,
        affection_delta,
    )

    completed_quests = await check_and_complete_quests(
        user=user,
        session=session,
        user_message=user_text,
        assistant_response=assistant_text,
    )
    try:
        await session.commit()
    except Exception:
        logger.exception(
            "Failed to persist quest updates for user %s",
            telegram_id,
        )
        await session.rollback()
        return []
    return completed_quests


async def check_and_complete_quests(
    *,
    user,
    session: AsyncSession,
    user_message: str,
    assistant_response: str,
) -> list[Quest]:
    user_id = _safe_user_id(user)
    telegram_id = _safe_user_telegram_id(user) or user_id

    persona_state = await session.scalar(
        select(PersonaState).where(PersonaState.user_id == user_id)
    )
    if not persona_state:
        return []

    current_stage = persona_state.relationship_stage

    available_user_quests = await session.scalars(
        select(UserQuest)
        .join(Quest)
        .where(UserQuest.user_id == user_id)
        .where(UserQuest.status.in_([QuestStatus.available, QuestStatus.in_progress]))
    )
    available_user_quests = list(available_user_quests)
    if not available_user_quests:
        await unlock_available_quests(user_id=user_id, current_stage=current_stage, session=session)
        return []

    quest_ids = [uq.quest_id for uq in available_user_quests]
    quests = await session.scalars(select(Quest).where(Quest.id.in_(quest_ids)))
    quests_map = {q.id: q for q in quests}

    quests_for_analysis = [
        {
            "quest_key": quests_map[uq.quest_id].quest_key,
            "title": quests_map[uq.quest_id].title,
            "trigger_hints": quests_map[uq.quest_id].trigger_hints,
        }
        for uq in available_user_quests
        if uq.quest_id in quests_map
    ]
    if not quests_for_analysis:
        return []

    preferences = await get_user_preferences(session, user_id)
    persona_profile = load_persona_profile(preferences)
    persona_name = format_persona_name(persona_profile)

    conversation_context = f"""Пользователь: {user_message}

{persona_name}: {assistant_response}"""

    analysis_result = await analyze_quest_completion(
        conversation_context=conversation_context,
        available_quests=quests_for_analysis,
    )

    completed_quests: list[Quest] = []
    current_ts = int(datetime.now(UTC).timestamp())

    for completion in analysis_result.completed_quests:
        quest = await session.scalar(select(Quest).where(Quest.quest_key == completion.quest_key))
        if not quest:
            continue

        user_quest = await session.scalar(
            select(UserQuest)
            .where(UserQuest.user_id == user_id)
            .where(UserQuest.quest_id == quest.id)
        )
        if not user_quest or user_quest.status == QuestStatus.completed:
            continue

        user_quest.status = QuestStatus.completed
        user_quest.completed_at_ts = current_ts
        user_quest.progress_notes = completion.evidence

        reward_multiplier = _quest_reward_multiplier(persona_state.relationship_stage)
        closeness_reward = _scale_quest_reward(quest.closeness_reward, reward_multiplier)
        trust_reward = _scale_quest_reward(quest.trust_reward, reward_multiplier)
        affection_reward = _scale_quest_reward(quest.affection_reward, reward_multiplier)

        persona_state.closeness = min(100, persona_state.closeness + closeness_reward)
        persona_state.trust = min(100, persona_state.trust + trust_reward)
        persona_state.affection = min(100, persona_state.affection + affection_reward)

        completed_quests.append(quest)
        logger.info(
            "Quest completed for user %s: %s. Evidence=%s",
            telegram_id,
            quest.quest_key,
            completion.evidence,
        )

    if completed_quests:
        new_stage = _calculate_relationship_stage(
            persona_state.closeness,
            persona_state.trust,
            persona_state.affection,
        )
        if new_stage != persona_state.relationship_stage:
            old_stage = persona_state.relationship_stage
            persona_state.relationship_stage = new_stage
            logger.info(
                "Stage upgraded after quest completion: %s -> %s",
                old_stage.value,
                new_stage.value,
            )

        await session.flush()
        await unlock_available_quests(
            user_id=user_id, current_stage=persona_state.relationship_stage, session=session
        )

    return completed_quests


async def unlock_available_quests(
    *,
    user_id: int,
    current_stage: RelationshipStage,
    session: AsyncSession,
) -> None:
    stage_order = [
        RelationshipStage.stranger,
        RelationshipStage.acquaintance,
        RelationshipStage.friend,
        RelationshipStage.close_friend,
        RelationshipStage.romantic,
    ]
    current_index = stage_order.index(current_stage)
    available_stages = stage_order[: current_index + 1]

    available_quests = await session.scalars(
        select(Quest).where(Quest.required_stage.in_(available_stages))
    )
    current_ts = int(datetime.now(UTC).timestamp())

    for quest in available_quests:
        existing = await session.scalar(
            select(UserQuest)
            .where(UserQuest.user_id == user_id)
            .where(UserQuest.quest_id == quest.id)
        )
        if existing:
            continue

        new_user_quest = UserQuest(
            user_id=user_id,
            quest_id=quest.id,
            status=QuestStatus.available,
        )
        new_user_quest.created_at_ts = current_ts
        session.add(new_user_quest)
        logger.info("Unlocked quest %s for user %s", quest.quest_key, user_id)

    await session.flush()
