from google.genai.types import GenerateContentConfig, GoogleSearch, Tool

from bot.llm.clients import genai_client
from bot.llm.models import ANALYSIS_MODEL


async def search_web(query: str) -> str:
    response = await genai_client.aio.models.generate_content(
        model=ANALYSIS_MODEL,
        contents=query,
        config=GenerateContentConfig(
            system_instruction="Search the web and answer with short facts and their dates.",
            tools=[Tool(google_search=GoogleSearch())],
        ),
    )
    if not response.text:
        raise RuntimeError("The search returned no answer")
    return response.text
