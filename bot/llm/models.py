"""Every Gemini model the bot uses. Google shuts models down, so the bot checks them at startup."""

import asyncio

from google.genai.errors import ClientError

from bot.llm.clients import genai_client

CHAT_MODEL = "gemini-3-flash-preview"
ANALYSIS_MODEL = "gemini-3.5-flash-lite"
IMAGE_MODEL = "gemini-3-pro-image"
VOICE_MODEL = "gemini-3.8-flash-tts"
VIDEO_MODEL = "gemini-omni-1.2-flash"

MODELS = (CHAT_MODEL, ANALYSIS_MODEL, IMAGE_MODEL, VOICE_MODEL, VIDEO_MODEL)


async def check_models() -> None:
    """Fail at startup, not in the middle of a conversation."""
    found = await asyncio.gather(*(_exists(model) for model in MODELS))
    if missing := [model for model, exists in zip(MODELS, found, strict=True) if not exists]:
        raise RuntimeError(f"Gemini no longer has these models: {', '.join(missing)}")


async def _exists(model: str) -> bool:
    try:
        await genai_client.aio.models.get(model=model)
    except ClientError as error:
        if error.code == 404:
            return False
        raise
    return True
