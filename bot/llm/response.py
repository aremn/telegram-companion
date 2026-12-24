import json
import logging

from google.genai import types
from sqlalchemy.ext.asyncio import AsyncSession

from bot.llm.agent_log import log_agent_event
from bot.llm.clients import genai_client
from bot.llm.gemini import SAFETY_SETTINGS_TO_DISABLE_FILTERS, raise_if_blocked
from bot.llm.lookups import Step, look_up
from bot.llm.models import CHAT_MODEL
from bot.llm.response_model import Response
from bot.llm.system_prompt import build_system_prompt
from shared.models import User

logger = logging.getLogger(__name__)
MAX_LOOKUP_STEPS = 3


async def generate_response(
    messages: list[types.Content],
    user: User,
    session: AsyncSession,
    *,
    additional_system_prompt: str | None = None,
) -> Response:
    """Answers the model's lookups until it returns the actions of its reply."""
    contents = list(messages)
    system_prompt = await build_system_prompt(user, session, additional_system_prompt)

    for _ in range(MAX_LOOKUP_STEPS):
        reply = await _generate(contents, system_prompt, Step)
        step = Step.model_validate_json(reply.text).step
        if isinstance(step, Response):
            break
        results = [await look_up(lookup, user) for lookup in step.lookups]
        for result in results:
            logger.info("%s for user %s", result["type"], user.id)
            await log_agent_event(user.id, {"stage": "lookup", **result})
        # The model's turn goes back as it came: it carries the signature of its reasoning.
        contents.append(reply.candidates[0].content)
        found = json.dumps({"lookup_results": results}, ensure_ascii=False)
        contents.append(types.Content(role="user", parts=[types.Part(text=found)]))
    else:
        reply = await _generate(contents, system_prompt, Response)
        step = Response.model_validate_json(reply.text)

    await log_agent_event(
        user.id, {"stage": "final", "actions": [a.model_dump(mode="json") for a in step.actions]}
    )
    return step


async def _generate(
    contents: list[types.Content], system_prompt: str, schema: type[Step | Response]
) -> types.GenerateContentResponse:
    reply = await genai_client.aio.models.generate_content(
        model=CHAT_MODEL,
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=system_prompt,
            temperature=0.8,
            safety_settings=SAFETY_SETTINGS_TO_DISABLE_FILTERS,
            response_mime_type="application/json",
            response_schema=schema,
            thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW),
        ),
    )
    raise_if_blocked(reply)
    return reply
