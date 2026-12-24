"""The user hears about it when there is no reply. Only Gemini and Telegram are replaced here."""

from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from google.genai import types
from google.genai.errors import ServerError

from bot.bot.core.reply import reply
from bot.bot.lexicon import Lexicon
from bot.llm import response
from shared.models import Message, MessageRole

BLOCKED_PROMPT = types.GenerateContentResponse(
    prompt_feedback=types.GenerateContentResponsePromptFeedback(
        block_reason=types.BlockedReason.PROHIBITED_CONTENT
    )
)
BLOCKED_ANSWER = types.GenerateContentResponse(
    candidates=[types.Candidate(finish_reason=types.FinishReason.PROHIBITED_CONTENT)]
)


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [
        (ServerError(503, {}), Lexicon.UNKNOWN_ERROR_MESSAGE),
        (BLOCKED_PROMPT, Lexicon.CONTENT_FILTER_ERROR_MESSAGE),
        (BLOCKED_ANSWER, Lexicon.CONTENT_FILTER_ERROR_MESSAGE),
    ],
)
async def test_a_failed_reply_is_reported_to_the_user(chat, monkeypatch, outcome, expected):
    async def generate_content(**_):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    @asynccontextmanager
    async def pool():
        yield chat.session

    models = SimpleNamespace(generate_content=generate_content)
    monkeypatch.setattr(
        response, "genai_client", SimpleNamespace(aio=SimpleNamespace(models=models))
    )
    chat.session.add(
        Message(user_id=chat.user.id, role=MessageRole.user, text="hi", message_telegram_id=1)
    )
    await chat.session.commit()

    await reply(chat.bot, pool, None, chat.user.id)

    assert [text for method, text in chat.bot.sent if method == "send_message"] == [expected]
