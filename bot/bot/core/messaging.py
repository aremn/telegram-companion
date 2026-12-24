from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from aiogram import Bot
from aiogram.types import (
    Message,
    MessageEntity,
    MessageOriginHiddenUser,
    MessageOriginUser,
)
from sqlalchemy import ColumnElement, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from telegramify_markdown import convert, split_entities

from bot.bot.prefs import LAST_CHAT_ID_KEY
from shared.models import MediaType, MessageRole
from shared.models import Message as DbMessage
from shared.models import User as DbUser
from shared.storage import Storage
from shared.user_state import get_user_preferences

MESSAGE_LIMIT = 4096  # of Telegram, in UTF-16 units


def formatted(markdown: str) -> tuple[str, list[MessageEntity]]:
    """Text and its formatting apart, so nothing the model writes can break Telegram's parser."""
    text, entities = convert(markdown)
    return text, [MessageEntity(**entity.to_dict()) for entity in entities]


def formatted_messages(markdown: str) -> list[tuple[str, list[MessageEntity]]]:
    """The same for a text that may be too long for one message."""
    return [
        (text, [MessageEntity(**entity.to_dict()) for entity in entities])
        for text, entities in split_entities(*convert(markdown), MESSAGE_LIMIT)
    ]


def chat_id_from(preferences: dict[str, str], user: DbUser) -> int:
    return int(preferences.get(LAST_CHAT_ID_KEY) or user.telegram_id)


async def get_chat_id(user: DbUser, session: AsyncSession) -> int:
    return chat_id_from(await get_user_preferences(session, user.id), user)


async def download_file(bot: Bot, file_id: str) -> bytes:
    file = await bot.get_file(file_id)
    content = await bot.download_file(file.file_path)
    return content.read()


async def save_message(
    user: DbUser,
    message: Message,
    session: AsyncSession,
    storage: Storage,
    bot: Bot,
    *,
    role: MessageRole = MessageRole.user,
) -> None:
    saved = DbMessage(
        message_telegram_id=message.message_id,
        chat_id=message.chat.id,
        role=role,
        text=message.text or message.caption,
        is_forward=message.forward_origin is not None,
        message_from_name=_forwarded_from(message),
        media_group_id=message.media_group_id,
        reply_to_telegram_id=(
            message.reply_to_message.message_id if message.reply_to_message else None
        ),
        user_id=user.id,
    )
    if media := _media(message):
        saved.media_type, file_id, mime_type = media
        content = await download_file(bot, file_id)
        stored = await storage.save(content, category="messages", mime_type=mime_type)
        saved.media_file_key = stored.key
        saved.media_sha256 = stored.sha256
        saved.media_size = stored.size
        saved.mime_type = stored.mime_type
    session.add(saved)
    await session.flush()

    if role == MessageRole.user:
        # Clearing the claim also covers a worker that claimed the user a moment ago.
        await session.execute(
            update(DbUser)
            .where(DbUser.id == user.id)
            .values(
                last_updated_at_ts=int(datetime.now(UTC).timestamp()),
                processing_started_at_ts=None,
            )
        )


async def get_last_message(
    user_id: int, role: MessageRole, session: AsyncSession, *conditions: ColumnElement[bool]
) -> DbMessage | None:
    return await session.scalar(
        select(DbMessage)
        .where(DbMessage.user_id == user_id, DbMessage.role == role, *conditions)
        .order_by(DbMessage.id.desc())
        .limit(1)
    )


def _media(message: Message) -> tuple[MediaType, str, str] | None:
    if message.voice:
        return MediaType.voice, message.voice.file_id, "audio/ogg"
    if message.audio:
        return MediaType.audio, message.audio.file_id, message.audio.mime_type or "audio/mpeg"
    if message.photo:
        return MediaType.photo, message.photo[-1].file_id, "image/jpeg"
    if message.video:
        return MediaType.video, message.video.file_id, message.video.mime_type or "video/mp4"
    if message.video_note:
        return MediaType.video_note, message.video_note.file_id, "video/mp4"
    return None


def _forwarded_from(message: Message) -> str | None:
    origin: Any = message.forward_origin
    if origin is None:
        return None
    if isinstance(origin, MessageOriginUser):
        return origin.sender_user.full_name
    if isinstance(origin, MessageOriginHiddenUser):
        return origin.sender_user_name
    return (origin.sender_chat if origin.type == "chat" else origin.chat).title
