"""Actions that generate a voice message, an image or a video first."""

import logging
from collections.abc import Awaitable
from datetime import datetime
from typing import Any

from aiogram.types import BufferedInputFile
from sqlalchemy import select

from bot.bot.core.messaging import _send_photo_with_caption
from bot.bot.core.turn import Turn
from bot.bot.lexicon import Lexicon
from bot.llm import generate_photo, generate_picture, generate_video_note, generate_voice
from bot.llm.preprocessors_genai import build_messages
from bot.llm.reference_photos import (
    get_reference_photo_contents_for_paths,
    get_reference_photo_paths,
)
from bot.llm.response_model import (
    ActionAnswerVoice,
    ActionSendMyPhoto,
    ActionSendMyVideoNote,
    ActionSendPicture,
)
from shared.models import Message
from shared.user_state import get_user_preferences

logger = logging.getLogger(__name__)


async def send_voice(turn: Turn, action: ActionAnswerVoice) -> None:
    voice = await _generated(
        turn,
        action,
        generate_voice(action.text, action.style_prompt),
        Lexicon.VOICE_GENERATION_FAILED_MESSAGE,
    )
    if voice:
        file = _file(turn, "voice", "ogg", voice.audio_bytes)
        await turn.send(turn.bot.send_voice, action.reply_to_message_id, voice=file)


async def send_video_note(turn: Turn, action: ActionSendMyVideoNote) -> None:
    video = await _generated(
        turn,
        action,
        generate_video_note(action.prompt, speech=action.speech),
        Lexicon.VIDEO_GENERATION_FAILED_MESSAGE,
    )
    if video:
        file = _file(turn, "video_note", "mp4", video)
        await turn.send(turn.bot.send_video_note, action.reply_to_message_id, video_note=file)


async def send_picture(turn: Turn, action: ActionSendPicture) -> None:
    prompt = f"{action.prompt}\nAspect ratio: {action.aspect_ratio}."
    picture = await _generated(
        turn, action, generate_picture(prompt), Lexicon.PHOTO_GENERATION_FAILED_MESSAGE
    )
    if picture:
        await _send_photo(turn, action, "picture", picture)


async def send_selfie(turn: Turn, action: ActionSendMyPhoto) -> None:
    preferences = await get_user_preferences(turn.session, turn.user.id)
    paths = get_reference_photo_paths(preferences.get("persona_reference_dir") or None)
    chosen = [path for path in paths if path.name == preferences.get("persona_reference_file")]
    paths = chosen or paths
    if not paths:
        logger.error("No reference photos found for photo generation")
        await turn.say(Lexicon.PHOTO_REFERENCE_MISSING_MESSAGE, action.reply_to_message_id)
        return

    messages = await turn.session.scalars(
        select(Message)
        .where(Message.user_id == turn.user.id)
        .where(Message.message_telegram_id.in_(action.relevant_photos_message_ids))
        .order_by(Message.created_at_ts.asc())
    )
    photo = await _generated(
        turn,
        action,
        generate_photo(
            turn.user.id,
            action.prompt,
            await get_reference_photo_contents_for_paths(paths),
            await build_messages(messages.all(), turn.storage),
            action.aspect_ratio,
        ),
        Lexicon.PHOTO_GENERATION_FAILED_MESSAGE,
    )
    if photo:
        await _send_photo(turn, action, "photo", photo)


async def _generated(turn: Turn, action: Any, generation: Awaitable[Any], failure: str) -> Any:
    """Wait for the model. If it fails, the user is told, because they asked for a result."""
    try:
        result = await generation
    except Exception:
        logger.exception("Generation failed: %s", action.type)
        result = None
    if not result:
        await turn.say(failure, action.reply_to_message_id)
    return result


async def _send_photo(turn: Turn, action: Any, name: str, content: bytes) -> None:
    sent = await _send_photo_with_caption(
        turn.bot,
        user=turn.user,
        session=turn.session,
        chat_id=turn.chat_id,
        photo_bytes=content,
        filename=_file_name(turn, name, "png"),
        caption=action.caption,
        reply_to_message_id=action.reply_to_message_id,
    )
    await turn.save(sent)


def _file(turn: Turn, name: str, extension: str, content: bytes) -> BufferedInputFile:
    return BufferedInputFile(content, filename=_file_name(turn, name, extension))


def _file_name(turn: Turn, name: str, extension: str) -> str:
    return f"{name}_{turn.user.telegram_id}_{datetime.now():%Y-%m-%d_%H-%M-%S}.{extension}"
