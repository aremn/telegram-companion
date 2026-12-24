"""What a user receives for each action of the model."""

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from bot.bot.core import actions, media_actions
from bot.bot.core.actions import process_response
from bot.bot.lexicon import Lexicon
from bot.llm.response_model import Response
from shared.models import Base, Message, Task, User


class FakeBot:
    """Records what is sent. Media goes through the same path, only the download is replaced."""

    def __init__(self):
        self.sent = []

    def __getattr__(self, method):
        async def call(*args, **kwargs):
            self.sent.append((method, kwargs.get("text") or kwargs.get("caption")))
            return sent_message(len(self.sent), method, kwargs)

        return call


def sent_message(message_id, method, kwargs):
    media = SimpleNamespace(file_id="f")
    return SimpleNamespace(
        message_id=message_id,
        text=kwargs.get("text"),
        caption=kwargs.get("caption"),
        voice=media if method == "send_voice" else None,
        audio=None,
        photo=[media] if method == "send_photo" else None,
        video=None,
        video_note=media if method == "send_video_note" else None,
        media_group_id=None,
        reply_to_message=None,
    )


class FakeStorage:
    async def save(self, content, category, mime_type):
        return SimpleNamespace(key="k", sha256="s", size=len(content), mime_type=mime_type)


@pytest.fixture
async def chat(monkeypatch):
    async def download(message, bot=None):
        return b"media", "path"

    monkeypatch.setattr("bot.bot.core.messaging.download_file", download)
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        user = User(telegram_id=1, telegram_username=None, first_name="U", last_name=None)
        session.add(user)
        await session.commit()
        bot = FakeBot()

        async def run(*items):
            response = Response(type="return_response", actions=list(items))
            await process_response(response, bot, session, user, FakeStorage())
            return bot.sent

        yield SimpleNamespace(run=run, session=session, user=user)
    await engine.dispose()


def returns(value):
    async def generate(*_, **__):
        if isinstance(value, Exception):
            raise value
        return value

    return generate


VOICE = {"type": "answer_voice", "text": "hi"}
PICTURE = {"type": "send_picture", "prompt": "cat", "caption": "look"}
VIDEO = {"type": "send_my_video_note", "prompt": "wave", "speech": "hi"}
SELFIE = {"type": "send_my_photo", "prompt": "me", "relevant_photos_message_ids": []}


async def test_text_is_sent_and_saved_and_blank_text_is_skipped(chat):
    sent = await chat.run(
        {"type": "answer_text", "text": " hi "}, {"type": "answer_text", "text": " "}
    )
    assert [method for method, _ in sent] == ["send_message"]
    assert (await chat.session.scalars(select(Message.text))).one().strip() == "hi"


@pytest.mark.parametrize(
    ("action", "generator", "result", "method"),
    [
        (VOICE, "generate_voice", SimpleNamespace(audio_bytes=b"v"), "send_voice"),
        (PICTURE, "generate_picture", b"p", "send_photo"),
        (VIDEO, "generate_video_note", b"n", "send_video_note"),
        (SELFIE, "generate_photo", b"p", "send_photo"),
    ],
)
async def test_media_is_sent_or_the_user_is_told_why_not(
    chat, monkeypatch, action, generator, result, method
):
    monkeypatch.setattr(media_actions, "get_reference_photo_paths", lambda _: [Path("me.jpg")])
    monkeypatch.setattr(media_actions, "get_reference_photo_contents_for_paths", returns([]))
    monkeypatch.setattr(media_actions, generator, returns(result))
    assert [m for m, _ in await chat.run(action)] == [method]
    monkeypatch.setattr(media_actions, generator, returns(RuntimeError("model is down")))
    assert [m for m, _ in await chat.run(action)] == [method, "send_message"]


async def test_a_selfie_needs_a_reference_photo(chat, monkeypatch):
    monkeypatch.setattr(media_actions, "get_reference_photo_paths", lambda _: [])
    [(method, text)] = await chat.run(SELFIE)
    assert method == "send_message"
    assert text.startswith(Lexicon.PHOTO_REFERENCE_MISSING_MESSAGE[:20])


async def test_an_invented_time_zone_is_refused_and_the_next_action_still_runs(chat):
    move = {"type": "update_location", "location": "Moscow", "timezone": "Moscow"}
    sent = await chat.run(move, {"type": "answer_text", "text": "hi"})
    assert len(sent) == 1
    assert chat.user.timezone is None
    await chat.run({**move, "timezone": "Europe/Moscow"})
    assert chat.user.timezone == "Europe/Moscow"


async def test_tasks_are_scheduled_in_utc(chat):
    await chat.run(
        {"type": "schedule_task", "scheduled_at": "2030-01-01T03:00:00+03:00", "prompt": "a"},
        {"type": "schedule_task", "scheduled_at": "2030-01-01T00:00:00", "prompt": "b"},
        {"type": "read_without_reply", "reason": "busy", "follow_up_minutes": 0},
    )
    midnight = int(datetime(2030, 1, 1, tzinfo=UTC).timestamp())
    assert (await chat.session.scalars(select(Task.scheduled_at_ts))).all() == [midnight] * 2


def test_every_action_has_a_handler():
    from typing import get_args

    from bot.llm.response_model import Action

    assert set(actions.HANDLERS) == set(get_args(Action))
