import os
import secrets
import unittest

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from shared.models import Base, Message, MessageRole, User


class ConversationResetTests(unittest.IsolatedAsyncioTestCase):
    async def test_reset_preserves_other_users(self):
        os.environ["TELEGRAM_BOT_TOKEN"] = f"{123456789}:{secrets.token_urlsafe(27)}"
        os.environ["GEMINI_API_KEY"] = secrets.token_urlsafe(32)
        os.environ["DB_URL"] = "sqlite+aiosqlite:///:memory:"
        from bot.bot.core.reset import wipe_user_conversation_state_scoped

        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as session:
                first = User(
                    telegram_id=1, telegram_username="first", first_name="First", last_name=None
                )
                second = User(
                    telegram_id=2, telegram_username="second", first_name="Second", last_name=None
                )
                session.add_all([first, second])
                await session.flush()
                session.add_all(
                    [
                        Message(role=MessageRole.user, text="first message", user_id=first.id),
                        Message(role=MessageRole.user, text="second message", user_id=second.id),
                    ]
                )
                await session.commit()
                await wipe_user_conversation_state_scoped(session, first, wipe_files=False)
                await session.commit()
                remaining = (await session.scalars(select(Message))).all()
                self.assertEqual(
                    [(message.user_id, message.text) for message in remaining],
                    [(second.id, "second message")],
                )
                self.assertEqual(len((await session.scalars(select(User))).all()), 2)
        finally:
            await engine.dispose()


if __name__ == "__main__":
    unittest.main()
