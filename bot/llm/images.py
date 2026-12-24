"""Photos of the persona and other pictures."""

from google.genai import types

from bot.llm.activity import build_activity_message, load_latest_activity
from bot.llm.clients import genai_client
from bot.llm.gemini import SAFETY_SETTINGS_TO_DISABLE_FILTERS, raise_if_blocked
from bot.llm.models import IMAGE_MODEL

SAME_PERSON = (
    "Generate a photo of the exact same person as in the reference photos above. Keep the face, "
    "skin tone, eye color, hair and overall identity. Change only the pose, outfit, expression, "
    "lighting and place, as requested."
)
STYLE = (
    "Make it look like an ordinary smartphone photo: natural light, real skin texture, "
    "a lived-in background and no beauty filters."
)


async def generate_photo(
    user_id: int,
    request: str,
    references: list[types.Part],
    messages: list[types.Content],
    aspect_ratio: str,
) -> bytes:
    """A photo of the persona. The messages hold photos of the user that the request refers to."""
    prompt = f"{request}\n\n{STYLE}"
    if activity := build_activity_message(load_latest_activity(user_id)):
        prompt += f"\n\nWhere the request leaves a choice, match the current activity: {activity}"
    return await _generate(
        [
            types.Content(role="user", parts=[*references, types.Part(text=SAME_PERSON)]),
            *messages,
            types.Content(role="user", parts=[types.Part(text=prompt)]),
        ],
        aspect_ratio,
    )


async def generate_picture(prompt: str, aspect_ratio: str) -> bytes:
    return await _generate(
        [types.Content(role="user", parts=[types.Part(text=prompt)])], aspect_ratio
    )


async def _generate(contents: list[types.Content], aspect_ratio: str) -> bytes:
    response = await genai_client.aio.models.generate_content(
        model=IMAGE_MODEL,
        contents=contents,
        config=types.GenerateContentConfig(
            response_modalities=["IMAGE"],
            image_config=types.ImageConfig(aspect_ratio=aspect_ratio),
            safety_settings=SAFETY_SETTINGS_TO_DISABLE_FILTERS,
        ),
    )
    raise_if_blocked(response)
    for part in response.parts or []:
        # The model may show drafts before the final image.
        if part.inline_data and not part.thought:
            return part.inline_data.data
    reasons = [candidate.finish_reason for candidate in response.candidates or []]
    raise RuntimeError(f"The model returned no image (finish_reason={reasons})")
