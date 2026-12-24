"""Information the model may ask for before it replies.

These are variants of its structured answer and not declared functions: given functions together
with a response schema, Gemini 3 Flash calls them even to say goodbye.
"""

import logging
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

from bot.llm.preprocessors_genai import HISTORY_LIMIT
from bot.llm.response_model import Response
from bot.llm.web_search import search_web
from shared.models import MessageRole, User

logger = logging.getLogger(__name__)
FOUND_TEXT_LIMIT = 220


class GoogleSearch(BaseModel):
    """Finds facts that change, such as weather, news and events. Takes several seconds."""

    type: Literal["google_search"]
    query: str = Field(description="Query to search for. At most 100 characters.")

    async def run(self, user: User) -> str:
        return await search_web(self.query)


class MessageSearch(BaseModel):
    """Searches the messages that are older than the visible conversation."""

    type: Literal["message_search"]
    query: str = Field(min_length=1, description="Part of a word or phrase, in any case.")
    limit: int = Field(default=5, ge=1, le=20, description="Max number of messages to return.")
    role: Literal["user", "assistant", "any"] = Field(
        default="any", description="Filter by message role."
    )

    async def run(self, user: User) -> list[dict[str, Any]]:
        found = [
            {
                "message_id": message.message_telegram_id or message.id,
                "role": message.role.value,
                "sent_at": message.created_at.isoformat(),
                "text": message.text[:FOUND_TEXT_LIMIT],
            }
            for message in reversed(user.messages[:-HISTORY_LIMIT])
            if message.text
            and self.query.lower() in message.text.lower()
            and (self.role == "any" or message.role == MessageRole[self.role])
        ]
        return found[: self.limit]


Lookup = GoogleSearch | MessageSearch


class Lookups(BaseModel):
    """What must be found out before the reply. The results come in the next step."""

    lookups: Annotated[list[Lookup], Field(min_length=1)]


class Step(BaseModel):
    step: Response | Lookups


async def look_up(lookup: Lookup, user: User) -> dict[str, Any]:
    question = {"type": lookup.type, "query": lookup.query}
    try:
        return {**question, "result": await lookup.run(user)}
    except Exception:  # network errors have many types, and the model can reply without it
        logger.exception("%s failed", lookup.type)
        return {**question, "error": "not available now"}
