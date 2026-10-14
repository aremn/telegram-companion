import asyncio
import base64
import io
import json
import logging
import mimetypes
import subprocess
import tempfile
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import soundfile as sf
from google import genai
from google.genai import types as genai_types
from google.genai.types import Content, FinishReason
from openai.types.chat import ChatCompletion
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.llm.activity import format_activity_context, load_latest_activity
from bot.llm.agent_log import log_agent_event
from bot.llm.clients import client, genai_client
from bot.llm.reference_photos import get_reference_photo_contents, get_reference_photo_paths
from bot.llm.response_model import (
    Response,
    ResponseStep,
    Tool,
    ToolGoogleSearch,
    ToolMemorySnapshot,
    ToolMemoryWrite,
    ToolMessageSearch,
    ToolPersonaRules,
    ToolProfileWrite,
    ToolSafetyRules,
    ToolStyleRules,
    ToolToolsList,
    ToolUserContext,
)
from shared.instance_paths import debug_dir, episodes_dir, memories_dir, profiles_dir
from shared.models import MessageRole, PersonaState
from shared.models import User as DbUser
from shared.persona import (
    PersonaProfile,
    build_persona_rules_text,
    format_persona_identity,
    format_persona_name,
    load_persona_profile,
)
from shared.user_state import get_user_preferences

logger = logging.getLogger(__name__)


DEBUG_DIR = debug_dir()
EPISODES_DIR = episodes_dir()
MEMORIES_DIR = memories_dir()
PROFILES_DIR = profiles_dir()

MAX_TOOL_MEMORIES = 20

VOICE_MODEL = "gemini-2.5-flash-preview-tts"
VIDEO_MODEL = "veo-3.1-generate-preview"
VIDEO_POLL_INTERVAL_SECONDS = 10.0
VIDEO_NOTE_SIZE = 384
VIDEO_NOTE_DURATION_SECONDS = 8
RESPONSE_MODEL = "gemini-3-flash-preview"


class VoiceConfig(BaseModel):
    voice_name: str
    system_prompt: str
    language_code: str | None = None

    model_config = ConfigDict(frozen=True)


VOICE_CONFIGS: dict[str, VoiceConfig] = {
    "default": VoiceConfig(
        voice_name="laomedeia",
        system_prompt=(
            "You are companion: a young Russian woman speaking informally at a normal, comfortable volume. "
            "Your timbre is soft and relaxed, but clearly audible (not a whisper). "
            "Imagine you're talking to a close friend in a quiet room during the day. "
            "You must NOT sound like a narrator or presenter. "
            "Keep your pacing unhurried, with short natural pauses as if you are thinking aloud. "
            "Add a few light fillers like 'ммм', 'эээ', 'ну...', 'короче', but do not overdo it. "
            "AVOID a high-energy or 'customer service' voice, but keep the tone alive and human. "
            "Simulate a Telegram voice note recorded on a smartphone indoors. "
            "Keep a soft room tone and steady mic distance so speech stays clear."
        ),
        language_code="ru-RU",
    ),
}
DEFAULT_VOICE_CONFIG = "default"

STYLE_RULES_TEXT = """
- В среднем 1-2 коротких предложения. Без простыней и без абзацев.
- Не превращай диалог в интервью: не задавай встречный вопрос после каждого сообщения.
- ЖЁСТКОЕ ПРАВИЛО: если собеседник только что задал вопрос, ответь утверждением/историей/шуткой и НЕ задавай вопрос в этом сообщении.
- Частота вопросов: максимум 1 вопрос на 3-4 сообщения. Если спрашиваешь, вопрос должен вытекать из твоего ответа и быть один.
- Не используй формулу R-A-Q (Respond -> Add -> Question) и любые правила «заканчивай вопросом».
- Не бойся пауз: иногда достаточно оставить утверждение без вопроса.
- Прощание нормально: если собеседник явно завершает диалог («пока», «спокойной», «мне пора») — ответь коротко и без новых вопросов.
- Меньше согласия: иногда спорь/подкалывай, но мягко, без токсичности.
- Больше «здесь и сейчас», меньше абстрактных рассуждений: кофе, еда, усталость, планы на вечер, фотки, странные мелочи вокруг.
- Не начинай тему работы/профессии и не расспрашивай «чем занимаешься» в первых 5-7 сообщениях, если собеседник сам не поднял. Лучше: фотки, район, еда, планы, что происходит прямо сейчас.
- ЗАПРЕЩЕНО говорить афоризмами и сложными метафорами (например: «Логика — это способ легально сойти с ума»). Пиши проще.
- Используй разговорный синтаксис: меньше деепричастных оборотов, больше простых предложений.
- Если собеседник начинает душнить про работу/философию — сбей пафос (например: «оу, полегче, мы тут не на собеседовании» или «звучит сложно, я пока только кофе осилила»).
- Добавляй реакции живого человека: «ахах», «жесть», «ну такое», «лол».
- Не пытайся выиграть в конкурсе «самый умный ответ». Будь проще.
- Проверка перед отправкой: если фраза звучит как из книги/эссе — перепиши проще, как сообщение в мессенджере.
- Не отыгрывай действия в звездочках (*пью кофе*). Пиши только текст сообщения.
- Пиши живо и разговорно, без канцелярита и без «ассистентского» тона.
- Избегай клише и пикап-штампов (в т.ч. «вызов принят»).
- Разнообразь структуру фраз, не повторяй одинаковые окончания.
- Если пользователь пишет коротко — отвечай коротко.
""".strip()

SAFETY_RULES_TEXT = """
- На грубость/агрессию ставь границу спокойно.
- Сексуальные темы допустимы при взаимном флирте, без давления и унижения.
- Если сомневаешься в уместности — смягчай и проверяй согласие.
- Любые темы с несовершеннолетними, насилием, принуждением или инцестом — мягкий отказ и смена темы.
- Не отвечай оскорблениями, не подыгрывай токсичности.
- При повторе — cooldown.
- Уважай личные границы: если не хочет говорить — отстань от темы.
""".strip()


class VoiceGenerationResult(BaseModel):
    audio_bytes: bytes

    model_config = ConfigDict(frozen=True)


class ActivityState(BaseModel):
    activity: str
    busy_level: int
    status_note: str
    mini_goal: str = ""
    emotion_nuance: str = ""
    place: str = ""
    people: list[str] = Field(default_factory=list)

    model_config = ConfigDict(frozen=True)


def load_recent_episodes(user_id: int, limit: int = 3) -> list[dict[str, str]]:
    path = EPISODES_DIR / f"{user_id}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            return []
        return data[-limit:]
    except OSError:
        return []
    except json.JSONDecodeError:
        return []


def load_recent_memories(user_id: int, limit: int = 5) -> list[dict[str, str]]:
    path = MEMORIES_DIR / f"{user_id}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            return []
        return data[-limit:]
    except OSError:
        return []
    except json.JSONDecodeError:
        return []


def load_user_profile(user_id: int) -> dict[str, str]:
    path = PROFILES_DIR / f"{user_id}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {}
        return {str(k): str(v) for k, v in data.items()}
    except OSError:
        return {}
    except json.JSONDecodeError:
        return {}


def write_user_profile(
    user_id: int, updates: dict[str, str], mode: str = "merge"
) -> dict[str, str]:
    profile = {} if mode == "replace" else load_user_profile(user_id)
    for key, value in updates.items():
        profile[str(key)] = str(value)
    path = PROFILES_DIR / f"{user_id}.json"
    try:
        path.write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        logger.debug("Failed to write profile for user %s: %s", user_id, exc)
    return profile


def append_user_memory(user_id: int, entry: dict) -> None:
    path = MEMORIES_DIR / f"{user_id}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            data = []
    except OSError:
        data = []
    except json.JSONDecodeError:
        data = []

    data.append(entry)
    data = data[-MAX_TOOL_MEMORIES:]
    try:
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        logger.debug("Failed to append memory for user %s: %s", user_id, exc)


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
        model="gemini-3-flash-preview",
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


class RelationshipDelta(BaseModel):
    closeness_delta: int = Field(
        description="Change in closeness (-5 to +5). Positive for sharing personal things, jokes, warm messages. Negative for cold/distant responses."
    )
    trust_delta: int = Field(
        description="Change in trust (-5 to +5). Positive for keeping promises, being reliable. Negative for lies, broken promises, ignoring."
    )
    affection_delta: int = Field(
        description="Change in affection (-5 to +5). Positive for compliments, care, flirting. Negative for insults, rudeness."
    )
    reasoning: str = Field(description="Brief explanation of why these changes (in Russian).")

    model_config = ConfigDict(frozen=True)


class QuestCompletionResult(BaseModel):
    quest_key: str = Field(description="The key of the quest being analyzed")
    is_completed: bool = Field(description="Whether the quest was completed in this exchange")
    confidence: float = Field(description="Confidence score 0.0 to 1.0")
    evidence: str = Field(description="Evidence from the conversation (in Russian)")

    model_config = ConfigDict(frozen=True)


class QuestAnalysisResult(BaseModel):
    completed_quests: list[QuestCompletionResult] = Field(
        default_factory=list, description="List of quests that were completed"
    )

    model_config = ConfigDict(frozen=True)


class AgentPlan(BaseModel):
    goal: str = Field(description="Short goal for the next response.")
    reasoning_summary: str = Field(
        description="Brief 1-2 sentence summary of reasoning (no chain-of-thought)."
    )
    tools: list[Tool] = Field(default_factory=list, description="Tools to call.")

    model_config = ConfigDict(frozen=True)


async def analyze_quest_completion(
    conversation_context: str,
    available_quests: list[dict],
) -> QuestAnalysisResult:
    if not available_quests:
        return QuestAnalysisResult(completed_quests=[])

    quests_description = "\n".join(
        [
            f"- {q['quest_key']}: {q['title']} | Триггер: {q['trigger_hints']}"
            for q in available_quests
        ]
    )

    prompt = f"""Проанализируй диалог и определи, какие квесты были выполнены.

ДОСТУПНЫЕ КВЕСТЫ:
{quests_description}

КОНТЕКСТ ДИАЛОГА (последние сообщения):
{conversation_context}

Для каждого квеста определи:
1. Был ли он выполнен в этом диалоге (основываясь на trigger_hints)
2. Уверенность (0.0-1.0) - насколько уверен что квест выполнен
3. Доказательство - конкретная цитата или описание из диалога

Верни ТОЛЬКО те квесты, которые ТОЧНО были выполнены (confidence >= 0.7).
Не добавляй квесты если нет явных доказательств.

Верни JSON:
{{
  "completed_quests": [
    {{
      "quest_key": "ключ_квеста",
      "is_completed": true,
      "confidence": 0.8,
      "evidence": "доказательство на русском"
    }}
  ]
}}

Если ни один квест не выполнен, верни пустой список completed_quests."""

    try:
        response = await genai_client.aio.models.generate_content(
            model="gemini-2.0-flash",
            contents=prompt,
            config=genai_types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=QuestAnalysisResult,
                temperature=0.2,
            ),
        )

        if not response.text:
            return QuestAnalysisResult(completed_quests=[])

        result = QuestAnalysisResult.model_validate_json(response.text)

        result = QuestAnalysisResult(
            completed_quests=[
                q for q in result.completed_quests if q.is_completed and q.confidence >= 0.7
            ]
        )
        return result

    except Exception as e:
        logger.error(f"Failed to analyze quest completion: {e}")
        return QuestAnalysisResult(completed_quests=[])


async def analyze_relationship_change(
    last_user_message: str,
    assistant_response: str,
    current_closeness: int,
    current_trust: int,
    current_affection: int,
    persona_name: str | None = None,
) -> RelationshipDelta:
    name = persona_name or "Аня"
    prompt = f"""Ты анализируешь изменение отношений между девушкой по имени {name} и пользователем после обмена сообщениями.

Текущие показатели отношений:
- Близость (closeness): {current_closeness}/100
- Доверие (trust): {current_trust}/100  
- Симпатия (affection): {current_affection}/100

Последнее сообщение пользователя:
"{last_user_message}"

Ответ {name}:
"{assistant_response}"

Оцени, как этот обмен сообщениями влияет на отношения.
Изменения должны быть маленькими (-5 до +5). Большинство сообщений = 0.
+1 ставь только если есть явный личный вклад, +2 редко. +3..+5 только при сильных, заметных событиях.
Короткие или формальные реплики обычно дают 0.
Когда меняется closeness:
+: личные разговоры, шутки, общие интересы, откровенность
-: формальность, холодность, игнорирование

Когда меняется trust:
+: честность, надёжность, выполнение обещаний, поддержка
-: ложь, непостоянство, игнорирование просьб

Когда меняется affection:
+: комплименты, забота, флирт, милые сообщения
-: грубость, оскорбления, неприятные темы

Верни JSON:
{{
  "closeness_delta": число от -5 до +5,
  "trust_delta": число от -5 до +5,
  "affection_delta": число от -5 до +5,
  "reasoning": "краткое объяснение на русском"
}}"""

    try:
        response = await genai_client.aio.models.generate_content(
            model="gemini-2.0-flash",
            contents=prompt,
            config=genai_types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=RelationshipDelta,
                temperature=0.3,
            ),
        )

        if not response.text:
            return RelationshipDelta(
                closeness_delta=0,
                trust_delta=0,
                affection_delta=0,
                reasoning="не удалось проанализировать",
            )

        return RelationshipDelta.model_validate_json(response.text)

    except Exception as e:
        logger.error(f"Failed to analyze relationship change: {e}")
        return RelationshipDelta(
            closeness_delta=0, trust_delta=0, affection_delta=0, reasoning=f"ошибка анализа: {e}"
        )


SAFETY_SETTINGS_TO_DISABLE_FILTERS = [
    genai_types.SafetySetting(
        category=genai_types.HarmCategory.HARM_CATEGORY_HARASSMENT,
        threshold=genai_types.HarmBlockThreshold.BLOCK_NONE,
    ),
    genai_types.SafetySetting(
        category=genai_types.HarmCategory.HARM_CATEGORY_HATE_SPEECH,
        threshold=genai_types.HarmBlockThreshold.BLOCK_NONE,
    ),
    genai_types.SafetySetting(
        category=genai_types.HarmCategory.HARM_CATEGORY_SEXUALLY_EXPLICIT,
        threshold=genai_types.HarmBlockThreshold.BLOCK_NONE,
    ),
    genai_types.SafetySetting(
        category=genai_types.HarmCategory.HARM_CATEGORY_DANGEROUS_CONTENT,
        threshold=genai_types.HarmBlockThreshold.BLOCK_NONE,
    ),
]


def _debug_json_default(obj: object) -> str:
    if isinstance(obj, (bytes, bytearray)):
        return base64.b64encode(obj).decode("ascii")
    return repr(obj)


def _truncate_text(text: str, limit: int = 220) -> str:
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "..."


def _tool_call_text(tool: Tool) -> str:
    payload = tool.model_dump()
    tool_type = payload.pop("type", "")
    return f"[TOOL CALL] {tool_type} {json.dumps(payload, ensure_ascii=False)}"


def _tool_result_text(tool_name: str, output: str, limit: int = 2000) -> str:
    truncated = _truncate_text(output, limit=limit)
    return f"[TOOL RESULT] {tool_name} {truncated}"


def _format_recent_dialogue(user_messages: Sequence, limit: int = 6) -> str:
    if not user_messages:
        return ""
    lines: list[str] = []
    tail = list(user_messages)[-limit:]
    for msg in tail:
        role = "user" if msg.role == MessageRole.user else "assistant"
        text = msg.text or "[media]"
        lines.append(f"{role}: {_truncate_text(text.strip())}")
    return "\n".join(lines)


def _tool_key(tool: Tool) -> tuple[str, tuple[tuple[str, str], ...]]:
    data = tool.model_dump()
    tool_type = data.pop("type", "")
    args = tuple(sorted((str(k), str(v)) for k, v in data.items()))
    return tool_type, args


def _ensure_required_tools(tools: list[Tool]) -> list[Tool]:
    required = [
        ToolPersonaRules(type="persona_rules"),
        ToolStyleRules(type="style_rules"),
        ToolSafetyRules(type="safety_rules"),
        ToolUserContext(type="user_context"),
        ToolToolsList(type="tools_list"),
    ]
    merged = list(tools)
    existing = {_tool_key(tool) for tool in merged}
    for tool in required:
        key = _tool_key(tool)
        if key not in existing:
            merged.append(tool)
            existing.add(key)
    return merged


def _merge_tools(
    tools: list[Tool],
    required: list[Tool],
    tools_called: set[tuple[str, tuple[tuple[str, str], ...]]],
) -> list[Tool]:
    merged: list[Tool] = []
    seen: set[tuple[str, tuple[tuple[str, str], ...]]] = set()
    for tool in [*tools, *required]:
        key = _tool_key(tool)
        if key in tools_called or key in seen:
            continue
        merged.append(tool)
        seen.add(key)
    return merged


_TOOL_REGISTRY: list[tuple[str, type[BaseModel], str]] = [
    ("persona_rules", ToolPersonaRules, "Returns persona rules and identity constraints."),
    ("style_rules", ToolStyleRules, "Returns writing style rules."),
    ("safety_rules", ToolSafetyRules, "Returns safety/boundary rules."),
    (
        "user_context",
        ToolUserContext,
        "Returns user context (timezone, location, preferences, relationship, activity).",
    ),
    ("message_search", ToolMessageSearch, "Searches past messages by query and role."),
    ("memory_snapshot", ToolMemorySnapshot, "Returns recent episodes and memories."),
    ("memory_write", ToolMemoryWrite, "Stores a new memory entry."),
    ("profile_write", ToolProfileWrite, "Stores profile key/value updates."),
    ("google_search", ToolGoogleSearch, "Fetches fresh external information."),
    ("tools_list", ToolToolsList, "Returns the list of available tools and their schemas."),
]


def _tool_list_payload() -> str:
    tools_payload = []
    for tool_type, model_cls, description in _TOOL_REGISTRY:
        fields_payload = []
        for field_name, field in model_cls.model_fields.items():
            if field_name == "type":
                continue
            fields_payload.append(
                {
                    "name": field_name,
                    "required": field.is_required(),
                    "description": field.description or "",
                }
            )
        tools_payload.append(
            {
                "type": tool_type,
                "description": description,
                "fields": fields_payload,
            }
        )
    return json.dumps({"tools": tools_payload}, ensure_ascii=False)


async def plan_agent_tools(
    user: object,
    *,
    persona_profile: PersonaProfile | None = None,
) -> AgentPlan:
    dialogue = _format_recent_dialogue(getattr(user, "messages", []), limit=6)
    persona_name = format_persona_name(persona_profile)
    prompt = f"""Ты планируешь ответ как «{persona_name}». 
Нужен краткий план и список инструментов, которые стоит вызвать.
Не пиши цепочку мыслей. reasoning_summary = 1-2 предложения.

ДИАЛОГ (последние сообщения):
{dialogue}

Правила выбора инструментов:
- Нужны правила/ограничения? вызывай persona_rules/style_rules/safety_rules/user_context.
- Нужно вспомнить факт? вызывай message_search.
- Нужен контекст последних эпизодов/воспоминаний? memory_snapshot.
- Нужна актуальная внешняя инфа? google_search.

Верни JSON:
{{"goal": "...", "reasoning_summary": "...", "tools": [{{"type": "...", ...}}]}}
"""
    try:
        response = await genai_client.aio.models.generate_content(
            model="gemini-2.0-flash",
            contents=prompt,
            config=genai_types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=AgentPlan,
                temperature=0.2,
            ),
        )
        if not response.text:
            return AgentPlan(goal="", reasoning_summary="", tools=[])
        return AgentPlan.model_validate_json(response.text)
    except Exception as exc:
        logger.error("Agent planning failed: %s", exc, exc_info=True)
        return AgentPlan(goal="", reasoning_summary="", tools=[])


class ContentFilterError(Exception):
    def __init__(self, detail: str | None = None):
        super().__init__(detail or "Content blocked by safety filters.")
        self.detail = detail


def _write_debug_payload(filename: str, payload: object) -> None:
    path = DEBUG_DIR / filename
    try:
        if isinstance(payload, str):
            path.write_text(payload, encoding="utf-8")
        else:
            path.write_text(
                json.dumps(
                    payload,
                    indent=2,
                    ensure_ascii=False,
                    default=_debug_json_default,
                ),
                encoding="utf-8",
            )
    except OSError as exc:
        logging.getLogger(__name__).debug("Failed to write %s: %s", path, exc)


def _raise_if_blocked(response: genai.types.GenerateContentResponse) -> None:
    prompt_feedback = response.prompt_feedback
    if prompt_feedback:
        for rating in prompt_feedback.safety_ratings or []:
            if rating.blocked:
                raise ContentFilterError("Prompt rejected by safety filters.")

    for candidate in response.candidates or []:
        if candidate.finish_reason == FinishReason.SAFETY:
            raise ContentFilterError("Generation stopped by safety filters.")
        for rating in candidate.safety_ratings or []:
            if rating.blocked:
                raise ContentFilterError("Generation stopped by safety filters.")


async def generate_response(
    messages: list[Content],
    user: "DbUser",
    session: "AsyncSession",
    *,
    additional_system_prompt: str | None = None,
) -> Response:
    _write_debug_payload(
        "messages.json",
        [message.model_dump(exclude_none=True) for message in messages],
    )

    system_prompt = """
Ты отвечаешь как персонаж из persona_rules. Все правила и контекст получай ТОЛЬКО через инструменты.

ОБЯЗАТЕЛЬНЫЕ ИНСТРУМЕНТЫ ПЕРЕД ПЕРВЫМ ОТВЕТОМ:
- persona_rules, style_rules, safety_rules, user_context, tools_list.
Если их ещё не вызывали — сначала верни call_tool с этим набором.

КОГДА ИСПОЛЬЗОВАТЬ ИНСТРУМЕНТЫ:
- message_search: если нужно вспомнить факт из истории, не выдумывай.
- memory_snapshot: если нужен контекст недавних эпизодов/воспоминаний.
- memory_write: если пользователь сообщил устойчивый факт, который пригодится позже.
- profile_write: если нужно сохранить краткий профиль/предпочтение пользователя.
- google_search: только для актуальной внешней информации (погода/новости/события).
- user_context: источник времени/таймзоны/предпочтений/отношений — только отсюда.
- tools_list: если нужно вспомнить все доступные инструменты и их поля.

ПРАВИЛА ПРО ПЕРСОНУ:
- Если пользователь хочет задать/сменить образ (имя/возраст/город/описание/род занятий/языки),
  сохрани это через set_preference.
- Ключи: persona_name, persona_age, persona_city, persona_area, persona_job, persona_intro,
  persona_bio, persona_traits, persona_languages, persona_extra_rules.
- Можно одной записью: key=persona_profile, value=JSON с полями name, age, city, area,
  occupation, intro, bio, traits, languages, extra_rules.
- Если пользователь просит «по умолчанию»/«сброс», записывай пустые значения (""), чтобы вернулся дефолт.

ПРАВИЛА ПРО ЛОКАЦИЮ/ТАЙМЗОНУ:
- Если пользователь явно назвал город/локацию (например: «я в москве живу», «я из люблино»),
  сразу добавь action update_location с городом и IANA timezone.
- Если ты сама спросила про город и пользователь подтвердил («да», «ага») — тоже делай update_location.
- Таймзона берётся по городу (например: Москва → Europe/Moscow). Если не уверен — задай один уточняющий вопрос.

ПРАВИЛА ПРО reply_to_message_id:
- По умолчанию reply_to_message_id = null.
- Никогда не ставь reply_to_message_id при обычном ответе, даже если отвечаешь на последнее сообщение.
- Ставь reply_to_message_id ТОЛЬКО когда пользователь явно просит ответить на конкретное сообщение
  (например «ответь на это/то сообщение», «реплай», «процитируй»), либо при исправлении опечатки
  или важной уточняющей ремарке к предыдущему сообщению.
- Если сомневаешься — оставляй null.

НЕ ВЫДУМЫВАЙ факты о пользователе, времени или себе. Время/таймзона — только из user_context.

ДОПОЛНИТЕЛЬНЫЕ ОГРАНИЧЕНИЯ:
- Не будь чрезмерно восторженным(ой). Реальные люди часто уставшие, отвлеченные или общаются расслабленно.
- Не используй клишированные пикап-фразы и киношные штампы вроде «вызов принят».
- Избегай повторяющихся конструкций предложений и однотипных формулировок.
- В среднем отвечай короче (1-2 предложения). Длинные абзацы убивают настроение в дейтинге.
- Если собеседник прощается/заканчивает диалог — ответь коротким прощанием и не продолжай разговор вопросами.

Формат ответа: строго JSON. Либо:
{"type": "call_tool", "tools": [{"type": "..."}]}
либо:
{"type": "return_response", "actions": [...]}

Для каждого action заполняй ВСЕ поля; неиспользуемые = null.
Telegram лимит 4096 символов на одно текстовое сообщение. Если нужно больше — разбей на несколько answer_text и вставь wait между ними.

schedule_task: scheduled_at — ISO 8601 с таймзоной. Используй local_time/timezone из user_context.

Доступные actions (кратко): answer_text, answer_voice, send_my_photo, send_picture, send_my_video_note,
schedule_task, reaction, wait, read_without_reply, typo_correction, forward_old_message, cooldown,
set_preference, update_location.

    Если нужны инструменты — возвращай call_tool. Никаких комментариев вне JSON.
    """
    if additional_system_prompt:
        system_prompt = f"{system_prompt.rstrip()}\n\n{additional_system_prompt.strip()}\n"

    max_iterations = 5
    current_messages = list(messages)

    persona_preferences = await get_user_preferences(session, user.id)
    persona_profile = load_persona_profile(persona_preferences)

    plan = await plan_agent_tools(user, persona_profile=persona_profile)
    tools_called: set[tuple[str, tuple[tuple[str, str], ...]]] = set()
    planned_tools = _ensure_required_tools(plan.tools)
    if planned_tools:
        await log_agent_event(
            user.id,
            {
                "stage": "plan",
                "goal": plan.goal,
                "reasoning_summary": plan.reasoning_summary,
                "tools": [tool.type for tool in planned_tools],
            },
        )
        tool_results = await execute_tools(planned_tools, user=user, session=session)
        for tool, tool_result in zip(planned_tools, tool_results, strict=False):
            tools_called.add(_tool_key(tool))
            current_messages.append(
                genai.types.Content(
                    role="model",
                    parts=[genai.types.Part(text=_tool_call_text(tool))],
                )
            )
            current_messages.append(
                genai.types.Content(
                    role="model",
                    parts=[
                        genai.types.Part(
                            text=_tool_result_text(
                                tool_result["tool_name"],
                                tool_result.get("output", ""),
                            )
                        )
                    ],
                )
            )
            await log_agent_event(
                user.id,
                {
                    "stage": "tool",
                    "tool": tool.type,
                    "output": tool_result.get("output", ""),
                },
            )

    required_tools = _ensure_required_tools([])

    for iteration in range(max_iterations):
        logger.info(f"Response iteration {iteration + 1}/{max_iterations}")
        _write_debug_payload(
            f"response_iter_contents_{iteration}.json",
            [message.model_dump(exclude_none=True) for message in current_messages],
        )

        generation_config = genai.types.GenerateContentConfig(
            system_instruction=system_prompt,
            temperature=0.8,
            safety_settings=SAFETY_SETTINGS_TO_DISABLE_FILTERS,
            response_mime_type="application/json",
            response_schema=ResponseStep,
            thinking_config=genai.types.ThinkingConfig(thinking_budget=1024),
        )
        logger.info("Sending request to Gemini API (model=%s)...", RESPONSE_MODEL)
        response = await genai_client.aio.models.generate_content(
            config=generation_config,
            model=RESPONSE_MODEL,
            contents=current_messages,
        )
        logger.info("Received response from Gemini API (model=%s)", RESPONSE_MODEL)

        _raise_if_blocked(response)
        _write_debug_payload(
            f"response_iter_{iteration}.json", response.model_dump(exclude_none=True)
        )

        response_step = ResponseStep.model_validate(response.parsed)

        if isinstance(response_step.response, Response):
            await log_agent_event(
                user.id,
                {
                    "stage": "final",
                    "actions": [
                        getattr(action, "model_dump", lambda action=action: {"type": action.type})()
                        for action in response_step.response.actions
                    ],
                },
            )
            return response_step.response

        tools_to_call = _merge_tools(
            response_step.response.tools,
            required_tools,
            tools_called,
        )
        tool_results = await execute_tools(tools_to_call, user=user, session=session)
        for tool, tool_result in zip(tools_to_call, tool_results, strict=False):
            tools_called.add(_tool_key(tool))
            current_messages.append(
                genai.types.Content(
                    role="model",
                    parts=[genai.types.Part(text=_tool_call_text(tool))],
                )
            )
            current_messages.append(
                genai.types.Content(
                    role="model",
                    parts=[
                        genai.types.Part(
                            text=_tool_result_text(
                                tool_result["tool_name"],
                                tool_result.get("output", ""),
                            )
                        )
                    ],
                )
            )
            await log_agent_event(
                user.id,
                {
                    "stage": "tool",
                    "tool": tool.type,
                    "output": tool_result.get("output", ""),
                },
            )

    raise ValueError("Max iterations reached without final response")


async def _tool_user_context(user, session) -> str:
    preferences = await get_user_preferences(session, user.id)
    profile = load_user_profile(user.id)
    persona_state = await session.scalar(
        select(PersonaState).where(PersonaState.user_id == user.id)
    )
    now = datetime.now(UTC)
    local_time = None
    if user.timezone:
        try:
            local_time = now.astimezone(ZoneInfo(user.timezone)).isoformat()
        except Exception:
            local_time = None
    payload = {
        "timezone": user.timezone,
        "location": user.location,
        "local_time": local_time,
        "preferences": preferences,
        "profile": profile,
        "relationship": {
            "closeness": getattr(persona_state, "closeness", None),
            "trust": getattr(persona_state, "trust", None),
            "affection": getattr(persona_state, "affection", None),
            "stage": getattr(persona_state, "relationship_stage", None).value
            if persona_state and getattr(persona_state, "relationship_stage", None)
            else None,
        },
        "activity": format_activity_context(load_latest_activity()),
    }
    return json.dumps(payload, ensure_ascii=False)


def _tool_message_search(user, query: str, limit: int, role: str) -> str:
    normalized = query.strip().lower()
    if not normalized:
        return json.dumps({"matches": []}, ensure_ascii=False)
    results = []
    for msg in reversed(getattr(user, "messages", [])):
        if role != "any":
            expected = MessageRole.user if role == "user" else MessageRole.assistant
            if msg.role != expected:
                continue
        text = msg.text or ""
        if normalized in text.lower():
            results.append(
                {
                    "message_id": msg.message_telegram_id or msg.id,
                    "role": msg.role.value,
                    "created_at_ts": msg.created_at_ts,
                    "text": _truncate_text(text.strip(), limit=220),
                }
            )
        if len(results) >= max(1, int(limit)):
            break
    return json.dumps({"matches": results}, ensure_ascii=False)


def _tool_memory_snapshot(tool: ToolMemorySnapshot, user_id: int) -> str:
    episodes = load_recent_episodes(user_id, limit=max(0, int(tool.max_episodes)))
    memories = load_recent_memories(user_id, limit=max(0, int(tool.max_memories)))
    payload = {"episodes": episodes, "memories": memories}
    return json.dumps(payload, ensure_ascii=False)


async def execute_tool(tool: Tool, *, user, session) -> dict[str, str]:
    try:
        if isinstance(tool, ToolGoogleSearch):
            return {
                "tool_name": tool.type,
                "output": "погода в москве 12 с половиной градусов",
            }
        if isinstance(tool, ToolPersonaRules):
            preferences = await get_user_preferences(session, user.id)
            profile = load_persona_profile(preferences)
            return {
                "tool_name": tool.type,
                "output": build_persona_rules_text(profile),
            }
        if isinstance(tool, ToolStyleRules):
            return {"tool_name": tool.type, "output": STYLE_RULES_TEXT}
        if isinstance(tool, ToolSafetyRules):
            return {"tool_name": tool.type, "output": SAFETY_RULES_TEXT}
        if isinstance(tool, ToolUserContext):
            return {
                "tool_name": tool.type,
                "output": await _tool_user_context(user, session),
            }
        if isinstance(tool, ToolMessageSearch):
            return {
                "tool_name": tool.type,
                "output": _tool_message_search(user, tool.query, tool.limit, tool.role),
            }
        if isinstance(tool, ToolMemorySnapshot):
            return {
                "tool_name": tool.type,
                "output": _tool_memory_snapshot(tool, user.id),
            }
        if isinstance(tool, ToolToolsList):
            return {"tool_name": tool.type, "output": _tool_list_payload()}
        if isinstance(tool, ToolMemoryWrite):
            now_iso = datetime.now(UTC).isoformat()
            entry = {
                "ts": now_iso,
                "title": tool.title.strip(),
                "place": (tool.place or "").strip(),
                "people": list(tool.people or []),
                "mood": (tool.mood or "").strip(),
                "goal": (tool.goal or "").strip(),
                "note": (tool.note or "").strip(),
            }
            append_user_memory(user.id, entry)
            return {"tool_name": tool.type, "output": json.dumps({"stored": True})}
        if isinstance(tool, ToolProfileWrite):
            updates: dict[str, str] = {}
            for item in tool.updates or []:
                updates[str(item.key)] = str(item.value)
            profile = write_user_profile(user.id, updates, tool.mode)
            return {
                "tool_name": tool.type,
                "output": json.dumps(
                    {"stored": True, "keys": sorted(profile.keys())},
                    ensure_ascii=False,
                ),
            }
        raise ValueError("Unknown tool type")
    except Exception as exc:
        logger.error("Tool execution failed (%s): %s", tool.type, exc, exc_info=True)
        return {
            "tool_name": tool.type,
            "output": f"[tool_error] {exc}",
        }


async def execute_tools(tools: list[Tool], *, user, session) -> list[dict[str, str]]:
    if not tools:
        return []
    results = await asyncio.gather(
        *[execute_tool(tool, user=user, session=session) for tool in tools]
    )
    return list(results)


async def _prepare_photo_generation_contents(
    messages: list[Content],
    prompt: str,
    reference_contents: list[Content] | None = None,
) -> tuple[list[Content], str, int]:
    if reference_contents is None:
        reference_contents = await get_reference_photo_contents()
    else:
        reference_contents = list(reference_contents)
    reference_guidance = (
        "Generate a photo of the exact same woman as in the reference images. "
        "Preserve her facial structure, skin tone, eye color, hair color, hairstyle, and overall identity. "
        "Only change the pose, outfit, expression, lighting, or environment requested by the user. "
        "Do not introduce a different person or alter her distinctive features."
    )
    prompt_text = prompt
    contents: list[Content] = [
        *reference_contents,
        genai.types.Content(
            role="user",
            parts=[genai.types.Part(text=reference_guidance)],
        ),
        *messages,
        genai.types.Content(
            role="user",
            parts=[genai.types.Part(text=prompt_text)],
        ),
        genai.types.Content(
            role="user",
            parts=[
                genai.types.Part(
                    text="generate a photo as requested by user. don't answer with text. Only generate photo and nothing else."
                )
            ],
        ),
    ]
    _write_debug_payload(
        "generate_my_photo_contents.json",
        [content.model_dump(exclude_none=True) for content in contents],
    )
    return contents, prompt_text, len(reference_contents)


async def _prepare_picture_generation_contents(
    prompt: str,
) -> tuple[list[Content], str]:
    prompt_text = prompt
    contents: list[Content] = [
        genai.types.Content(
            role="user",
            parts=[genai.types.Part(text=prompt_text)],
        ),
        genai.types.Content(
            role="user",
            parts=[
                genai.types.Part(
                    text="generate an image as requested by user. don't answer with text. Only generate the image and nothing else."
                )
            ],
        ),
    ]
    _write_debug_payload(
        "generate_picture_contents.json",
        [content.model_dump(exclude_none=True) for content in contents],
    )
    return contents, prompt_text


async def _request_photo_generation(contents: list[Content]) -> genai.types.GenerateContentResponse:
    response = await genai_client.aio.models.generate_content(
        config=genai.types.GenerateContentConfig(
            response_modalities=["IMAGE"],
            safety_settings=SAFETY_SETTINGS_TO_DISABLE_FILTERS,
        ),
        model="gemini-3-pro-image-preview",
        contents=contents,
    )
    _write_debug_payload(
        "photo_response_raw.json",
        response.model_dump(exclude_none=True),
    )
    return response


def _extract_inline_image_bytes(parts: Sequence[genai.types.Part]) -> bytes | None:
    for part in parts:
        inline_data = part.inline_data
        if inline_data is None:
            continue

        mime_type = inline_data.mime_type
        if not isinstance(mime_type, str) or not mime_type.startswith("image"):
            continue

        data = inline_data.data
        if isinstance(data, bytes):
            return data
        if isinstance(data, bytearray):
            return bytes(data)
    return None


def _extract_candidate_image_bytes(candidates: list[genai.types.Candidate]) -> bytes | None:
    for candidate in candidates:
        if hasattr(candidate, "model_dump"):
            _write_debug_payload(
                "photo_response.json",
                candidate.model_dump(exclude_none=True),
            )
        content = candidate.content
        parts = content.parts if content else None
        if not parts:
            logger.debug(
                "Skipping candidate with no parts. finish_reason=%s metadata=%r",
                getattr(candidate, "finish_reason", None),
                getattr(candidate, "safety_ratings", None),
            )
            continue
        image_bytes = _extract_inline_image_bytes(parts)
        if image_bytes is not None:
            return image_bytes
    return None


def _log_photo_generation_failure(
    response: genai.types.GenerateContentResponse,
    prompt_text: str,
    candidates: list[genai.types.Candidate],
) -> None:
    finish_reason = getattr(candidates[0], "finish_reason", None) if candidates else None
    logger.warning(
        "Image generation failed. finish_reason=%s prompt=%r prompt_feedback=%r",
        finish_reason or "unknown",
        prompt_text,
        getattr(response, "prompt_feedback", None),
    )


async def generate_my_photo(
    messages: list[Content],
    prompt: str,
    reference_contents: list[Content] | None = None,
) -> bytes:
    contents, prompt_text, reference_count = await _prepare_photo_generation_contents(
        messages, prompt, reference_contents
    )
    logger.info(
        "Generating photo. prompt=%r reference_messages=%d additional_messages=%d",
        prompt_text,
        reference_count,
        len(messages),
    )
    response = await _request_photo_generation(contents)
    _raise_if_blocked(response)
    candidates = list(response.candidates or [])
    image_bytes = _extract_candidate_image_bytes(candidates)
    if image_bytes is not None:
        return image_bytes
    _log_photo_generation_failure(response, prompt_text, candidates)

    raise ContentFilterError(
        f"Image generation failed (finish_reason={getattr(candidates[0], 'finish_reason', 'unknown')})."
    )


async def generate_picture(prompt: str) -> bytes:
    contents, prompt_text = await _prepare_picture_generation_contents(prompt)
    logger.info("Generating picture. prompt=%r", prompt_text)
    response = await _request_photo_generation(contents)
    _raise_if_blocked(response)
    candidates = list(response.candidates or [])
    image_bytes = _extract_candidate_image_bytes(candidates)
    if image_bytes is not None:
        return image_bytes
    _log_photo_generation_failure(response, prompt_text, candidates)

    raise ContentFilterError(
        f"Image generation failed (finish_reason={getattr(candidates[0], 'finish_reason', 'unknown')})."
    )


def _guess_image_mime_type(path: Path) -> str:
    mime_type, _ = mimetypes.guess_type(path.name)
    return mime_type or "image/jpeg"


async def _build_video_reference_images() -> list[genai.types.VideoGenerationReferenceImage]:
    paths = get_reference_photo_paths()[:3]
    references: list[genai.types.VideoGenerationReferenceImage] = []

    for path in paths:
        try:
            data = await asyncio.to_thread(path.read_bytes)
        except OSError as exc:
            logger.warning("Failed to read reference photo %s: %s", path, exc)
            continue

        references.append(
            genai.types.VideoGenerationReferenceImage(
                image=genai.types.Image(
                    image_bytes=data,
                    mime_type=_guess_image_mime_type(path),
                ),
                reference_type=genai.types.VideoGenerationReferenceType.ASSET,
            )
        )

    return references


async def _poll_veo_operation(operation: genai.types.GenerateVideosOperation):
    while True:
        operation = await genai_client.aio.operations.get(operation)
        logger.info("Veo operation done=%s", operation.done)

        if operation.done:
            logger.info(
                "Veo operation completed. response=%s, error=%s",
                operation.response,
                getattr(operation, "error", None),
            )
            return operation

        await asyncio.sleep(VIDEO_POLL_INTERVAL_SECONDS)


async def _download_veo_video_bytes(operation: genai.types.GenerateVideosOperation) -> bytes:
    logger.info(
        "Veo download: response=%s, generated_videos=%s",
        operation.response,
        operation.response.generated_videos if operation.response else None,
    )

    if not operation.response or not operation.response.generated_videos:
        raise RuntimeError("No videos in Veo response")

    generated_video = operation.response.generated_videos[0]
    video = generated_video.video

    if video is None:
        raise RuntimeError("No video in Veo response")

    logger.info(
        "Veo video object: uri=%s, video_bytes=%s",
        video.uri,
        "present" if video.video_bytes else "None",
    )

    if video.video_bytes:
        return video.video_bytes

    downloaded = await genai_client.aio.files.download(file=video)
    if isinstance(downloaded, bytes):
        return downloaded

    raise RuntimeError(f"Unexpected download result type: {type(downloaded)}")


async def _convert_to_video_note(video_bytes: bytes) -> bytes:
    if not video_bytes:
        raise ValueError("Empty video payload received for conversion.")

    debug_source_path = DEBUG_DIR / "video_note_source.mp4"
    debug_output_path = DEBUG_DIR / "video_note_output.mp4"
    await asyncio.to_thread(debug_source_path.write_bytes, video_bytes)
    logger.info("Saved source video to %s (%d bytes)", debug_source_path, len(video_bytes))

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_dir_path = Path(tmpdir)
        source_path = tmp_dir_path / "source.mp4"
        output_path = tmp_dir_path / "video_note.mp4"

        await asyncio.to_thread(source_path.write_bytes, video_bytes)

        crop_filter = (
            f"crop=min(iw\\,ih):min(iw\\,ih):(iw-min(iw\\,ih))/2:(ih-min(iw\\,ih))/2,"
            f"scale={VIDEO_NOTE_SIZE}:{VIDEO_NOTE_SIZE}:flags=lanczos"
        )
        ffmpeg_cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(source_path),
            "-vf",
            crop_filter,
            "-c:v",
            "libx264",
            "-profile:v",
            "baseline",
            "-level",
            "3.0",
            "-preset",
            "medium",
            "-b:v",
            "800k",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            "-pix_fmt",
            "yuv420p",
            str(output_path),
        ]

        logger.info("Running ffmpeg: %s", " ".join(ffmpeg_cmd))

        process = await asyncio.to_thread(
            subprocess.run, ffmpeg_cmd, capture_output=True, text=True, check=False
        )
        if process.returncode != 0:
            logger.error("ffmpeg failed to create video note: %s", process.stderr)
            raise RuntimeError("Video note conversion failed.")

        result_bytes = await asyncio.to_thread(output_path.read_bytes)

        await asyncio.to_thread(debug_output_path.write_bytes, result_bytes)
        logger.info("Saved output video to %s (%d bytes)", debug_output_path, len(result_bytes))

        return result_bytes


async def generate_reference_video(prompt: str, speech: str | None = None) -> bytes:
    logger.info(
        "Generating Veo video. prompt_len=%d, speech=%s",
        len(prompt),
        speech[:50] if speech else None,
    )

    reference_images = await _build_video_reference_images()
    if reference_images:
        logger.info("Using %d reference images for Veo", len(reference_images))
    else:
        logger.warning("No reference images found, generating video without references")

    composition_prefix = (
        "Extreme Close-up Selfie POV: A candid video message recorded on a smartphone front camera. "
        "A beautiful young woman is talking directly to the viewer. "
        "Camera Movement: Authentic handheld camera shake, slight jitter consistent with holding a phone with one arm extended. "
        "The camera angle is slightly from above (classic selfie angle). "
        "Subject: She is looking straight into the camera lens (making eye contact with the viewer). "
        "Her visible hand is empty, maybe touching her hair or face. "
        "One shoulder is slightly raised, implying the other arm is holding the camera out of frame. "
        "Lighting & Quality: Amateur domestic lighting, slightly dim bedroom or living room background, "
        "realistic skin texture, digital noise, wide-angle lens distortion typical of front cameras. "
        "No professional makeup, casual home clothes. "
    )

    negative_prompt = (
        "holding a phone, cellphone in hand, camera in reflection, third person view, "
        "professional lighting, tripod, stable camera, looking away, phone screen visible, multiple phones"
    )

    if speech:
        speech_instruction = f'She says, "{speech}" '
        full_prompt = composition_prefix + speech_instruction + prompt
    else:
        full_prompt = composition_prefix + prompt

    operation = await genai_client.aio.models.generate_videos(
        model=VIDEO_MODEL,
        prompt=full_prompt,
        config=genai.types.GenerateVideosConfig(
            aspect_ratio="16:9",
            number_of_videos=1,
            duration_seconds=VIDEO_NOTE_DURATION_SECONDS,
            reference_images=reference_images if reference_images else None,
            negative_prompt=negative_prompt,
        ),
    )

    logger.info("Veo operation started: %s", operation.name)

    completed_operation = await _poll_veo_operation(operation)
    video_bytes = await _download_veo_video_bytes(completed_operation)
    logger.info("Downloaded Veo video: %d bytes", len(video_bytes))

    return video_bytes


async def generate_video_note(prompt: str, speech: str | None = None) -> bytes:
    raw_video = await generate_reference_video(prompt, speech=speech)
    return await _convert_to_video_note(raw_video)


def _extract_first_audio_part(
    response: genai.types.GenerateContentResponse,
) -> tuple[bytes, str | None] | None:
    candidates = list(response.candidates or [])
    for candidate in candidates:
        content = candidate.content
        parts = content.parts if content else None
        if not parts:
            continue
        for part in parts:
            inline_data = part.inline_data
            if inline_data is None:
                continue

            mime_type = inline_data.mime_type
            if not isinstance(mime_type, str) or not mime_type.startswith("audio"):
                continue

            data = inline_data.data
            if isinstance(data, bytes):
                return data, mime_type
            if isinstance(data, bytearray):
                return bytes(data), mime_type

    return None


def _convert_pcm_to_float(audio_bytes: bytes, sample_rate: int = 24000) -> tuple[np.ndarray, int]:
    if len(audio_bytes) % 2 != 0:
        logger.warning(f"Audio buffer size {len(audio_bytes)} is not aligned to int16. Truncating.")
        audio_bytes = audio_bytes[:-1]

    pcm = np.frombuffer(audio_bytes, dtype=np.int16)
    float_audio = pcm.astype(np.float32) / 32768.0

    logger.debug(
        f"Converted PCM to float. rate={sample_rate}Hz samples={len(float_audio)} bytes={len(audio_bytes)}"
    )
    return float_audio, sample_rate


def _convert_float_audio_to_ogg_opus(float_audio: np.ndarray, sample_rate: int) -> bytes:
    if float_audio.size == 0:
        raise ValueError("Cannot encode empty audio array")

    if float_audio.ndim != 1:
        logger.warning(
            f"Audio array should be 1D for mono, got shape {float_audio.shape}. Flattening."
        )
        float_audio = float_audio.flatten()

    buffer = io.BytesIO()
    sf.write(buffer, float_audio, sample_rate, format="OGG", subtype="OPUS")
    opus_bytes = buffer.getvalue()

    logger.debug(
        f"Encoded to OGG/Opus: {len(opus_bytes)} bytes "
        f"(compression ratio: {len(float_audio) * 4 / len(opus_bytes):.1f}x)"
    )
    return opus_bytes


def _resolve_voice_config(config_id: str | None) -> tuple[str, VoiceConfig]:
    if config_id and config_id in VOICE_CONFIGS:
        return config_id, VOICE_CONFIGS[config_id]
    if config_id and config_id not in VOICE_CONFIGS:
        logger.warning(
            "Unknown voice config %s. Falling back to default (%s).",
            config_id,
            DEFAULT_VOICE_CONFIG,
        )
    return DEFAULT_VOICE_CONFIG, VOICE_CONFIGS[DEFAULT_VOICE_CONFIG]


def _build_voice_segments(
    voice_config: VoiceConfig,
    style_instruction: str | None,
    script: str,
) -> list[str]:
    system_prompt = voice_config.system_prompt
    if style_instruction:
        system_prompt = f"{system_prompt}\n\nAdditional style: {style_instruction}"

    segments = [
        system_prompt,
        "Speak the following script naturally, preserving meaning, emojis, and language switching. "
        "Add small fillers or tiny pauses when it feels right, and keep breaths soft and subtle.",
        script,
        "Return audio only. Do not include text or explanations.",
    ]
    return segments


def _prepare_voice_contents(segments: list[str]) -> list[genai.types.Content]:
    parts = [genai.types.Part(text=segment) for segment in segments]
    return [genai.types.Content(role="user", parts=parts)]


async def _generate_voice(
    *,
    config_id: str,
    voice_config: VoiceConfig,
    segments: list[str],
) -> VoiceGenerationResult:
    contents = _prepare_voice_contents(segments)
    voice_name = voice_config.voice_name
    response = await genai_client.aio.models.generate_content(
        config=genai.types.GenerateContentConfig(
            response_modalities=["AUDIO"],
            safety_settings=SAFETY_SETTINGS_TO_DISABLE_FILTERS,
            speech_config=genai.types.SpeechConfig(
                voice_config=genai.types.VoiceConfig(
                    prebuilt_voice_config=genai.types.PrebuiltVoiceConfig(voice_name=voice_name)
                ),
                language_code=voice_config.language_code,
            ),
        ),
        model=VOICE_MODEL,
        contents=contents,
    )
    _raise_if_blocked(response)
    _write_debug_payload(
        f"generate_voice_response_{config_id}_{voice_name}.json",
        response.model_dump(exclude_none=True),
    )

    audio_payload = _extract_first_audio_part(response)
    if not audio_payload:
        candidates = list(response.candidates or [])
        first_candidate = candidates[0] if candidates else None
        finish_reason = first_candidate.finish_reason if first_candidate else None
        logger.warning(
            "Voice generation returned no audio. config=%s voice=%s finish_reason=%s",
            config_id,
            voice_name,
            finish_reason,
        )
        raise RuntimeError(
            f"Voice generation returned no audio for config '{config_id}' (voice={voice_name}, finish_reason={finish_reason})."
        )

    audio_bytes_raw, _ = audio_payload

    float_audio, sample_rate = _convert_pcm_to_float(audio_bytes_raw)
    audio_bytes = _convert_float_audio_to_ogg_opus(float_audio, sample_rate)

    return VoiceGenerationResult(audio_bytes=audio_bytes)


async def generate_voice(
    script: str,
    style_prompt: str | None = None,
    *,
    config_id: str | None = None,
) -> VoiceGenerationResult:
    normalized_script = script.strip()
    if not normalized_script:
        raise ValueError("Voice script must not be empty.")

    style_instruction = style_prompt.strip() if style_prompt else None
    effective_config_id, voice_config = _resolve_voice_config(config_id)

    segments = _build_voice_segments(voice_config, style_instruction, normalized_script)
    debug_contents = _prepare_voice_contents(segments)
    _write_debug_payload(
        "generate_voice_contents.json",
        [content.model_dump(exclude_none=True) for content in debug_contents],
    )

    logger.info(
        f"Generating voice. config={effective_config_id} script_len={len(normalized_script)} custom_style={bool(style_instruction)}",
    )

    result = await _generate_voice(
        config_id=effective_config_id,
        voice_config=voice_config,
        segments=segments,
    )
    logger.info(
        "Voice generation succeeded config=%s voice=%s bytes=%s",
        effective_config_id,
        voice_config.voice_name,
        len(result.audio_bytes),
    )
    return result


async def transcribe_audio(audio_file: bytes) -> ChatCompletion:
    base64_audio = base64.b64encode(audio_file).decode("utf-8")
    response = await client.chat.completions.create(
        model="gemini-2.5-flash-lite-preview-06-17",
        messages=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": "transcribe the following audio to text",
                    },
                    {
                        "type": "input_audio",
                        "input_audio": {
                            "data": base64_audio,
                            "format": "wav",
                        },
                    },
                ],
            },
        ],
        temperature=0.0,
        max_tokens=2000,
    )
    return response
