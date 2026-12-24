import logging

from google.genai.types import Content

from bot.llm.activity import build_activity_message, load_latest_activity
from bot.llm.gemini import ContentFilterError
from bot.llm.images import generate_my_photo

logger = logging.getLogger(__name__)

STYLE = (
    "Make it look like an ordinary smartphone photo: natural light, real skin texture, "
    "a lived-in background and no beauty filters."
)


async def generate_photo(
    user_id: int,
    request: str,
    reference_contents: list[Content],
    messages: list[Content],
    aspect_ratio: str,
) -> bytes | None:
    prompt = f"{request}\n\n{STYLE}"
    activity = build_activity_message(load_latest_activity(user_id))
    if activity:
        prompt += f"\n\nWhere the request leaves a choice, match what she is doing now: {activity}"
    try:
        return await generate_my_photo(messages, prompt, reference_contents, aspect_ratio)
    except ContentFilterError as exc:
        logger.error("Photo generation blocked: %s", exc)
        return None
    except Exception:
        logger.exception("Photo generation failed")
        return None
