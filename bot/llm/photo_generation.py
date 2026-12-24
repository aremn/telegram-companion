import json
import logging
from pathlib import Path

from bot.llm.activity import apply_activity_to_prompt, build_activity_message, load_latest_activity
from bot.llm.gemini import ContentFilterError
from bot.llm.images import generate_my_photo
from bot.llm.reference_photos import get_reference_photo_contents_for_paths
from bot.llm.tools import generate_photo_prompt

logger = logging.getLogger(__name__)


async def generate_photo(
    user_request: str,
    reference_photo_paths: list[Path],
    reference_photo_contents: list | None = None,
) -> bytes | None:
    if not reference_photo_paths:
        logger.error("No reference photos provided")
        return None
    if reference_photo_contents is None:
        reference_photo_contents = await get_reference_photo_contents_for_paths(
            reference_photo_paths
        )
    if not reference_photo_contents:
        logger.error("No reference photo contents provided")
        return None

    prompt_bundle = await generate_photo_prompt(user_request, len(reference_photo_paths))
    activity_entry = load_latest_activity()
    if activity_entry:
        activity_message = build_activity_message(activity_entry)
        if activity_message:
            logger.info("Current activity summary: %s", activity_message)
    prompt_data = apply_activity_to_prompt(prompt_bundle.prompt, activity_entry)
    try:
        prompt_text = json.dumps(prompt_data, ensure_ascii=True)
    except TypeError:
        prompt_text = str(prompt_data)
    logger.info("Generated photo prompt: %s", prompt_text[:200])

    try:
        return await generate_my_photo([], prompt_text, reference_photo_contents)
    except ContentFilterError as exc:
        logger.error("Photo generation blocked: %s", exc)
        return None
    except Exception as exc:
        logger.error("Photo generation error: %s", exc)
        return None
