from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from aiogram import Bot
from aiogram.types import BufferedInputFile, ReactionTypeEmoji
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.bot.core.messaging import (
    _resolve_chat_id,
    _send_bot_text,
    _send_photo_with_caption,
    _send_with_reply_and_migrate,
    delete_last_message,
    edit_last_message,
    save_message,
)
from bot.bot.lexicon import Lexicon
from bot.llm import (
    ContentFilterError,
    generate_photo,
    generate_picture,
    generate_video_note,
    generate_voice,
)
from bot.llm.preprocessors_genai import build_messages
from bot.llm.reference_photos import (
    get_reference_photo_contents_for_paths,
    get_reference_photo_paths,
)
from bot.llm.response_model import (
    Action,
    ActionAnswerText,
    ActionAnswerVoice,
    ActionCooldown,
    ActionDeleteLastMessage,
    ActionEditLastMessage,
    ActionForwardOldMessage,
    ActionReaction,
    ActionReadWithoutReply,
    ActionScheduleTask,
    ActionSendMyPhoto,
    ActionSendMyVideoNote,
    ActionSendPicture,
    ActionSetPreference,
    ActionTypoCorrection,
    ActionUpdateLocation,
    ActionWait,
    Response,
)
from shared.models import Message as DbMessage
from shared.models import MessageRole, Mood, PersonaState, Task, TaskStatus
from shared.storage import Storage
from shared.user_state import (
    get_user_preferences,
    is_internal_preference,
    set_user_mute,
    set_user_preference,
)

logger = logging.getLogger(__name__)


def _safe_user_id(user) -> int | None:
    try:
        identity = sa_inspect(user).identity
    except Exception:
        return None
    if not identity:
        return None
    try:
        return int(identity[0])
    except Exception:
        return None


def normalize_actions(actions: list[Action]) -> list[Action]:
    normalized: list[Action] = []

    for action in actions:
        if isinstance(action, ActionAnswerText):
            trimmed = action.text.strip()
            if not trimmed:
                continue
            normalized.append(action.model_copy(update={"text": trimmed}))
        elif isinstance(action, ActionReaction):
            normalized.append(action)
        else:
            normalized.append(action)

    return normalized


async def process_action(
    action: Action, bot: Bot, session: AsyncSession, user, storage: Storage
) -> None:
    chat_id = await _resolve_chat_id(user, session)
    if isinstance(action, ActionAnswerText):
        logger.info("Sending text to %s: %s...", user.telegram_id, action.text[:50])
        sent = await _send_bot_text(
            bot,
            user=user,
            session=session,
            storage=storage,
            text=action.text,
            reply_to_message_id=action.reply_to_message_id,
            chat_id=chat_id,
        )
        logger.info("Text sent, message_id=%s", sent.message_id)
        return

    if isinstance(action, ActionReaction):
        await bot.set_message_reaction(
            chat_id=chat_id,
            message_id=action.message_id,
            reaction=[ReactionTypeEmoji(emoji=action.reaction)],
        )
        return

    if isinstance(action, ActionWait):
        await asyncio.sleep(float(action.wait_time) / 1000)
        return

    if isinstance(action, ActionDeleteLastMessage):
        await delete_last_message(bot, session, user)
        return

    if isinstance(action, ActionEditLastMessage):
        await edit_last_message(bot, session, user, action.text)
        return

    if isinstance(action, ActionAnswerVoice):
        voice = await generate_voice(action.text, action.style_prompt)
        filename = f"voice_{user.telegram_id}_{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}.ogg"
        voice_input = BufferedInputFile(voice.audio_bytes, filename=filename)
        sent = await _send_with_reply_and_migrate(
            bot.send_voice,
            user=user,
            session=session,
            chat_id=chat_id,
            voice=voice_input,
            reply_to_message_id=action.reply_to_message_id,
        )
        file_id = getattr(getattr(sent, "voice", None), "file_id", None)
        logger.info("Generated voice bytes=%d file_id=%s", len(voice.audio_bytes), file_id)
        await save_message(user, sent, session, storage, role=MessageRole.assistant)
        return

    if isinstance(action, ActionSendMyPhoto):
        relevant_messages = (
            await session.scalars(
                select(DbMessage)
                .where(DbMessage.user_id == user.id)
                .where(DbMessage.message_telegram_id.in_(action.relevant_photos_message_ids))
                .order_by(DbMessage.created_at_ts.asc())
            )
        ).all()

        logger.info("Messages for photo generation: len=%s", len(relevant_messages))

        preferences = await get_user_preferences(session, user.id)
        reference_dir = preferences.get("persona_reference_dir") or None
        reference_file = preferences.get("persona_reference_file") or None

        reference_paths = get_reference_photo_paths(reference_dir)
        if reference_file:
            filtered = [path for path in reference_paths if path.name == reference_file]
            if filtered:
                reference_paths = filtered
        if not reference_paths:
            logger.error("No reference photos found for photo generation")
            await _send_bot_text(
                bot,
                user=user,
                session=session,
                storage=storage,
                text=Lexicon.PHOTO_REFERENCE_MISSING_MESSAGE,
                reply_to_message_id=action.reply_to_message_id,
                chat_id=chat_id,
            )
            return

        reference_contents = await get_reference_photo_contents_for_paths(reference_paths)
        photo_bytes = await generate_photo(
            user.id,
            action.prompt,
            reference_contents,
            await build_messages(relevant_messages, storage),
            action.aspect_ratio,
        )
        if not photo_bytes:
            logger.error("Failed to generate photo")
            await _send_bot_text(
                bot,
                user=user,
                session=session,
                storage=storage,
                text=Lexicon.PHOTO_GENERATION_FAILED_MESSAGE,
                reply_to_message_id=action.reply_to_message_id,
                chat_id=chat_id,
            )
            return

        filename = f"photo_{user.telegram_id}_{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}.png"
        sent = await _send_photo_with_caption(
            bot,
            user=user,
            session=session,
            chat_id=chat_id,
            photo_bytes=photo_bytes,
            filename=filename,
            caption=action.caption,
            reply_to_message_id=action.reply_to_message_id,
        )
        assert sent.photo
        logger.info("Generated photo %s", sent.photo[-1].file_id)
        await save_message(user, sent, session, storage, role=MessageRole.assistant)
        return

    if isinstance(action, ActionSendPicture):
        prompt = action.prompt
        if action.aspect_ratio:
            prompt = f"{prompt}\nAspect ratio: {action.aspect_ratio}."

        try:
            photo_bytes = await generate_picture(prompt)
        except ContentFilterError as exc:
            logger.error("Picture generation blocked: %s", exc)
            await _send_bot_text(
                bot,
                user=user,
                session=session,
                storage=storage,
                text=Lexicon.PHOTO_GENERATION_FAILED_MESSAGE,
                reply_to_message_id=action.reply_to_message_id,
                chat_id=chat_id,
            )
            return
        except Exception as exc:
            logger.error("Picture generation error: %s", exc)
            await _send_bot_text(
                bot,
                user=user,
                session=session,
                storage=storage,
                text=Lexicon.PHOTO_GENERATION_FAILED_MESSAGE,
                reply_to_message_id=action.reply_to_message_id,
                chat_id=chat_id,
            )
            return

        if not photo_bytes:
            logger.error("Failed to generate picture")
            await _send_bot_text(
                bot,
                user=user,
                session=session,
                storage=storage,
                text=Lexicon.PHOTO_GENERATION_FAILED_MESSAGE,
                reply_to_message_id=action.reply_to_message_id,
                chat_id=chat_id,
            )
            return

        filename = f"picture_{user.telegram_id}_{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}.png"
        sent = await _send_photo_with_caption(
            bot,
            user=user,
            session=session,
            chat_id=chat_id,
            photo_bytes=photo_bytes,
            filename=filename,
            caption=action.caption,
            reply_to_message_id=action.reply_to_message_id,
        )
        assert sent.photo
        logger.info("Generated picture %s", sent.photo[-1].file_id)
        await save_message(user, sent, session, storage, role=MessageRole.assistant)
        return

    if isinstance(action, ActionSendMyVideoNote):
        try:
            video_bytes = await generate_video_note(action.prompt, speech=action.speech)
        except Exception as exc:
            logger.error("Failed to generate video note: %s", exc)
            await _send_bot_text(
                bot,
                user=user,
                session=session,
                storage=storage,
                text="не получилось собрать кружок, сорян. давай пока текстом.",
                reply_to_message_id=action.reply_to_message_id,
                chat_id=chat_id,
            )
            return

        filename = (
            f"video_note_{user.telegram_id}_{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}.mp4"
        )
        video_input = BufferedInputFile(video_bytes, filename=filename)
        sent = await _send_with_reply_and_migrate(
            bot.send_video_note,
            user=user,
            session=session,
            chat_id=chat_id,
            video_note=video_input,
            reply_to_message_id=action.reply_to_message_id,
        )
        assert sent.video_note
        logger.info(
            "Generated video note bytes=%d file_id=%s",
            len(video_bytes),
            sent.video_note.file_id,
        )
        await save_message(user, sent, session, storage, role=MessageRole.assistant)
        return

    if isinstance(action, ActionScheduleTask):
        scheduled_at = action.scheduled_at
        if scheduled_at.tzinfo is None:
            logger.warning(
                "schedule_task received naive datetime; assuming UTC. iso=%s",
                scheduled_at.isoformat(),
            )
            scheduled_at = scheduled_at.replace(tzinfo=UTC)
        scheduled_at_utc = scheduled_at.astimezone(UTC)
        scheduled_at_ts = int(scheduled_at_utc.timestamp())

        task = Task(
            user_id=user.id,
            scheduled_at_ts=scheduled_at_ts,
            prompt=action.prompt,
            description=action.description,
            status=TaskStatus.pending,
        )
        session.add(task)
        await session.flush()
        logger.info(
            "Scheduled task %s for user %s at %s (ts=%s)",
            task.id,
            user.telegram_id,
            scheduled_at_utc.isoformat(),
            scheduled_at_ts,
        )
        return

    if isinstance(action, ActionUpdateLocation):
        user.location = action.location
        user.timezone = action.timezone

        persona_state = await session.scalar(
            select(PersonaState).where(PersonaState.user_id == user.id)
        )
        if not persona_state:
            persona_state = PersonaState(
                user_id=user.id,
                current_mood=Mood.neutral,
                energy_level=3,
                mood_reason="залипаю в телефоне",
                last_day_summary="только начали общаться, ничего срочного не делаю",
                closeness=5,
                trust=5,
                affection=5,
            )
            session.add(persona_state)

        await session.flush()
        logger.info(
            "Updated location for user %s: %s, timezone=%s",
            user.telegram_id,
            action.location,
            action.timezone,
        )
        return

    if isinstance(action, ActionTypoCorrection):
        sent = await _send_with_reply_and_migrate(
            bot.send_message,
            user=user,
            session=session,
            chat_id=chat_id,
            text=action.correction,
        )
        await save_message(user, sent, session, storage, role=MessageRole.assistant)
        logger.info("Sent typo correction to %s: %s", user.telegram_id, action.correction)
        return

    if isinstance(action, ActionReadWithoutReply):
        logger.info(
            "Read without reply for user %s: %s, follow_up=%s min",
            user.telegram_id,
            action.reason,
            action.follow_up_minutes,
        )
        if action.follow_up_minutes > 0:
            follow_up_at = datetime.now(UTC) + timedelta(minutes=action.follow_up_minutes)
            task = Task(
                user_id=user.id,
                scheduled_at_ts=int(follow_up_at.timestamp()),
                prompt=f"Ответь на последнее сообщение (было отложено: {action.reason})",
                description=f"Delayed reply: {action.reason}",
                status=TaskStatus.pending,
            )
            session.add(task)
            await session.flush()
            logger.info("Scheduled follow-up task for %s", follow_up_at.isoformat())
        return

    if isinstance(action, ActionCooldown):
        duration = max(int(action.duration_minutes), 0)
        until_ts = int(datetime.now(UTC).timestamp()) + duration * 60
        await set_user_mute(session, user.id, until_ts, action.reason)
        logger.info(
            "Muted user %s for %s minutes (until %s). reason=%s",
            user.telegram_id,
            duration,
            datetime.fromtimestamp(until_ts, tz=UTC).isoformat(),
            action.reason,
        )
        return

    if isinstance(action, ActionSetPreference):
        if is_internal_preference(action.key):
            logger.warning("The model tried to change %s of user %s", action.key, user.id)
            return
        await set_user_preference(session, user.id, action.key, action.value)
        logger.info(
            "Stored preference for user %s: %s=%s", user.telegram_id, action.key, action.value
        )
        return

    if isinstance(action, ActionForwardOldMessage):
        await _send_bot_text(
            bot,
            user=user,
            session=session,
            storage=storage,
            text=action.context,
            chat_id=chat_id,
        )
        logger.info("Forwarded old topic to %s: %s", user.telegram_id, action.reference_topic)
        return

    raise ValueError(f"Unknown action: {action}")


async def process_response(
    response: Response, bot: Bot, session: AsyncSession, user, storage: Storage
) -> None:
    logger.info("Processing %d actions", len(response.actions))
    user_id = _safe_user_id(user)
    for idx, action in enumerate(normalize_actions(response.actions), start=1):
        try:
            logger.info("Processing action %d: %s", idx, action.type)
            await process_action(action, bot, session, user, storage)
            try:
                await session.commit()
            except Exception:
                logger.exception(
                    "Failed to commit after action %s for user %s",
                    action.type,
                    user_id,
                )
                try:
                    await session.rollback()
                except Exception:
                    pass
                try:
                    await session.refresh(user)
                except Exception:
                    pass
            logger.info("Action %d completed", idx)
        except Exception as exc:
            logger.error(
                "Error processing action %s for user %s: %s",
                action.type,
                user_id,
                exc,
                exc_info=True,
            )
            try:
                await session.rollback()
            except Exception:
                pass
            try:
                await session.refresh(user)
            except Exception:
                pass
