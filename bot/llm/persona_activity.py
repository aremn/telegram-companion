import json
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from google.genai import types as genai_types
from pydantic import BaseModel, ConfigDict, Field

from bot.llm.clients import genai_client
from bot.llm.models import CHAT_MODEL
from shared.persona import (
    PersonaProfile,
    format_persona_identity,
)

logger = logging.getLogger(__name__)


class ActivityState(BaseModel):
    activity: str
    busy_level: int
    status_note: str
    mini_goal: str = ""
    emotion_nuance: str = ""
    place: str = ""
    people: list[str] = Field(default_factory=list)

    model_config = ConfigDict(frozen=True)


async def generate_activity_state(
    current_time: datetime,
    user_timezone: str,
    previous_state: ActivityState | None = None,
    persona_profile: PersonaProfile | None = None,
) -> ActivityState:
    logger.info(
        "generate_activity_state called with current_time=%s, timezone=%s",
        current_time,
        user_timezone,
    )

    user_tz = ZoneInfo(user_timezone)
    local_time = current_time.astimezone(user_tz)
    hour = local_time.hour
    time_str = local_time.strftime("%H:%M")
    day_of_week = local_time.strftime("%A")

    if 5 <= hour < 12:
        time_of_day = "утро"
    elif 12 <= hour < 17:
        time_of_day = "день"
    elif 17 <= hour < 22:
        time_of_day = "вечер"
    else:
        time_of_day = "ночь"

    previous_context = ""
    if previous_state:
        previous_context = f"""
            Предыдущее занятие (примерно час назад):
            - Чем была занята: {previous_state.activity}
            - Занятость: {previous_state.busy_level}/10
            - Контекст: {previous_state.status_note}
            - Цель: {previous_state.mini_goal}
            - Настроение: {previous_state.emotion_nuance}
            - Где: {previous_state.place}
            - С кем: {", ".join(previous_state.people) if previous_state.people else "одна"}
            """

    identity = format_persona_identity(persona_profile, include_age_suffix=True)

    prompt = f"""{identity} Определи, чем ты ЗАНЯТА прямо сейчас, как реальный человек.

            КОНТЕКСТ:
            - Текущее время: {time_str} ({time_of_day}), {day_of_week}
            - Timezone: {user_timezone}
            {previous_context}

            Требования:
            - Дела должны быть бытовыми: уборка, готовка, учеба/работа, дорога, магазин, встреча с кем-то, спорт, сон, прокрастинация в телефоне.
            - Учитывай время суток (ночью скорее сплю/еду домой, утром собираюсь, днем могу работать/учиться, вечером встречаться или заниматься домом).
            - Если тема сна уместна, формулируй как "пытаюсь уснуть/сонная/лежу в кровати", но не говори что ты спишь или в глубоком сне (ты отвечаешь на сообщения).
            - Если логично, продолжай то, что делала час назад. Если сменилось место/занятие, объясни это в status_note (почему и как).
            - Не делай резких скачков между локациями/делами в течение 1-2 часов.
            - Добавь реалистичности: могу отвлечься на сериальчик, переписку, музыку, кофе.
            - Уровень занятости: 1 = почти свободна, 10 = завал, отвечаю на бегу.
            - Придумай маленькую цель на ближайшие 1-2 часа (mini_goal) и легкий эмоциональный оттенок (emotion_nuance).
            - Укажи где ты физически (place: квартира, кафе, улица, транспорт) и с кем (people: список имен/ролей или пусто).
            - День недели/время упоминай только если это реально нужно по смыслу, не как наполнитель.

            Верни JSON строго в формате:
            {{
              "activity": "Коротко что именно делаю сейчас (одной фразой)",
              "busy_level": 1-10,
              "status_note": "1-2 предложения: контекст, почему этим занялась, сколько займет, что дальше",
              "mini_goal": "что хочу успеть за 1-2 часа",
              "emotion_nuance": "одно слово или фраза про настроение (напр. расслаблена, взвинчена, сонная)",
              "place": "где физически находишься (квартира, кухня, улица, метро, кафе...)",
              "people": ["имя/роль1", "имя/роль2"]  // список максимум из 3, если одна - просто одно значение, если одна - можно оставить список из одного или пустой
            }}

            Примеры:
            - Утро будня: {{"activity": "ставлю кофе и разбираю посуду", "busy_level": 4, "status_note": "проснулась полчаса назад, готовлюсь к учебе, отвечаю на пары сообщений", "mini_goal": "дочистить кухню и сесть за конспект", "emotion_nuance": "сонная, но собранная", "place": "кухня", "people": []}}
            - Вечер: {{"activity": "собираюсь выйти к подруге", "busy_level": 7, "status_note": "помыть голову и накраситься, хочу успеть к 20:00", "mini_goal": "успеть вызвать такси за 15 минут", "emotion_nuance": "предвкушение", "place": "ванная", "people": ["подруга Алина"]}}
            - Ночь: {{"activity": "залипаю в телефоне в кровати", "busy_level": 2, "status_note": "не могу уснуть, смотрю тикток, скоро отрублюсь", "mini_goal": "через 20 минут закрыть телефон", "emotion_nuance": "расслабленная", "place": "кровать", "people": []}}
            """

    response = await genai_client.aio.models.generate_content(
        model=CHAT_MODEL,
        contents=prompt,
        config=genai_types.GenerateContentConfig(
            response_mime_type="application/json",
            temperature=0.8,
        ),
    )

    text = response.text.strip()
    try:
        data = json.loads(text)
        return ActivityState(
            activity=data["activity"],
            busy_level=int(data["busy_level"]),
            status_note=data["status_note"],
            mini_goal=data["mini_goal"],
            emotion_nuance=data["emotion_nuance"],
            place=data.get("place", ""),
            people=list(data.get("people") or []),
        )
    except (json.JSONDecodeError, KeyError, ValueError) as e:
        logger.error(f"Failed to parse ActivityState from LLM response: {e}. Response: {text}")
        return ActivityState(
            activity="залипаю в телефоне",
            busy_level=3,
            status_note="ничего срочного, просто убиваю время",
            mini_goal="закончить скролл через 20 минут",
            emotion_nuance="расслабленная",
            place="кровать",
            people=[],
        )
