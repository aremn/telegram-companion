from dataclasses import dataclass
from typing import Any

from aiogram import Bot
from aiogram.exceptions import TelegramMigrateToChat
from aiogram.types import Message, ReplyParameters
from sqlalchemy.ext.asyncio import AsyncSession

from bot.bot.core.messaging import (
    formatted,
    formatted_messages,
    get_last_message,
    save_message,
)
from bot.bot.prefs import LAST_CHAT_ID_KEY
from shared.models import MessageRole, User
from shared.storage import Storage
from shared.user_state import set_user_preference


@dataclass
class Turn:
    """What the bot needs to act in one chat. Everything it sends is also saved to the history."""

    bot: Bot
    session: AsyncSession
    user: User
    storage: Storage
    chat_id: int

    async def say(self, text: str, reply_to: int | None = None) -> None:
        for part, entities in formatted_messages(text):
            await self.send(self.bot.send_message, reply_to, text=part, entities=entities)
            reply_to = None  # only the first part is the reply

    async def send(self, method: Any, reply_to: int | None = None, **content: Any) -> None:
        reply = reply_to and ReplyParameters(message_id=reply_to, allow_sending_without_reply=True)
        try:
            sent = await method(chat_id=self.chat_id, reply_parameters=reply or None, **content)
        except TelegramMigrateToChat as moved:
            # The group became a supergroup: it has a new id, and its messages have new ids too.
            self.chat_id = moved.migrate_to_chat_id
            await set_user_preference(
                self.session, self.user.id, LAST_CHAT_ID_KEY, str(self.chat_id)
            )
            sent = await method(chat_id=self.chat_id, **content)
        await self.save(sent)

    async def save(self, sent: Message) -> None:
        await save_message(
            self.user, sent, self.session, self.storage, self.bot, role=MessageRole.assistant
        )

    async def delete_last(self) -> None:
        last = await get_last_message(self.user.id, MessageRole.assistant, self.session)
        if last:
            await self.bot.delete_message(self.chat_id, last.message_telegram_id)
            await self.session.delete(last)

    async def edit_last(self, text: str) -> None:
        last = await get_last_message(self.user.id, MessageRole.assistant, self.session)
        if last:
            text, entities = formatted(text)
            await self.bot.edit_message_text(
                text, chat_id=self.chat_id, message_id=last.message_telegram_id, entities=entities
            )
            last.text = text
