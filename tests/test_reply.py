"""The user hears about it when there is no reply. Only Gemini and Telegram are replaced here."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from google.genai import types
from google.genai.errors import ServerError
from sqlalchemy import func, select

from bot.bot import worker
from bot.bot.core import reply as reply_module
from bot.bot.core.reply import reply
from bot.bot.core.reset import wipe_user_conversation_state
from bot.bot.core.turn import ConversationGone, Turn, row
from bot.bot.lexicon import Lexicon
from bot.llm import response
from bot.llm.response_model import Response
from shared.models import Message, MessageRole
from tests.conftest import FakeStorage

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
    chat.user.processing_started_at_ts = None  # a newer message took the claim away
    await chat.session.commit()
    user_id = chat.user.id
    await reply(chat.bot, pool, None, user_id, 5)
    assert "send_message" not in dict(chat.bot.sent)

    await chat.session.refresh(chat.user)
    chat.user.processing_started_at_ts = 5
    await chat.session.commit()
    await reply(chat.bot, pool, None, user_id, 5)
    assert [text for method, text in chat.bot.sent if method == "send_message"] == [expected]


async def test_a_message_after_the_claim_leaves_the_reply_to_the_next_claim(chat, monkeypatch):
    @asynccontextmanager
    async def pool():
        yield chat.session

    async def generate(*_):
        return Response(actions=[{"type": "answer_text", "text": "hello"}])

    async def nothing(*_):
        return []

    monkeypatch.setattr(reply_module, "generate_response", generate)
    monkeypatch.setattr(reply_module, "build_history", nothing)
    monkeypatch.setattr(reply_module, "update_relationship", nothing)
    # Both messages are there when the first reply starts, but the second one took its claim away.
    for number in (1, 2):
        chat.session.add(
            Message(
                user_id=chat.user.id, role=MessageRole.user, text="hi", message_telegram_id=number
            )
        )
    chat.user.processing_started_at_ts = None
    await chat.session.commit()
    await reply(chat.bot, pool, None, chat.user.id, 5)
    assert "send_message" not in dict(chat.bot.sent)

    chat.user.processing_started_at_ts = 7
    await chat.session.commit()
    await reply(chat.bot, pool, None, chat.user.id, 7)
    assert ("send_message", "hello") in chat.bot.sent


async def test_a_stopping_bot_finishes_the_reply_it_started(monkeypatch):
    waiting, sent = [[7]], []
    started, model_answered = asyncio.Event(), asyncio.Event()

    async def claim_users(*_):
        return waiting.pop() if waiting else []

    async def slow_reply(bot, pool, storage, user_id, claimed_at):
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


@pytest.mark.parametrize("cleared", [True, False])
async def test_a_reply_belongs_to_the_message_it_was_written_for(chat, monkeypatch, cleared):
    """While the bot waits, the user clears the memory or writes something else."""

    @asynccontextmanager
    async def pool():
        yield chat.session

    async def generate(*_):
        text = {"type": "answer_text", "text": "hello"}
        return Response(actions=[{"type": "wait", "wait_time": 1}, text])

    async def nothing(*_):
        return []

    async def sleep(_):
        if cleared:
            await wipe_user_conversation_state(chat.session, chat.user)
        else:
            chat.session.add(Message(user_id=chat.user.id, role=MessageRole.user, text="second"))
        await chat.session.commit()

    async def score(bot, chat_id, user, message, response, session):
        scored.append(message.text)

    scored = []
    monkeypatch.setattr(reply_module, "generate_response", generate)
    monkeypatch.setattr(reply_module, "build_history", nothing)
    monkeypatch.setattr(reply_module, "update_relationship", score)
    monkeypatch.setattr("bot.bot.core.actions.asyncio.sleep", sleep)
    chat.session.add(Message(user_id=chat.user.id, role=MessageRole.user, text="first"))
    chat.user.processing_started_at_ts = 5
    await chat.session.commit()

    await reply(chat.bot, pool, FakeStorage(), chat.user.id, 5)

    assert scored == ([] if cleared else ["first"])
    assert (("send_message", "hello") in chat.bot.sent) is not cleared


async def test_what_telegram_was_sending_while_the_memory_was_cleared_is_not_remembered(chat):
    async def clear_meanwhile(**_):
        await wipe_user_conversation_state(chat.session, chat.user)
        await chat.session.commit()
        return SimpleNamespace(message_id=9)

    said = Message(user_id=chat.user.id, role=MessageRole.user, text="first")
    chat.session.add(said)
    await chat.session.commit()
    turn = Turn(chat.bot, chat.session, chat.user, FakeStorage(), 1, row(said))
    with pytest.raises(ConversationGone):
        await turn.send(clear_meanwhile)
    assert await chat.session.scalar(select(func.count(Message.id))) == 0
