from dataclasses import dataclass
from typing import Any

from aiogram import Bot
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.bot.core.messaging import _send_bot_text, _send_with_reply_and_migrate, save_message
from shared.models import MessageRole, User
from shared.storage import Storage


@dataclass
class Turn:
    """What the bot needs to act in one chat. Everything it sends is also saved to the history."""

    bot: Bot
    session: AsyncSession
    user: User
    storage: Storage
    chat_id: int

    async def say(self, text: str, reply_to: int | None = None) -> None:
        await _send_bot_text(
            self.bot,
            user=self.user,
            session=self.session,
            storage=self.storage,
            text=text,
            reply_to_message_id=reply_to,
            chat_id=self.chat_id,
        )

    async def send(self, method: Any, reply_to: int | None = None, **content: Any) -> None:
        sent = await _send_with_reply_and_migrate(
            method,
            user=self.user,
            session=self.session,
            chat_id=self.chat_id,
            reply_to_message_id=reply_to,
            **content,
        )
        await self.save(sent)

    async def save(self, sent: Message) -> None:
        await save_message(self.user, sent, self.session, self.storage, role=MessageRole.assistant)
