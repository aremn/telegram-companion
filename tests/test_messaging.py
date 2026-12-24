"""What is sent to Telegram and what is kept of a message."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from aiogram import Bot, Dispatcher, Router
from aiogram.exceptions import TelegramMigrateToChat
from aiogram.types import Chat, Message, Update
from sqlalchemy import event, select

from bot.bot.core.messaging import formatted, get_chat_id, save_message
from bot.bot.core.turn import Turn
from bot.bot.handlers.error import unknown_error_handler
from bot.bot.handlers.message import handle_edited_message, router
from bot.bot.lexicon import Lexicon
from bot.bot.middlewares.db import DbSessionMiddleware
from shared.models import Message as SavedMessage
from shared.user_state import is_user_muted, set_user_mute
from tests.conftest import FakeStorage, sent_message

PERSON = {"id": 5, "is_bot": False, "first_name": "Ann", "last_name": "Lee"}
CHANNEL = {"id": -5, "type": "channel", "title": "News"}


@pytest.mark.parametrize("text", ["*привет", "a_b_c [x", "1. раз! (два) #три", "```\ncode"])
def test_unfinished_markdown_is_sent_as_plain_text(text):
    sent, entities = formatted(text)
    assert sent
    assert all(0 <= entity.offset < entity.offset + entity.length for entity in entities)


def test_formatting_is_kept_and_counted_in_utf16():
    text, [bold] = formatted("😂 **да**")
    assert (text, bold.type, bold.offset, bold.length) == ("😂 да", "bold", 3, 2)


@pytest.mark.parametrize(
    ("origin", "name"),
    [
        ({"type": "user", "sender_user": PERSON}, "Ann Lee"),
        ({"type": "hidden_user", "sender_user_name": "Someone"}, "Someone"),
        ({"type": "channel", "chat": CHANNEL, "message_id": 1}, "News"),
        ({"type": "chat", "sender_chat": {**CHANNEL, "type": "group"}}, "News"),
    ],
)
async def test_the_source_of_a_forwarded_message_is_kept(chat, origin, name):
    message = Message.model_validate(
        {
            "message_id": 1,
            "date": datetime.now(UTC),
            "chat": Chat(id=1, type="private"),
            "text": "look",
            "forward_origin": {"date": 0, **origin},
        }
    )
    await save_message(chat.user, message, chat.session, None, None)
    saved = await chat.session.scalar(select(SavedMessage))
    assert (saved.is_forward, saved.message_from_name) == (True, name)


async def test_a_text_too_long_for_telegram_is_sent_in_parts(chat):
    text = "\n".join(["😀 слово"] * 700)
    sent = await chat.run({"type": "answer_text", "text": text})
    assert len(sent) == 2
    assert all(len(part.encode("utf-16-le")) // 2 <= 4096 for _, part in sent)
    assert "".join(part for _, part in sent).count("слово") == 700


async def test_a_typo_correction_is_not_read_as_markup(chat):
    assert await chat.run({"type": "typo_correction", "correction": "*привет"}) == [
        ("send_message", "*привет")
    ]


async def test_when_the_group_moves_the_message_follows_and_the_new_chat_is_remembered(chat):
    calls = []

    async def send(chat_id, reply_parameters=None, **content):
        calls.append((chat_id, reply_parameters))
        if chat_id == 1:
            raise TelegramMigrateToChat(method=None, message="moved", migrate_to_chat_id=-100)
        return sent_message(1, "send_message", content)

    turn = Turn(chat.bot, chat.session, chat.user, FakeStorage(), 1, None)
    await turn.send(send, reply_to=9, text="hi")
    first, second = calls
    assert first[1].allow_sending_without_reply  # the user may have deleted the message
    assert second == (-100, None)
    assert await get_chat_id(chat.user, chat.session) == -100


@pytest.mark.parametrize(
    ("content", "handler"),
    [
        ({"audio": {"duration": 1, "file_size": 21 * 1024 * 1024}}, "handle_large_recording"),
        ({"voice": {"duration": 1, "file_size": 21 * 1024 * 1024}}, "handle_large_recording"),
        ({"audio": {"duration": 1, "file_size": 1024}}, "handle_message"),
        ({"voice": {"duration": 1}}, "handle_message"),
        ({"text": "hi"}, "handle_message"),
    ],
)
async def test_a_recording_telegram_will_not_give_has_its_own_answer(content, handler):
    for media in content.values():
        if isinstance(media, dict):
            media.update(file_id="f", file_unique_id="u")
    message = Message.model_validate(
        {"message_id": 1, "date": 0, "chat": {"id": 1, "type": "private"}, **content}
    )
    names = [
        candidate.callback.__name__
        for candidate in router.message.handlers
        if (await candidate.check(message, bot=None))[0]
    ]
    assert names[0] == handler


async def test_an_edit_removes_everything_after_it_even_from_the_same_second(chat, monkeypatch):
    def message(message_id, text, chat_id=-7):
        person = {"id": chat.user.telegram_id, "is_bot": False, "first_name": "U"}
        fields = {"chat": {"id": chat_id, "type": "group"}, "from": person, "text": text}
        now = datetime.now(UTC)
        return Message.model_validate({"message_id": message_id, "date": now, **fields})

    deleted = []

    async def delete_messages(chat_id, message_ids):
        deleted.append((chat_id, message_ids))

    monkeypatch.setattr(chat.bot, "delete_messages", delete_messages, raising=False)
    for message_id, text in ((1, "before"), (2, "typo"), (3, "after")):
        await save_message(chat.user, message(message_id, text), chat.session, None, None)
    after = await chat.session.scalar(select(SavedMessage).where(SavedMessage.text == "after"))
    after.media_file_key = "photo"
    storage = FakeStorage()
    await handle_edited_message(message(2, "fixed").as_(chat.bot), chat.session, storage)
    assert storage.deleted == ["photo"]
    texts = (await chat.session.scalars(select(SavedMessage.text).order_by(SavedMessage.id))).all()
    assert texts == ["before", "fixed"]
    assert deleted == [(-7, [3])]

    # The same numbers in another chat belong to other people.
    await save_message(chat.user, message(4, "private", 1), chat.session, None, None)
    await handle_edited_message(message(2, "again").as_(chat.bot), chat.session, storage)
    assert deleted == [(-7, [3])]
    await handle_edited_message(message(2, "elsewhere", 1).as_(chat.bot), chat.session, storage)
    texts = (await chat.session.scalars(select(SavedMessage.text).order_by(SavedMessage.id))).all()
    assert texts == ["before", "again"]


async def test_a_failed_handler_saves_nothing_even_if_the_user_is_told():
    log = []

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def commit(self):
            log.append("commit")

        async def rollback(self):
            log.append("rollback")

    router = Router()

    @router.edited_message()
    async def fail(_):
        raise RuntimeError

    @router.errors()
    async def tell(_):
        log.append("told")

    dispatcher = Dispatcher()
    dispatcher.update.outer_middleware(DbSessionMiddleware(Session, None))
    dispatcher.include_router(router)
    chat = {"id": 1, "type": "private"}
    message = {"message_id": 1, "date": 0, "edit_date": 1, "chat": chat, "text": "a"}
    update = Update.model_validate({"update_id": 1, "edited_message": message})
    await dispatcher.feed_update(Bot("1:a"), update)
    assert log == ["rollback", "told"]


@pytest.mark.parametrize("kind", ["message", "edited_message"])
async def test_the_user_is_told_about_an_error(kind):
    told = []

    async def answer(text):
        told.append(text)

    update = SimpleNamespace(**{"message": None, "edited_message": None})
    setattr(update, kind, SimpleNamespace(answer=answer))
    await unknown_error_handler(SimpleNamespace(update=update, exception=RuntimeError()))
    assert told == [Lexicon.UNKNOWN_ERROR_MESSAGE]


async def test_a_mute_ends_without_a_write_before_the_reply(chat):
    now = int(datetime.now(UTC).timestamp())
    await set_user_mute(chat.session, chat.user.id, now + 60, None)
    assert await is_user_muted(chat.session, chat.user.id)
    await set_user_mute(chat.session, chat.user.id, now - 1, None)
    await chat.session.commit()

    writes = []
    event.listen(chat.session.sync_session, "before_flush", lambda *_: writes.append(1))
    assert not await is_user_muted(chat.session, chat.user.id)
    assert not writes
