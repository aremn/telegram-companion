"""What is left of a conversation after the user asks to forget it."""

from types import SimpleNamespace

import pytest
from sqlalchemy import select

from bot.bot.handlers.message import clear_memory_command
from bot.llm.agent_log import AGENT_LOG_DIR, log_agent_event
from shared.models import MediaType, Message, MessageRole, User
from shared.storage.local import LocalStorage
from shared.user_state import get_user_preferences, set_user_preference


@pytest.fixture
def storage(tmp_path):
    return LocalStorage(tmp_path)


async def test_everything_of_the_user_is_forgotten_and_nothing_of_the_others(chat, storage):
    session, user = chat.session, chat.user
    other = User(telegram_id=2, telegram_username=None, first_name="O", last_name=None)
    session.add(other)
    await session.flush()

    async def send_photo(owner, content):
        stored = await storage.save(content, category="messages", mime_type="image/png")
        message = Message(role=MessageRole.user, text="t", user_id=owner.id)
        message.media_type, message.media_file_key = MediaType.photo, stored.key
        session.add(message)
        return stored.key

    user.location, user.timezone = "Oslo", "Europe/Oslo"
    for key in ("favourite_food", "persona_name", "last_chat_id"):
        await set_user_preference(session, user.id, key, "1")
    private = await send_photo(user, b"private")
    shared = await send_photo(user, b"shared")
    assert await send_photo(other, b"shared") == shared
    await session.commit()
    await log_agent_event(user.id, {"text": "secret"})

    async def answer(text):
        pass

    command = SimpleNamespace(from_user=SimpleNamespace(id=user.telegram_id), answer=answer)
    await clear_memory_command(command, session, storage)

    assert (await session.scalars(select(Message.user_id))).all() == [other.id]
    assert (user.location, user.timezone) == (None, None)
    assert set(await get_user_preferences(session, user.id)) == {"persona_name", "last_chat_id"}
    assert not storage.path(private).exists()
    assert await storage.read(shared) == b"shared"
    assert not (AGENT_LOG_DIR / f"user_{user.id}").exists()
