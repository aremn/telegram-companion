"""What the persona is doing. Its newest episode is the current activity until it is too old."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from google.genai import types
from pydantic import BaseModel, Field

from bot.llm.clients import genai_client
from bot.llm.gemini import raise_if_blocked
from bot.llm.memory import load_episodes
from bot.llm.models import CHAT_MODEL
from shared.persona import PersonaProfile, format_persona_identity

# Longer than any activity lasts. Nobody updates it while the user is silent for days.
CURRENT_FOR = timedelta(hours=5)


class Activity(BaseModel):
    activity: str = Field(description="Что именно делаю сейчас, одной короткой фразой.")
    busy_level: int = Field(description="1 = почти нет дел, 10 = завал, отвечаю на бегу.")
    status_note: str = Field(
        description="1-2 предложения: контекст, почему это занятие, сколько займет, что дальше."
    )
    mini_goal: str = Field(description="Что хочу успеть за 1-2 часа.")
    emotion_nuance: str = Field(description="Настроение одним словом или фразой.")
    place: str = Field(description="Где я физически: квартира, кухня, улица, метро, кафе.")
    people: list[str] = Field(description="С кем я: до 3 имен или ролей. Пусто, если рядом никого.")


class Episode(Activity):
    ts: datetime


def last_episode(user_id: int) -> Episode | None:
    episodes = load_episodes(user_id)
    return Episode.model_validate(episodes[-1]) if episodes else None


def current_activity(user_id: int, now: datetime) -> str | None:
    episode = last_episode(user_id)
    if episode is None or now - episode.ts > CURRENT_FOR:
        return None
    return f"{episode.activity}. {episode.status_note} Занятость: {episode.busy_level}/10."


async def generate_activity(
    now: datetime, timezone: str, persona: PersonaProfile, previous: Episode | None
) -> Activity:
    response = await genai_client.aio.models.generate_content(
        model=CHAT_MODEL,
        contents=_prompt(now, timezone, persona, previous),
        config=types.GenerateContentConfig(
            response_mime_type="application/json", response_schema=Activity, temperature=0.8
        ),
    )
    raise_if_blocked(response)
    return Activity.model_validate_json(response.text or "")


def _prompt(now: datetime, timezone: str, persona: PersonaProfile, previous: Episode | None) -> str:
    return f"""{format_persona_identity(persona)} Определи, что ты ДЕЛАЕШЬ прямо сейчас, как реальный человек.

КОНТЕКСТ:
- Текущее время: {now.astimezone(ZoneInfo(timezone)):%H:%M, %A}
- Timezone: {timezone}
{_previous(previous, now) if previous else ""}
Требования:
- Дела должны быть бытовыми: уборка, готовка, учеба/работа, дорога, магазин, встреча с кем-то, спорт, сон, прокрастинация в телефоне.
- Учитывай время суток (ночью скорее сплю/еду домой, утром собираюсь, днем могу работать/учиться, вечером встречаться или заниматься домом).
- Если тема сна уместна, формулируй как "пытаюсь уснуть/лежу в кровати", но не говори что ты спишь или в глубоком сне (ты отвечаешь на сообщения).
- Если логично, продолжай предыдущее занятие. Если сменилось место/занятие, объясни это в status_note (почему и как).
- Не делай резких скачков между локациями/делами в течение 1-2 часов.
- Добавь реалистичности: могу отвлечься на сериальчик, переписку, музыку, кофе.
- День недели/время упоминай только если это реально нужно по смыслу, не как наполнитель.

Примеры (о себе пиши в своем роде, мужском или женском):
- Утро будня: {{"activity": "ставлю кофе и разбираю посуду", "busy_level": 4, "status_note": "проснулась полчаса назад, готовлюсь к учебе, отвечаю на пары сообщений", "mini_goal": "дочистить кухню и сесть за конспект", "emotion_nuance": "сонная, но собранная", "place": "кухня", "people": []}}
- Вечер: {{"activity": "собираюсь выйти к подруге", "busy_level": 7, "status_note": "помыть голову и накраситься, хочу успеть к 20:00", "mini_goal": "успеть вызвать такси за 15 минут", "emotion_nuance": "предвкушение", "place": "ванная", "people": ["подруга Алина"]}}
- Ночь: {{"activity": "залипаю в телефоне в кровати", "busy_level": 2, "status_note": "не могу уснуть, смотрю тикток, скоро отрублюсь", "mini_goal": "через 20 минут закрыть телефон", "emotion_nuance": "расслабленная", "place": "кровать", "people": []}}"""


def _previous(episode: Episode, now: datetime) -> str:
    hours = round((now - episode.ts) / timedelta(hours=1))
    return f"""
Предыдущее занятие (началось {hours} ч назад):
- Занятие: {episode.activity}
- Занятость: {episode.busy_level}/10
- Контекст: {episode.status_note}
- Цель: {episode.mini_goal}
- Настроение: {episode.emotion_nuance}
- Где: {episode.place}
- С кем: {", ".join(episode.people) or "никого"}
"""
