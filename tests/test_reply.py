"""The user hears about it when there is no reply. Only Gemini and Telegram are replaced here."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from google.genai import types
from google.genai.errors import ServerError

from bot.bot import worker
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


async def test_a_stopping_bot_finishes_the_reply_it_started(monkeypatch):
    waiting, sent = [[7]], []
    started, model_answered = asyncio.Event(), asyncio.Event()

    async def claim_users(*_):
        return waiting.pop() if waiting else []

    async def slow_reply(bot, pool, storage, user_id):
        started.set()
        await model_answered.wait()
        sent.append(user_id)

    monkeypatch.setattr(worker, "claim_users", claim_users)
    monkeypatch.setattr(worker, "reply", slow_reply)
    running = asyncio.create_task(worker.process_generation_tasks(None, None, None))
    await started.wait()
    running.cancel()
    await asyncio.sleep(0)
    model_answered.set()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert sent == [7]
