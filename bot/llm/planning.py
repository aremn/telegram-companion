import logging
from collections.abc import Sequence

from google.genai import types as genai_types
from pydantic import BaseModel, ConfigDict, Field

from bot.llm.clients import genai_client
from bot.llm.response_model import (
    Tool,
    ToolPersonaRules,
    ToolSafetyRules,
    ToolStyleRules,
    ToolToolsList,
    ToolUserContext,
)
from bot.llm.tool_execution import truncate_text
from shared.models import MessageRole
from shared.persona import (
    PersonaProfile,
    format_persona_name,
)

logger = logging.getLogger(__name__)


class AgentPlan(BaseModel):
    goal: str = Field(description="Short goal for the next response.")
    reasoning_summary: str = Field(
        description="Brief 1-2 sentence summary of reasoning (no chain-of-thought)."
    )
    tools: list[Tool] = Field(default_factory=list, description="Tools to call.")

    model_config = ConfigDict(frozen=True)


def _format_recent_dialogue(user_messages: Sequence, limit: int = 6) -> str:
    if not user_messages:
        return ""
    lines: list[str] = []
    tail = list(user_messages)[-limit:]
    for msg in tail:
        role = "user" if msg.role == MessageRole.user else "assistant"
        text = msg.text or "[media]"
        lines.append(f"{role}: {truncate_text(text.strip())}")
    return "\n".join(lines)


def tool_key(tool: Tool) -> tuple[str, tuple[tuple[str, str], ...]]:
    data = tool.model_dump()
    tool_type = data.pop("type", "")
    args = tuple(sorted((str(k), str(v)) for k, v in data.items()))
    return tool_type, args


def ensure_required_tools(tools: list[Tool]) -> list[Tool]:
    required = [
        ToolPersonaRules(type="persona_rules"),
        ToolStyleRules(type="style_rules"),
        ToolSafetyRules(type="safety_rules"),
        ToolUserContext(type="user_context"),
        ToolToolsList(type="tools_list"),
    ]
    merged = list(tools)
    existing = {tool_key(tool) for tool in merged}
    for tool in required:
        key = tool_key(tool)
        if key not in existing:
            merged.append(tool)
            existing.add(key)
    return merged


def merge_tools(
    tools: list[Tool],
    required: list[Tool],
    tools_called: set[tuple[str, tuple[tuple[str, str], ...]]],
) -> list[Tool]:
    merged: list[Tool] = []
    seen: set[tuple[str, tuple[tuple[str, str], ...]]] = set()
    for tool in [*tools, *required]:
        key = tool_key(tool)
        if key in tools_called or key in seen:
            continue
        merged.append(tool)
        seen.add(key)
    return merged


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
