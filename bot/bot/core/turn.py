from dataclasses import dataclass
from typing import Any

from aiogram import Bot
from aiogram.exceptions import TelegramMigrateToChat
from aiogram.types import Message as TelegramMessage
from aiogram.types import ReplyParameters
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.bot.core.messaging import (
    formatted,
    formatted_messages,
    get_last_message,
    save_message,
)
from bot.bot.prefs import LAST_CHAT_ID_KEY
from shared.models import Message, MessageRole, Task, User
from shared.storage import Storage
from shared.user_state import set_user_preference


class ConversationGone(Exception):
    """The user cleared the memory or edited the message while the bot was answering it."""


def row(reason: Message | Task) -> Select[tuple[int]]:
    """Finds the message or the task the bot acts on, as long as it exists."""
    model = type(reason)
    return select(model.id).where(model.id == reason.id)


@dataclass
class Turn:
    """What the bot needs to act in one chat. Everything it sends is also saved to the history."""

    bot: Bot
    session: AsyncSession
    user: User
    storage: Storage
    chat_id: int
    reason: Select[tuple[int]] | None
    """The message the bot answers or the task it does. None if it opens the conversation itself."""

    async def check(self) -> None:
        """Waiting and drawing take a while, and then nothing old may be sent or remembered."""
        if self.reason is not None and await self.session.scalar(self.reason) is None:
            raise ConversationGone

    async def say(self, text: str, reply_to: int | None = None) -> None:
        for part, entities in formatted_messages(text):
            await self.send(self.bot.send_message, reply_to, text=part, entities=entities)
            reply_to = None  # only the first part is the reply

    async def send(self, method: Any, reply_to: int | None = None, **content: Any) -> None:
        await self.check()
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

    async def save(self, sent: TelegramMessage) -> None:
        # The memory may have been cleared while Telegram was sending. A later clearing waits for
        # this lock, so that it removes this message too.
        user = select(User.id).where(User.id == self.user.id)
        await self.session.execute(user.with_for_update(read=True, key_share=True))
        await self.check()
        await save_message(
            self.user, sent, self.session, self.storage, self.bot, role=MessageRole.assistant
        )

    async def _last_sent(self) -> Message | None:
        here = Message.chat_id == self.chat_id
        return await get_last_message(self.user.id, MessageRole.assistant, self.session, here)

    async def delete_last(self) -> None:
        last = await self._last_sent()
        if last:
            await self.bot.delete_message(self.chat_id, last.message_telegram_id)
            await self.session.delete(last)

    async def edit_last(self, text: str) -> None:
        last = await self._last_sent()
        if last:
            text, entities = formatted(text)
            await self.bot.edit_message_text(
                text, chat_id=self.chat_id, message_id=last.message_telegram_id, entities=entities
            )
            last.text = text
