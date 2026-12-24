"""Changes what the persona is doing every few hours. Sometimes this is a reason to write first."""

import asyncio
import logging
import random
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from bot.llm.memory import add_episode
from bot.llm.persona_activity import ActivityState, generate_activity_state
from shared.models import Message, MessageRole, PersonaState, Task, TaskStatus, User
from shared.persona import load_persona_profile
from shared.user_state import get_user_preferences

logger = logging.getLogger(__name__)

ACTIVITY_LASTS_SECONDS = (2 * 60 * 60, 4 * 60 * 60)
# Nobody sees the activity of a persona they do not talk to.
FORGOTTEN_AFTER = timedelta(days=3)
PING_DELAY_SECONDS = (180, 900)
PING_HOURS = range(9, 22)  # where the user lives


async def users_to_update(session: AsyncSession, now: datetime) -> list[int]:
    talked = select(Message.user_id).where(
        Message.role == MessageRole.user,
        Message.created_at_ts > int((now - FORGOTTEN_AFTER).timestamp()),
    )
    rows = await session.execute(
        select(User.id, PersonaState.last_updated_ts)
        .outerjoin(PersonaState, PersonaState.user_id == User.id)
        .where(User.timezone.is_not(None), User.id.in_(talked))
        .order_by(User.id)
    )
    return [
        user_id for user_id, updated in rows if updated is None or _is_over(user_id, updated, now)
    ]


def _is_over(user_id: int, updated_ts: int, now: datetime) -> bool:
    # The same user and time always give the same duration, so frequent checks do not shorten it.
    duration = random.Random(f"{user_id}:{updated_ts}").randint(*ACTIVITY_LASTS_SECONDS)
    return now.timestamp() >= updated_ts + duration


async def update_activity(session: AsyncSession, user_id: int, now: datetime) -> None:
    user = await session.get_one(User, user_id)
    state = await session.scalar(select(PersonaState).where(PersonaState.user_id == user_id))
    activity = await generate_activity_state(
        current_time=now,
        user_timezone=user.timezone,
        previous_state=_previous(state) if state else None,
        persona_profile=load_persona_profile(await get_user_preferences(session, user_id)),
    )
    if state is None:
        state = PersonaState(user_id=user_id)
        session.add(state)
    state.energy_level = activity.busy_level
    state.mood_reason = activity.activity
    state.last_day_summary = (
        f"{activity.status_note} | goal: {activity.mini_goal} | vibe: {activity.emotion_nuance}"
        f" | place: {activity.place} | people: {', '.join(activity.people) or 'одна'}"
    )
    state.last_updated_ts = int(now.timestamp())
    if ping_at := next_ping(activity.busy_level, user.timezone, now):
        session.add(
            Task(
                user_id=user_id,
                scheduled_at_ts=int(ping_at.timestamp()),
                prompt=_ping_prompt(activity),
                description="spontaneous_activity_ping",
                status=TaskStatus.pending,
            )
        )
    await session.commit()
    add_episode(user_id, {"ts": now.isoformat(), **activity.model_dump()})
    logger.info("User %s: the persona is now busy with %s", user_id, activity.activity)


def _previous(state: PersonaState) -> ActivityState:
    return ActivityState(
        activity=state.mood_reason or "ничего особенного",
        busy_level=state.energy_level,
        status_note=state.last_day_summary or "без деталей",
    )


def next_ping(busy_level: int, timezone: str, now: datetime) -> datetime | None:
    """When to write first, if at all. A busy persona does it less often, and nobody is woken up."""
    probability = 0.05 if busy_level >= 8 else 0.25 if busy_level <= 3 else 0.2
    if random.random() >= probability:
        return None
    moment = now + timedelta(seconds=random.randint(*PING_DELAY_SECONDS))
    return moment if moment.astimezone(ZoneInfo(timezone)).hour in PING_HOURS else None


def _ping_prompt(activity: ActivityState) -> str:
    return (
        "Короткий живой пинг без повода (1 сообщение). "
        "Начни с вопроса как дела и чем он сейчас занят. "
        "Если уже задавала такой вопрос совсем недавно, замени на короткую нейтральную версию. "
        "Сейчас не рассказывай, чем ты занята, и не отправляй второе сообщение (без wait). "
        f"Твое текущее занятие (на потом): {activity.activity}. "
        f"Контекст занятия: {activity.status_note}. "
        f"Занятость: {activity.busy_level}/10. "
        "После ответа пользователя, если он спросит «а ты?»/«а ты чем?» или если уместно, "
        "расскажи про это занятие. "
        "Учитывай последнее сообщение пользователя, оттолкнись от него если возможно. "
        "Не прыгай по локациям/делам: если продолжаешь прошлое, подчеркни это ('все еще', 'пока'). "
        "Пиши естественно и коротко, без оправданий что пишешь сама. "
        "Не создавай задач или напоминаний."
    )


async def update_activities(session_pool: async_sessionmaker[AsyncSession], now: datetime) -> None:
    async with session_pool() as session:
        user_ids = await users_to_update(session, now)
    for user_id in user_ids:
        try:
            async with session_pool() as session:
                await update_activity(session, user_id, now)
        except Exception:
            logger.exception("The activity for user %s was not updated", user_id)


async def persona_worker_loop(
    session_pool: async_sessionmaker[AsyncSession], check_interval_minutes: int
) -> None:
    while True:
        try:
            await update_activities(session_pool, datetime.now(UTC))
        except Exception:
            logger.exception("Error in persona worker")
        await asyncio.sleep(check_interval_minutes * 60)


def start_persona_worker(
    session_pool: async_sessionmaker[AsyncSession], check_interval_minutes: int = 20
) -> asyncio.Task[None]:
    return asyncio.create_task(persona_worker_loop(session_pool, check_interval_minutes))
