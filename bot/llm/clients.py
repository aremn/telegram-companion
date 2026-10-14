import logging

import httpx
from google import genai
from openai import AsyncClient

from shared.config import config

logger = logging.getLogger(__name__)

client = AsyncClient(
    api_key=config.gemini_api_key,
    base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
)

genai_client = genai.Client(
    api_key=config.gemini_api_key,
)


sora_http_client: httpx.AsyncClient | None = None
if config.openai_api_key:
    logger.info("OpenAI API key found, initializing Sora client")
    sora_http_client = httpx.AsyncClient(
        base_url="https://api.openai.com/v1",
        headers={"Authorization": f"Bearer {config.openai_api_key}"},
        timeout=httpx.Timeout(300.0),
    )
else:
    logger.warning("OPENAI_API_KEY not set - Sora video generation will not work")
