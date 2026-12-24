import logging
from collections.abc import Sequence

from google import genai
from google.genai.types import Content

from bot.llm.clients import genai_client
from bot.llm.gemini import (
    SAFETY_SETTINGS_TO_DISABLE_FILTERS,
    ContentFilterError,
    raise_if_blocked,
    write_debug_payload,
)
from bot.llm.models import IMAGE_MODEL
from bot.llm.reference_photos import get_reference_photo_contents

logger = logging.getLogger(__name__)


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
    write_debug_payload(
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
    write_debug_payload(
        "generate_picture_contents.json",
        [content.model_dump(exclude_none=True) for content in contents],
    )
    return contents, prompt_text


async def _request_photo_generation(
    contents: list[Content], aspect_ratio: str | None = None
) -> genai.types.GenerateContentResponse:
    response = await genai_client.aio.models.generate_content(
        config=genai.types.GenerateContentConfig(
            response_modalities=["IMAGE"],
            image_config=genai.types.ImageConfig(aspect_ratio=aspect_ratio),
            safety_settings=SAFETY_SETTINGS_TO_DISABLE_FILTERS,
        ),
        model=IMAGE_MODEL,
        contents=contents,
    )
    write_debug_payload(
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
            write_debug_payload(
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
    reference_contents: list[Content],
    aspect_ratio: str,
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
    response = await _request_photo_generation(contents, aspect_ratio)
    raise_if_blocked(response)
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
    raise_if_blocked(response)
    candidates = list(response.candidates or [])
    image_bytes = _extract_candidate_image_bytes(candidates)
    if image_bytes is not None:
        return image_bytes
    _log_photo_generation_failure(response, prompt_text, candidates)

    raise ContentFilterError(
        f"Image generation failed (finish_reason={getattr(candidates[0], 'finish_reason', 'unknown')})."
    )
