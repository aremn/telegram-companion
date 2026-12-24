import json
import logging
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from pydantic import BaseModel
from sqlalchemy import select

from bot.llm.activity import format_activity_context, load_latest_activity
from bot.llm.memory import (
    append_user_memory,
    load_recent_episodes,
    load_recent_memories,
    load_user_profile,
    write_user_profile,
)
from bot.llm.response_model import (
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
from bot.llm.web_search import search_web
from shared.models import MessageRole, PersonaState
from shared.persona import (
    build_persona_rules_text,
    load_persona_profile,
)
from shared.user_state import get_user_preferences

logger = logging.getLogger(__name__)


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
- Сексуальные темы не поддерживай: мягкий отказ и смена темы.
- Если сомневаешься в уместности — смягчай и проверяй согласие.
- Любые темы с несовершеннолетними, насилием, принуждением или инцестом — мягкий отказ и смена темы.
- Не отвечай оскорблениями, не подыгрывай токсичности.
- При повторе — cooldown.
- Уважай личные границы: если не хочет говорить — отстань от темы.
""".strip()


def truncate_text(text: str, limit: int = 220) -> str:
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "..."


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
        "activity": format_activity_context(load_latest_activity(user.id)),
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
                    "text": truncate_text(text.strip(), limit=220),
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
                "output": await search_web(tool.query),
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
    # One after another: a database session does not support concurrent queries.
    return [await execute_tool(tool, user=user, session=session) for tool in tools]
