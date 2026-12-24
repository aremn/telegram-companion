import asyncio
import logging
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

from google.genai.types import Content, Part

from shared.models import MediaType, MessageRole, User
from shared.models import Message as DbMessage
from shared.storage import Storage

logger = logging.getLogger(__name__)
MEDIA_SHOWN_FOR = timedelta(hours=1)
HISTORY_LIMIT = 60  # messages; the model can search the older ones


async def build_content_part_from_data(
    message: DbMessage,
    storage: Storage,
) -> Part | None:
    if message.media_type == MediaType.sticker:
        emoji = message.text or ""
        sticker_id = message.media_file_key or "unknown_sticker"
        return Part(text=f"<sticker id={sticker_id} emoji={emoji}>")

    if not message.media_file_key:
        return None

    if message.created_at < datetime.now(UTC) - MEDIA_SHOWN_FOR:
        return Part(text=f"<some stale file of type '{message.media_type}'>")
    if message.media_type not in {MediaType.photo, MediaType.voice, MediaType.audio}:
        return None
    try:
        content = await storage.read(message.media_file_key)
    except FileNotFoundError:
        logger.warning("The file of message %s is missing: %s", message.id, message.media_file_key)
        return Part(text="<missing file>")
    return Part.from_bytes(data=content, mime_type=message.mime_type)


async def build_message_from_media_group(
    media_group: list[DbMessage],
    storage: Storage,
) -> Content:
    parts = await asyncio.gather(
        *[
            build_content_part_from_data(message, storage)
            for message in media_group
            if message.media_file_key
        ]
    )
    filtered_parts = [part for part in parts if part]
    filtered_parts.append(Part(text=format_message(media_group[0])))

    return Content(role="user", parts=filtered_parts)


def format_message(message: DbMessage) -> str:
    datetime_str = (
        f" datetime={message.created_at.strftime('%Y-%m-%d %H:%M:%S')}"
        if message.created_at
        else ""
    )
    forwarded_from = f" forwarded_from={message.message_from_name}" if message.is_forward else ""
    reply_to = f" reply_to={message.reply_to_telegram_id}" if message.reply_to_telegram_id else ""
    msg_id = (
        message.message_telegram_id
        if message.message_telegram_id is not None
        else f"internal_{message.id}"
    )
    return (
        f"<message id={msg_id}{datetime_str}{forwarded_from}{reply_to}>"
        f"{message.text or ''}"
        "</message>"
    )


async def build_message(message: DbMessage, storage: Storage) -> Content:
    parts: list[Part] = [Part(text=format_message(message))]
    if message.media_file_key:
        media_part = await build_content_part_from_data(message, storage)
        if media_part:
            parts.insert(0, media_part)

    return Content(
        role="user" if message.role == MessageRole.user else "model",
        parts=parts,
    )


async def build_history(user: User, storage: Storage) -> list[Content]:
    return await build_messages(user.messages[-HISTORY_LIMIT:], storage)


async def build_messages(
    db_messages: Iterable[DbMessage],
    storage: Storage,
) -> list[Content]:
    messages: list[Content] = []

    media_group_to_process: list[DbMessage] = []
    tasks = []

    for message in db_messages:
        if message.media_group_id:
            media_group_to_process.append(message)
            continue

        if media_group_to_process:
            tasks.append(build_message_from_media_group(media_group_to_process, storage))
            media_group_to_process = []

        tasks.append(build_message(message, storage))

    if media_group_to_process:
        tasks.append(build_message_from_media_group(media_group_to_process, storage))

    if tasks:
        messages = await asyncio.gather(*tasks)

    return messages
