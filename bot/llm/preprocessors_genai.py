import asyncio
import io
import logging
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

from google.genai.types import Content, File, FileData, Part

from bot.llm.clients import genai_client
from shared.models import MediaType, MessageRole, User
from shared.models import Message as DbMessage
from shared.storage import Storage

logger = logging.getLogger(__name__)
HISTORY_LIMIT = 60  # messages; the model can search the older ones

file_upload_locks: dict[str, asyncio.Lock] = {}
uploaded_files_cache: dict[str, File] = {}


def normalize_google_file_name(name: str) -> str:
    from slugify import slugify

    slug = slugify(name, separator="-")
    return slug.strip("-")[:40].strip("-")


async def ensure_file_uploaded(message_key: str, media_data: bytes, media_type: MediaType):
    normalized_name = normalize_google_file_name(message_key)
    cached = uploaded_files_cache.get(normalized_name)
    if cached is not None:
        logger.debug("Reusing cached uploaded file %s", normalized_name)
        return cached

    lock = file_upload_locks.setdefault(normalized_name, asyncio.Lock())

    async with lock:
        cached_inside = uploaded_files_cache.get(normalized_name)
        if cached_inside is not None:
            logger.debug("Reusing cached uploaded file %s", normalized_name)
            return cached_inside

        file = io.BytesIO(media_data)
        mime_type = "image/jpeg" if media_type == MediaType.photo else "audio/wav"

        try:
            uploaded_file = await genai_client.aio.files.upload(
                file=file,
                config={
                    "display_name": normalized_name,
                    "mime_type": mime_type,
                },
            )
        except Exception as exc:
            raise ValueError(f"Error uploading file: {exc}") from exc

        uploaded_files_cache[normalized_name] = uploaded_file
        uploaded_name = uploaded_file.name or normalized_name
        logger.debug("Uploaded file %s", uploaded_name)
        return uploaded_file


async def build_content_part_from_data(
    message: DbMessage,
    storage: Storage,
) -> Part | None:
    message_key = f"{message.user_id}_{message.id}"

    if message.media_type == MediaType.sticker:
        emoji = message.text or ""
        sticker_id = message.media_file_key or "unknown_sticker"
        return Part(text=f"<sticker id={sticker_id} emoji={emoji}>")

    if not message.media_file_key:
        return None

    try:
        media_data = await storage.read(message.media_file_key)
    except FileNotFoundError:
        logger.warning(
            "Media file not found in storage (key=%s, message_id=%s). Skipping media part.",
            message.media_file_key,
            message.id,
        )
        return Part(text=f"<missing file key={message.media_file_key}>")

    media_type = message.media_type

    if not media_data:
        return None

    if message.created_at < datetime.now(UTC) - timedelta(hours=1):
        return Part(text=f"<some stale file of type '{media_type}'>")

    if media_type in [MediaType.photo, MediaType.voice, MediaType.audio]:
        file = await ensure_file_uploaded(message_key, media_data, media_type)
        return Part(
            file_data=FileData(
                file_uri=file.uri or "",
                mime_type=file.mime_type or "",
            )
        )
    return None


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
