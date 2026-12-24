import asyncio
import json
import logging
import random
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from bot.llm.persona_activity import ActivityState, generate_activity_state
from shared.instance_paths import episodes_dir, memories_dir
from shared.models import Mood, PersonaState, Task, TaskStatus, User
from shared.persona import load_persona_profile
from shared.user_state import get_user_preferences

logger = logging.getLogger(__name__)

ACTIVITY_MIN_INTERVAL_SECONDS = 2 * 60 * 60
ACTIVITY_MAX_INTERVAL_SECONDS = 4 * 60 * 60
ACTIVITY_PING_PROBABILITY = 0.2
ACTIVITY_PING_DELAY_RANGE_SECONDS = (180, 900)
EPISODES_DIR = episodes_dir()
MAX_EPISODES = 30
MEMORIES_DIR = memories_dir()
MAX_MEMORIES = 20


def _build_previous_state(persona_state: PersonaState) -> ActivityState:
    return ActivityState(
        activity=persona_state.mood_reason or "ничего особенного",
        busy_level=persona_state.energy_level,
        status_note=persona_state.last_day_summary or "без деталей",
        mini_goal="",
        emotion_nuance="",
        place="",
        people=[],
    )


def _compute_next_due_ts(user_id: int, last_updated_ts: int) -> int:
    rng = random.Random(f"{user_id}:{last_updated_ts}")
    return last_updated_ts + rng.randint(
        ACTIVITY_MIN_INTERVAL_SECONDS, ACTIVITY_MAX_INTERVAL_SECONDS
    )


def _should_refresh(persona_state: PersonaState, now_ts: int) -> tuple[bool, int]:
    last_ts = persona_state.last_updated_ts or 0
    due_ts = _compute_next_due_ts(persona_state.user_id, last_ts)
    return now_ts >= due_ts, due_ts


async def _append_episode(user_id: int, state: ActivityState, now_ts: int) -> None:
    path = EPISODES_DIR / f"{user_id}.json"

    def _write():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(existing, list):
                existing = []
        except OSError:
            existing = []
        except json.JSONDecodeError:
            existing = []

        entry = {
            "ts": datetime.fromtimestamp(now_ts, tz=UTC).isoformat(),
            "activity": state.activity,
            "busy_level": state.busy_level,
            "status_note": state.status_note,
            "mini_goal": state.mini_goal,
            "emotion_nuance": state.emotion_nuance,
            "place": state.place,
            "people": state.people,
        }
        existing.append(entry)
        existing = existing[-MAX_EPISODES:]

        try:
            path.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:
            logger.debug("Failed to write episodes for user %s: %s", user_id, exc)

    await asyncio.to_thread(_write)


async def _append_memory(user_id: int, state: ActivityState, now_ts: int) -> None:
    path = MEMORIES_DIR / f"{user_id}.json"

    def _write():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(existing, list):
                existing = []
        except OSError:
            existing = []
        except json.JSONDecodeError:
            existing = []

        entry = {
            "ts": datetime.fromtimestamp(now_ts, tz=UTC).isoformat(),
            "title": state.activity,
            "place": state.place,
            "people": state.people,
            "mood": state.emotion_nuance,
            "goal": state.mini_goal,
            "note": state.status_note,
        }
        existing.append(entry)
        existing = existing[-MAX_MEMORIES:]

        try:
            path.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:
            logger.debug("Failed to write memories for user %s: %s", user_id, exc)

    await asyncio.to_thread(_write)


async def _maybe_schedule_activity_ping(
    user: User,
    session: AsyncSession,
    state: ActivityState,
    now_ts: int,
) -> None:
    rng = random.Random(f"ping:{user.id}:{now_ts}")

    if state.busy_level >= 8:
        ping_prob = 0.05
    elif state.busy_level <= 3:
        ping_prob = 0.25
    else:
        ping_prob = ACTIVITY_PING_PROBABILITY

    if rng.random() > ping_prob:
        return

    delay_seconds = rng.randint(*ACTIVITY_PING_DELAY_RANGE_SECONDS)
    scheduled_at_ts = int((datetime.now(UTC) + timedelta(seconds=delay_seconds)).timestamp())
    prompt = (
        "Короткий живой пинг без повода (1 сообщение). "
        "Начни с вопроса как дела и чем он сейчас занят. "
        "Если уже задавала такой вопрос совсем недавно, замени на короткую нейтральную версию. "
        "Сейчас не рассказывай, чем ты занята, и не отправляй второе сообщение (без wait). "
        f"Твое текущее занятие (на потом): {state.activity}. "
        f"Контекст занятия: {state.status_note}. "
        f"Занятость: {state.busy_level}/10. "
        "После ответа пользователя, если он спросит «а ты?»/«а ты чем?» или если уместно, "
        "расскажи про это занятие. "
        "Учитывай последнее сообщение пользователя, оттолкнись от него если возможно. "
        "Не прыгай по локациям/делам: если продолжаешь прошлое, подчеркни это ('все еще', 'пока'). "
        "Пиши естественно и коротко, без оправданий что пишешь сама. "
        "Не создавай задач или напоминаний."
    )

    task = Task(
        user_id=user.id,
        scheduled_at_ts=scheduled_at_ts,
        prompt=prompt,
        description="spontaneous_activity_ping",
        status=TaskStatus.pending,
    )
    session.add(task)
    await session.flush()

    logger.info(
        "Scheduled activity ping task %s for user %s at %s (delay %ss)",
        task.id,
        user.telegram_id,
        scheduled_at_ts,
        delay_seconds,
    )


async def update_persona_state_for_user(
    user: User,
    session: AsyncSession,
) -> None:
    try:
        if not user.timezone:
            logger.debug(f"User {user.telegram_id} has no timezone, skipping")
            return

        result = await session.execute(select(PersonaState).where(PersonaState.user_id == user.id))
        persona_state = result.scalar_one_or_none()

        now_utc = datetime.now(UTC)
        now_ts = int(now_utc.timestamp())

        previous_state = _build_previous_state(persona_state) if persona_state else None

        if persona_state:
            should_refresh, due_ts = _should_refresh(persona_state, now_ts)
            if not should_refresh:
                next_iso = datetime.fromtimestamp(due_ts, tz=UTC).isoformat()
                logger.debug(
                    "Skipping activity refresh for user %s (next after %s / %s)",
                    user.telegram_id,
                    due_ts,
                    next_iso,
                )
                return

        logger.info(f"Generating new activity state for user {user.telegram_id}")
        preferences = await get_user_preferences(session, user.id)
        persona_profile = load_persona_profile(preferences)

        new_state = await generate_activity_state(
            current_time=now_utc,
            user_timezone=user.timezone,
            previous_state=previous_state,
            persona_profile=persona_profile,
        )

        if persona_state:
            persona_state.current_mood = Mood.neutral
            persona_state.energy_level = new_state.busy_level
            persona_state.mood_reason = new_state.activity
            persona_state.last_day_summary = f"{new_state.status_note} | goal: {new_state.mini_goal} | vibe: {new_state.emotion_nuance} | place: {new_state.place} | people: {', '.join(new_state.people) if new_state.people else 'одна'}"
            persona_state.last_updated_ts = now_ts
        else:
            persona_state = PersonaState(
                user_id=user.id,
                current_mood=Mood.neutral,
                energy_level=new_state.busy_level,
                mood_reason=new_state.activity,
                last_day_summary=(
                    f"{new_state.status_note} | goal: {new_state.mini_goal} | vibe: {new_state.emotion_nuance} | place: {new_state.place} | people: {', '.join(new_state.people) if new_state.people else 'одна'}"
                ),
                closeness=5,
                trust=5,
                affection=5,
            )
            persona_state.last_updated_ts = now_ts
            session.add(persona_state)

        await session.flush()
        await _append_episode(user.id, new_state, now_ts)

        mem_rng = random.Random(f"mem:{user.id}:{now_ts}")
        mem_prob = 0.35 if new_state.busy_level <= 6 else 0.15
        if mem_rng.random() < mem_prob:
            await _append_memory(user.id, new_state, now_ts)

        await _maybe_schedule_activity_ping(user, session, new_state, now_ts)
        await session.commit()

        logger.info(
            "Updated activity for user %s: %s (busy %s/10)",
            user.telegram_id,
            new_state.activity,
            new_state.busy_level,
        )

    except Exception as e:
        logger.error(f"Failed to update persona state for user {user.id}: {e}", exc_info=True)
        await session.rollback()


async def update_all_persona_states(session_maker: async_sessionmaker[AsyncSession]) -> None:
    async with session_maker() as session:
        result = await session.execute(select(User).where(User.timezone.is_not(None)))
        users = result.scalars().all()

        logger.info(f"Updating activity states for {len(users)} users")

        for user in users:
            await update_persona_state_for_user(user, session)


async def persona_worker_loop(
    session_maker: async_sessionmaker[AsyncSession],
    check_interval_minutes: int = 20,
) -> None:
    logger.info(f"Persona worker started (check every {check_interval_minutes} min)")

    wait_seconds = max(60, check_interval_minutes * 60)

    while True:
        try:
            await update_all_persona_states(session_maker)

            logger.info("Next persona check in %s minutes", check_interval_minutes)
            await asyncio.sleep(wait_seconds)

        except asyncio.CancelledError:
            logger.info("Persona worker cancelled")
            break
        except Exception as e:
            logger.error(f"Error in persona worker: {e}", exc_info=True)
            await asyncio.sleep(600)


def start_persona_worker(
    session_maker: async_sessionmaker[AsyncSession],
    check_interval_minutes: int = 20,
) -> asyncio.Task:
    task = asyncio.create_task(persona_worker_loop(session_maker, check_interval_minutes))
    return task
