"""What a user receives for each action of the model."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import select

from bot.bot.core import actions, media_actions
from bot.bot.lexicon import Lexicon
from shared.config import config
from shared.models import Message, Task
from shared.user_state import set_user_preference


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
        (VOICE, "generate_voice", b"v", "send_voice"),
        (PICTURE, "generate_picture", b"p", "send_photo"),
        (VIDEO, "generate_video_note", b"n", "send_video_note"),
        (SELFIE, "generate_photo", b"p", "send_photo"),
    ],
)
async def test_media_is_sent_or_the_user_is_told_why_not(
    chat, monkeypatch, action, generator, result, method
):
    monkeypatch.setattr(media_actions, "get_reference_photo_paths", lambda *_: [Path("me.jpg")])
    monkeypatch.setattr(media_actions, "reference_photo_parts", lambda _: [])
    monkeypatch.setattr(media_actions, generator, returns(result))
    assert [m for m, _ in await chat.run(action)] == [method]
    monkeypatch.setattr(media_actions, generator, returns(RuntimeError("model is down")))
    assert [m for m, _ in await chat.run(action)] == [method, "send_message"]


async def test_the_user_is_told_if_the_reference_photo_cannot_be_read(chat, monkeypatch):
    monkeypatch.setattr(media_actions, "get_reference_photo_paths", lambda *_: [Path("no.jpg")])
    assert [method for method, _ in await chat.run(SELFIE)] == ["send_message"]


async def test_a_selfie_needs_a_reference_photo(chat, monkeypatch):
    monkeypatch.setattr(media_actions, "get_reference_photo_paths", lambda *_: [])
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


async def test_a_video_shows_the_photo_chosen_for_the_user(chat, monkeypatch, tmp_path):
    for name in ("a.png", "b.png"):
        (tmp_path / name).write_bytes(b"")
    await set_user_preference(chat.session, chat.user.id, "persona_reference_dir", str(tmp_path))
    await set_user_preference(chat.session, chat.user.id, "persona_reference_file", "b.png")
    monkeypatch.setattr(config, "reference_photos_limit", 1)
    shown = []

    async def generate(prompt, photos, speech):
        shown.extend(photo.name for photo in photos)
        return b"n"

    monkeypatch.setattr(media_actions, "generate_video_note", generate)
    await chat.run(VIDEO)
    assert shown == ["b.png"]
