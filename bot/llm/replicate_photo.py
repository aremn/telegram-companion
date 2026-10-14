import logging
from collections.abc import Iterable
from pathlib import Path

import replicate

from bot.llm.tools import generate_photo_prompts
from shared.config import config

logger = logging.getLogger(__name__)

NANO_BANANA_MODEL = "google/nano-banana"
QWEN_MODEL = "qwen/qwen-image-edit-plus"


def _flatten(seq: Iterable):
    for item in seq:
        if isinstance(item, (list, tuple)):
            yield from _flatten(item)
        else:
            yield item


def _to_url_list(output_obj) -> list[str]:
    try:
        items = list(output_obj)
    except TypeError:
        items = [output_obj]

    urls: list[str] = []
    for item in _flatten(items):
        if hasattr(item, "url"):
            urls.append(item.url)
        elif isinstance(item, str):
            urls.append(item)
        else:
            urls.append(str(item))
    return urls


async def generate_nsfw_photo(
    user_request: str,
    reference_photo_paths: list[Path],
) -> str | None:
    if not config.replicate_api_token:
        logger.error("REPLICATE_API_TOKEN not configured")
        return None

    if not reference_photo_paths:
        logger.error("No reference photos provided")
        return None

    prompts = await generate_photo_prompts(user_request, len(reference_photo_paths))
    logger.info(
        "Generated prompts: safe=%r nsfw=%r",
        prompts.safe_prompt,
        prompts.nsfw_prompt,
    )

    try:
        logger.info("Stage 1: Generating safe image with Nano Banana...")
        with reference_photo_paths[0].open("rb") as img_file:
            nano_output = replicate.run(
                NANO_BANANA_MODEL,
                input={
                    "prompt": prompts.safe_prompt,
                    "image_input": [img_file],
                },
            )

        if hasattr(nano_output, "url"):
            safe_image_url = nano_output.url
        elif isinstance(nano_output, str):
            safe_image_url = nano_output
        else:
            urls = _to_url_list(nano_output)
            if not urls:
                logger.error("Nano Banana returned no images")
                return None
            safe_image_url = urls[0]

        logger.info(f"Nano Banana generated: {safe_image_url}")

    except Exception as exc:
        logger.error(f"Nano Banana error: {exc}")
        return None

    max_retries = 3
    for attempt in range(max_retries):
        try:
            logger.info(
                f"Stage 2: Transforming to NSFW with Qwen... (attempt {attempt + 1}/{max_retries})"
            )

            file_handles = [path.open("rb") for path in reference_photo_paths]
            try:
                all_images = [safe_image_url] + file_handles

                qwen_output = replicate.run(
                    QWEN_MODEL,
                    input={
                        "image": all_images,
                        "prompt": prompts.nsfw_prompt,
                        "disable_safety_checker": True,
                    },
                )

                urls = _to_url_list(qwen_output)
                if not urls:
                    logger.error("Qwen returned no images")
                    return None

                final_url = urls[0]
                logger.info(f"Qwen generated NSFW image: {final_url}")
                return final_url

            finally:
                for handle in file_handles:
                    handle.close()

        except Exception as exc:
            logger.error(f"Qwen error: {exc}")
            return None

    return None
