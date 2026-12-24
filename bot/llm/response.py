import json
import logging

from google import genai
from google.genai.types import Content
from sqlalchemy.ext.asyncio import AsyncSession

from bot.llm.agent_log import log_agent_event
from bot.llm.clients import genai_client
from bot.llm.gemini import SAFETY_SETTINGS_TO_DISABLE_FILTERS, raise_if_blocked, write_debug_payload
from bot.llm.planning import ensure_required_tools, merge_tools, plan_agent_tools, tool_key
from bot.llm.response_model import (
    Response,
    ResponseStep,
    Tool,
)
from bot.llm.tool_execution import execute_tools, truncate_text
from shared.models import User as DbUser
from shared.persona import (
    load_persona_profile,
)
from shared.user_state import get_user_preferences

logger = logging.getLogger(__name__)


RESPONSE_MODEL = "gemini-3-flash-preview"


def _tool_call_text(tool: Tool) -> str:
    payload = tool.model_dump()
    tool_type = payload.pop("type", "")
    return f"[TOOL CALL] {tool_type} {json.dumps(payload, ensure_ascii=False)}"


def _tool_result_text(tool_name: str, output: str, limit: int = 2000) -> str:
    truncated = truncate_text(output, limit=limit)
    return f"[TOOL RESULT] {tool_name} {truncated}"


async def generate_response(
    messages: list[Content],
    user: "DbUser",
    session: "AsyncSession",
    *,
    additional_system_prompt: str | None = None,
) -> Response:
    write_debug_payload(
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
    planned_tools = ensure_required_tools(plan.tools)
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
            tools_called.add(tool_key(tool))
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

    required_tools = ensure_required_tools([])

    for iteration in range(max_iterations):
        logger.info(f"Response iteration {iteration + 1}/{max_iterations}")
        write_debug_payload(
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

        raise_if_blocked(response)
        write_debug_payload(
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

        tools_to_call = merge_tools(
            response_step.response.tools,
            required_tools,
            tools_called,
        )
        tool_results = await execute_tools(tools_to_call, user=user, session=session)
        for tool, tool_result in zip(tools_to_call, tool_results, strict=False):
            tools_called.add(tool_key(tool))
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
