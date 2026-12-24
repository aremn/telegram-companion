import os
import secrets
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

# Not setdefault(): the files of a user belong to the bot of the token, and the tests delete them.
os.environ["TELEGRAM_BOT_TOKEN"] = f"{123456789}:{secrets.token_urlsafe(27)}"
os.environ["GEMINI_API_KEY"] = secrets.token_urlsafe(32)
os.environ.setdefault("DB_URL", "sqlite+aiosqlite:///:memory:")

# The settings above must exist before the bot is imported.
from bot.bot.core.actions import process_response  # noqa: E402
from bot.llm.response_model import Response  # noqa: E402
from shared.models import Base, User  # noqa: E402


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
        chat=SimpleNamespace(id=kwargs.get("chat_id")),
        text=kwargs.get("text"),
        caption=kwargs.get("caption"),
        voice=media if method == "send_voice" else None,
        audio=None,
        photo=[media] if method == "send_photo" else None,
        video=None,
        video_note=media if method == "send_video_note" else None,
        media_group_id=None,
        forward_origin=None,
        reply_to_message=None,
    )


class FakeStorage:
    def __init__(self):
        self.deleted = []

    async def delete(self, key):
        self.deleted.append(key)

    async def save(self, content, category, mime_type):
        return SimpleNamespace(key="k", sha256="s", size=len(content), mime_type=mime_type)


@pytest.fixture
async def chat(monkeypatch):
    async def download(bot, file_id):
        return b"media"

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
            response = Response(actions=list(items))
            await process_response(response, bot, session, user, FakeStorage(), None)
            return bot.sent

        yield SimpleNamespace(run=run, bot=bot, session=session, user=user)
    await engine.dispose()
