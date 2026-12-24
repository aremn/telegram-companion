from __future__ import annotations

import logging
from datetime import UTC, datetime

from aiogram import Bot
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramMigrateToChat
from aiogram.types import BufferedInputFile, Message
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from telegramify_markdown import markdownify

from bot.bot.prefs import LAST_CHAT_ID_KEY
from shared.models import MediaType, MessageRole
from shared.models import Message as DbMessage
from shared.models import User as DbUser
from shared.storage import Storage
from shared.user_state import get_user_preferences, set_user_preference

logger = logging.getLogger(__name__)


def _parse_chat_id(value: str | None) -> int | None:
    if not value:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _resolve_chat_id_from_prefs(preferences: dict[str, str], fallback: int) -> int:
    chat_id = _parse_chat_id(preferences.get(LAST_CHAT_ID_KEY))
    return chat_id or fallback


async def _resolve_chat_id(user: DbUser, session: AsyncSession) -> int:
    preferences = await get_user_preferences(session, user.id)
    return _resolve_chat_id_from_prefs(preferences, user.telegram_id)


def _is_forwarded(msg: Message) -> bool:
    return bool(
        getattr(msg, "forward_from", None)
        or getattr(msg, "forward_from_chat", None)
        or getattr(msg, "forward_sender_name", None)
        or getattr(msg, "forward_from_message_id", None)
    )


async def download_file(message: Message, bot: Bot | None = None):
    bot = message.bot or bot
    if not bot:
        return None

    file_id = None
    if message.voice:
        file_id = message.voice.file_id
    elif message.audio:
        file_id = message.audio.file_id
    elif message.video:
        file_id = message.video.file_id
    elif message.video_note:
        file_id = message.video_note.file_id
    elif message.photo:
        photo_sizes = message.photo
        if photo_sizes:
            file_id = photo_sizes[-1].file_id
    assert file_id

    file = await bot.get_file(file_id)
    if not file or not file.file_size or file.file_size > 100 * 1024 * 1024:
        return None

    file_path = file.file_path
    if not file_path:
        return None

    bytes_io_file = await bot.download_file(file_path)
    if not bytes_io_file:
        return None
    return bytes_io_file.read(), file_path


async def save_message(
    user: DbUser,
    message: Message,
    session: AsyncSession,
    storage: Storage,
    *,
    role: MessageRole = MessageRole.user,
) -> None:
    media_file_key = None
    media_sha256 = None
    media_size = None
    mime_type = None

    if message.voice or message.audio or message.photo or message.video or message.video_note:
        downloaded = await download_file(message)
        if not downloaded:
            raise ValueError("Failed to download file")
        file_bytes, _remote_path = downloaded

        if message.voice:
            mime_type = "audio/ogg"
        elif message.audio:
            mime_type = message.audio.mime_type or "audio/mpeg"
        elif message.photo:
            mime_type = "image/jpeg"
        elif message.video:
            mime_type = message.video.mime_type or "video/mp4"
        elif message.video_note:
            mime_type = "video/mp4"
        else:
            raise ValueError("Unknown media type")

        stored_file = await storage.save(file_bytes, category="messages", mime_type=mime_type)
        media_file_key = stored_file.key
        media_sha256 = stored_file.sha256
        media_size = stored_file.size
        mime_type = stored_file.mime_type

    media_type = None
    if message.voice:
        media_type = MediaType.voice
    elif message.audio:
        media_type = MediaType.audio
    elif message.photo:
        media_type = MediaType.photo
    elif message.video:
        media_type = MediaType.video
    elif message.video_note:
        media_type = MediaType.video_note

    session.add(
        DbMessage(
            message_telegram_id=message.message_id,
            role=role,
            text=(
                message.text
                if message.text
                else (message.caption if getattr(message, "caption", None) else None)
            ),
            media_type=media_type,
            media_file_key=media_file_key,
            media_sha256=media_sha256,
            media_size=media_size,
            mime_type=mime_type,
            is_forward=_is_forwarded(message),
            message_from_name=(
                getattr(getattr(message, "forward_from", None), "full_name", None)
                or getattr(message, "forward_sender_name", None)
                or getattr(getattr(message, "forward_from_chat", None), "title", None)
            ),
            media_group_id=message.media_group_id if message.media_group_id else None,
            reply_to_telegram_id=message.reply_to_message.message_id
            if message.reply_to_message
            else None,
            user_id=user.id,
        )
    )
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


async def get_last_assistant_message(user_id: int, session: AsyncSession):
    return await session.scalar(
        select(DbMessage)
        .where(DbMessage.user_id == user_id)
        .where(DbMessage.role == MessageRole.assistant)
        .order_by(DbMessage.id.desc())
        .limit(1)
    )


async def get_last_user_message(user_id: int, session: AsyncSession):
    return await session.scalar(
        select(DbMessage)
        .where(DbMessage.user_id == user_id)
        .where(DbMessage.role == MessageRole.user)
        .order_by(DbMessage.id.desc())
        .limit(1)
    )


def _is_reply_not_found(exc: TelegramBadRequest) -> bool:
    return "message to be replied not found" in str(exc).lower()


async def _send_with_reply_fallback(send_func, *, reply_to_message_id: int | None = None, **kwargs):
    try:
        return await send_func(reply_to_message_id=reply_to_message_id, **kwargs)
    except TelegramBadRequest as exc:
        if reply_to_message_id and _is_reply_not_found(exc):
            return await send_func(reply_to_message_id=None, **kwargs)
        raise


async def _send_with_reply_and_migrate(
    send_func,
    *,
    user: DbUser,
    session: AsyncSession,
    chat_id: int,
    reply_to_message_id: int | None = None,
    **kwargs,
):
    try:
        return await _send_with_reply_fallback(
            send_func,
            reply_to_message_id=reply_to_message_id,
            chat_id=chat_id,
            **kwargs,
        )
    except TelegramMigrateToChat as exc:
        new_chat_id = int(exc.migrate_to_chat_id)
        await set_user_preference(session, user.id, LAST_CHAT_ID_KEY, str(new_chat_id))
        return await _send_with_reply_fallback(
            send_func,
            reply_to_message_id=reply_to_message_id,
            chat_id=new_chat_id,
            **kwargs,
        )


async def _send_bot_text(
    bot: Bot,
    *,
    user: DbUser,
    session: AsyncSession,
    storage: Storage,
    text: str,
    reply_to_message_id: int | None = None,
    reply_markup=None,
    chat_id: int | None = None,
):
    resolved_chat_id = chat_id or await _resolve_chat_id(user, session)
    formatted_text = markdownify(text)
    try:
        sent = await _send_with_reply_and_migrate(
            bot.send_message,
            user=user,
            session=session,
            chat_id=resolved_chat_id,
            text=formatted_text,
            reply_to_message_id=reply_to_message_id,
            reply_markup=reply_markup,
        )
    except TelegramBadRequest as exc:
        message = str(exc)
        if "can't parse entities" in message.lower():
            logger.warning(
                "Falling back to plain text due to Telegram parsing error: %s",
                message,
            )
            sent = await _send_with_reply_and_migrate(
                bot.send_message,
                user=user,
                session=session,
                chat_id=resolved_chat_id,
                text=text,
                reply_to_message_id=reply_to_message_id,
                reply_markup=reply_markup,
                parse_mode=None,
            )
        else:
            raise
    await save_message(user, sent, session, storage, role=MessageRole.assistant)
    return sent


async def _send_bot_text_html(
    bot: Bot,
    *,
    user: DbUser,
    session: AsyncSession,
    storage: Storage,
    text: str,
    reply_to_message_id: int | None = None,
    reply_markup=None,
    chat_id: int | None = None,
):
    resolved_chat_id = chat_id or await _resolve_chat_id(user, session)
    try:
        sent = await _send_with_reply_and_migrate(
            bot.send_message,
            user=user,
            session=session,
            chat_id=resolved_chat_id,
            text=text,
            reply_to_message_id=reply_to_message_id,
            reply_markup=reply_markup,
            parse_mode=ParseMode.HTML,
        )
    except TelegramBadRequest as exc:
        message = str(exc)
        if "can't parse entities" in message.lower():
            logger.warning(
                "Falling back to plain text due to Telegram parsing error: %s",
                message,
            )
            sent = await _send_with_reply_and_migrate(
                bot.send_message,
                user=user,
                session=session,
                chat_id=resolved_chat_id,
                text=text,
                reply_to_message_id=reply_to_message_id,
                reply_markup=reply_markup,
                parse_mode=None,
            )
        else:
            raise
    await save_message(user, sent, session, storage, role=MessageRole.assistant)
    return sent


async def _send_photo_with_caption(
    bot: Bot,
    *,
    user: DbUser,
    session: AsyncSession,
    chat_id: int,
    photo_bytes: bytes,
    filename: str,
    caption: str | None,
    reply_to_message_id: int | None,
):
    async def _send_photo(caption_text: str | None, reply_id: int | None):
        photo = BufferedInputFile(photo_bytes, filename=filename)
        return await _send_with_reply_and_migrate(
            bot.send_photo,
            user=user,
            session=session,
            chat_id=chat_id,
            photo=photo,
            caption=caption_text,
            reply_to_message_id=reply_id,
        )

    if not caption:
        return await _send_photo(None, reply_to_message_id)

    formatted_caption = markdownify(caption)
    try:
        return await _send_photo(formatted_caption, reply_to_message_id)
    except TelegramBadRequest as exc:
        message = str(exc)
        if "can't parse entities" in message.lower():
            logger.warning(
                "Falling back to plain caption due to Telegram parsing error: %s",
                message,
            )
            return await _send_photo(caption, reply_to_message_id)
        raise


async def delete_last_message(bot: Bot, session: AsyncSession, user: DbUser):
    last_message = await get_last_assistant_message(user.id, session)
    if not last_message:
        return
    assert last_message.message_telegram_id is not None
    chat_id = await _resolve_chat_id(user, session)
    await bot.delete_message(chat_id, last_message.message_telegram_id)
    await session.delete(last_message)


async def edit_last_message(bot: Bot, session: AsyncSession, user: DbUser, text: str):
    last_message = await get_last_assistant_message(user.id, session)
    if not last_message:
        return

    if last_message.message_telegram_id is None:
        logger.warning("Cannot edit message without telegram ID (might be tool call result)")
        return

    chat_id = await _resolve_chat_id(user, session)
    await bot.edit_message_text(
        markdownify(text),
        chat_id=chat_id,
        message_id=last_message.message_telegram_id,
    )
    last_message.text = text
