from google import genai
from openai import AsyncClient

from shared.config import config

client = AsyncClient(
    api_key=config.gemini_api_key,
    base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
)

genai_client = genai.Client(
    api_key=config.gemini_api_key,
)
