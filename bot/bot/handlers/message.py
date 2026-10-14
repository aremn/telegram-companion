import asyncio
import io
import logging
from datetime import UTC, datetime

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import BufferedInputFile, InputMediaPhoto, Message, ReactionTypeEmoji
from aiogram.utils.chat_action import ChatActionSender
from sqlalchemy import and_, delete, select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from telegramify_markdown import customize, markdownify

from bot.bot.core.actions import normalize_actions
from bot.bot.core.messaging import _is_forwarded, get_last_assistant_message, get_last_user_message
from bot.bot.core.relationship import (
    _quest_reward_multiplier,
    _scale_quest_reward,
    _tune_relationship_deltas,
)
from bot.bot.core.reply import generate_assistant_reply_content
from bot.bot.core.reset import wipe_user_conversation_state_scoped
from bot.bot.lexicon import Lexicon
from bot.llm import (
    ContentFilterError,
    analyze_quest_completion,
    analyze_relationship_change,
    generate_photo,
    generate_picture,
    generate_video_note,
    generate_voice,
)
from bot.llm.reference_photos import get_reference_photo_paths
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
from shared.config import config
from shared.db import async_engine_kwargs
from shared.instance_paths import instance_bot_id
from shared.models import (
    MediaType,
    MessageRole,
    Mood,
    PersonaState,
    Quest,
    QuestStatus,
    RelationshipStage,
    UserQuest,
)
from shared.models import Message as DbMessage
from shared.models import User as DbUser
from shared.sqlite_pragmas import configure_sqlite_pragmas_for_engine
from shared.storage import Storage
from shared.user_state import is_user_muted, set_user_mute, set_user_preference

logger = logging.getLogger(__name__)
router = Router()

customize.get_runtime_config().cite_expandable = False


async def reply_to_message(message: Message, text: str):
    if len(text) <= 4096:
        return await message.reply(markdownify(text))

    with io.BytesIO(text.encode("utf-8")) as f:
        now = datetime.now(UTC).strftime("%Y-%m-%d_%H-%M-%S")
        file_name = f"transcription_{now}.txt"
        file = BufferedInputFile(f.read(), filename=file_name)
        return await message.reply_document(
            file, caption=markdownify(Lexicon.LONG_TRANSCRIPTION_MESSAGE)
        )


async def _send_photo_with_caption(
    bot: Bot,
    *,
    chat_id: int,
    photo_bytes: bytes,
    filename: str,
    caption: str | None,
    reply_to_message_id: int | None,
):
    if not caption:
        photo = BufferedInputFile(photo_bytes, filename=filename)
        return await bot.send_photo(
            chat_id=chat_id,
            photo=photo,
            reply_to_message_id=reply_to_message_id,
        )

    formatted_caption = markdownify(caption)

    async def _send(caption_text: str | None):
        photo = BufferedInputFile(photo_bytes, filename=filename)
        return await bot.send_photo(
            chat_id=chat_id,
            photo=photo,
            caption=caption_text,
            reply_to_message_id=reply_to_message_id,
        )

    try:
        return await _send(formatted_caption)
    except TelegramBadRequest as exc:
        message = str(exc)
        if "can't parse entities" in message.lower():
            logger.warning(
                "Falling back to plain caption due to Telegram parsing error: %s",
                message,
            )
            return await _send(caption)
        raise


async def _send_bot_text(
    bot: Bot,
    *,
    user: DbUser,
    session: AsyncSession,
    storage: Storage,
    text: str,
    reply_to_message_id: int | None = None,
):
    sent = await bot.send_message(
        chat_id=user.telegram_id,
        text=markdownify(text),
        reply_to_message_id=reply_to_message_id,
    )
    await save_message(
        user,
        sent,
        session,
        storage,
        role=MessageRole.assistant,
    )
    return sent


async def send_profile_intro(message: Message) -> None:
    reference_paths = get_reference_photo_paths()
    if reference_paths:
        media: list[InputMediaPhoto] = []
        for idx, path in enumerate(reference_paths[:2]):
            try:
                photo_bytes = path.read_bytes()
            except OSError as exc:
                logger.warning("Failed to read profile photo %s: %s", path, exc)
                continue
            input_file = BufferedInputFile(photo_bytes, filename=path.name)
            caption = markdownify(Lexicon.PROFILE_BIO) if idx == 0 else None
            media.append(InputMediaPhoto(media=input_file, caption=caption))

        if media:
            await message.answer_media_group(media=media)
            return

    await message.answer(markdownify(Lexicon.PROFILE_BIO))


async def create_user(message: Message, session: AsyncSession, metrika_id: str | None = None):
    if not message.from_user:
        raise ValueError("Cannot create user from a message with no sender")

    user_data = {
        "telegram_id": message.from_user.id,
        "telegram_username": message.from_user.username,
        "first_name": message.from_user.first_name or "",
        "last_name": message.from_user.last_name,
        "metrika_id": metrika_id,
        "created_at_ts": int(datetime.now(UTC).timestamp()),
    }

    insert_stmt = (
        postgres_insert(DbUser)
        .values(**user_data)
        .on_conflict_do_nothing(index_elements=["telegram_id"])
    )
    await session.execute(insert_stmt)
    user = await session.scalar(select(DbUser).where(DbUser.telegram_id == message.from_user.id))
    assert user

    if metrika_id and not user.metrika_id:
        user.metrika_id = metrika_id

    return user


async def save_message(
    user: DbUser,
    message: Message,
    session: AsyncSession,
    storage: Storage,
    *,
    role: MessageRole = MessageRole.user,
):
    media_file_key = None
    media_sha256 = None
    media_size = None
    mime_type = None

    if message.voice or message.audio or message.photo or message.video or message.video_note:
        downloaded = await download_file(message)
        if not downloaded:
            raise ValueError("Failed to download file")
        file_bytes, remote_path = downloaded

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
        user.last_updated_at_ts = int(datetime.now(UTC).timestamp())


@router.message(CommandStart(deep_link=True))
async def start_command_deep_link(message: Message, session: AsyncSession, command: CommandObject):
    if not message.from_user:
        return

    user = await session.scalar(select(DbUser).where(DbUser.telegram_id == message.from_user.id))
    if not user:
        if command.args is None:
            raise ValueError("Deeplink payload cannot be None")
        metrika_id = command.args
        user = await create_user(message, session, metrika_id=metrika_id)

    await send_profile_intro(message)
    if Lexicon.START_MESSAGE.strip():
        await message.answer(markdownify(Lexicon.START_MESSAGE))


@router.message(Command("start"))
async def start_command(message: Message, session: AsyncSession):
    if not message.from_user:
        return

    user = await session.scalar(select(DbUser).where(DbUser.telegram_id == message.from_user.id))
    if not user:
        user = await create_user(message, session)

    await send_profile_intro(message)
    if Lexicon.START_MESSAGE.strip():
        await message.answer(markdownify(Lexicon.START_MESSAGE))


@router.message(Command("clear_memory"))
async def clear_memory_command(message: Message, session: AsyncSession):
    if not message.from_user:
        return

    telegram_id = int(message.from_user.id)
    partner_bot_id = (
        int(config.self_chat_partner_bot_id) if config.self_chat_partner_bot_id else None
    )
    self_bot_id = instance_bot_id()

    telegram_ids_to_wipe = {telegram_id}
    if partner_bot_id:
        telegram_ids_to_wipe.add(partner_bot_id)
    if self_bot_id:
        telegram_ids_to_wipe.add(int(self_bot_id))

    for tid in sorted(telegram_ids_to_wipe):
        user = await session.scalar(select(DbUser).where(DbUser.telegram_id == tid))
        if user:
            await wipe_user_conversation_state_scoped(session, user)

    try:
        await session.commit()
    except Exception as exc:
        logger.warning(
            "Failed to commit clear_memory for telegram_id=%s: %s", telegram_id, exc, exc_info=True
        )
        try:
            await session.rollback()
        except Exception:
            pass
        await message.answer(
            markdownify(
                "не смогла очистить память (база занята). попробуй еще раз через пару секунд"
            )
        )
        return

    other_db_url = (config.other_bot_db_url or "").strip()
    if other_db_url and other_db_url != config.database_url:
        try:
            other_engine = create_async_engine(
                other_db_url,
                **async_engine_kwargs(other_db_url),
            )
            configure_sqlite_pragmas_for_engine(other_engine.sync_engine)
            other_session_pool = async_sessionmaker(other_engine, expire_on_commit=False)

            other_bot_id = partner_bot_id
            other_telegram_ids_to_wipe = {telegram_id}
            if partner_bot_id:
                other_telegram_ids_to_wipe.add(partner_bot_id)
            if self_bot_id:
                other_telegram_ids_to_wipe.add(int(self_bot_id))

            async with other_session_pool() as other_session:
                for tid in sorted(other_telegram_ids_to_wipe):
                    other_user = await other_session.scalar(
                        select(DbUser).where(DbUser.telegram_id == tid)
                    )
                    if not other_user:
                        continue
                    await wipe_user_conversation_state_scoped(
                        other_session,
                        other_user,
                        wipe_files=bool(other_bot_id),
                        bot_id=other_bot_id,
                    )
                await other_session.commit()
        except Exception as exc:
            logger.warning("Failed to clear other bot DB for telegram_id=%s: %s", telegram_id, exc)
        finally:
            try:
                await other_engine.dispose()
            except Exception:
                pass

    await message.answer(markdownify(Lexicon.MEMORY_CLEARED_MESSAGE))


def _format_achievements_header(
    persona_state: PersonaState,
    completed: int,
    in_progress: int,
    available: int,
    locked: int,
    total: int,
) -> str:
    stage_labels = {
        RelationshipStage.stranger: "незнакомка",
        RelationshipStage.acquaintance: "знакомая",
        RelationshipStage.friend: "подруга",
        RelationshipStage.close_friend: "близкая подруга",
        RelationshipStage.romantic: "романтика",
    }
    stage = persona_state.relationship_stage
    stage_label = stage_labels.get(stage, stage.value if stage else "неизвестно")

    lines = [
        "Отношения:",
        f"Близость: {persona_state.closeness}",
        f"Доверие: {persona_state.trust}",
        f"Симпатия: {persona_state.affection}",
        f"Стадия: {stage_label}",
    ]

    if total:
        lines.append(
            "Ачивки: "
            f"{completed}/{total} (готово {completed}, "
            f"в процессе {in_progress}, доступно {available}, закрыто {locked})"
        )
    else:
        lines.append("Ачивки: 0/0")

    return "\n".join(lines)


@router.message(Command("achievements"))
async def achievements_command(message: Message, session: AsyncSession):
    if not message.from_user:
        return

    user = await session.scalar(select(DbUser).where(DbUser.telegram_id == message.from_user.id))
    if not user:
        user = await create_user(message, session)

    persona_state = await session.scalar(
        select(PersonaState).where(PersonaState.user_id == user.id)
    )
    if not persona_state:
        persona_state = PersonaState(
            user_id=user.id,
            current_mood=Mood.neutral,
            energy_level=5,
            closeness=5,
            trust=5,
            affection=5,
            relationship_stage=RelationshipStage.stranger,
        )
        session.add(persona_state)
        await session.flush()

    if not persona_state.relationship_stage:
        persona_state.relationship_stage = _calculate_relationship_stage(
            persona_state.closeness, persona_state.trust, persona_state.affection
        )
        await session.flush()

    await unlock_available_quests(user.id, persona_state.relationship_stage, session)

    rows = await session.execute(
        select(Quest, UserQuest)
        .outerjoin(
            UserQuest,
            and_(UserQuest.quest_id == Quest.id, UserQuest.user_id == user.id),
        )
        .order_by(Quest.priority.desc(), Quest.id)
    )
    results = rows.all()
    if not results:
        try:
            from seed_quests import INITIAL_QUESTS
        except Exception:
            INITIAL_QUESTS = []

        if not INITIAL_QUESTS:
            header = _format_achievements_header(persona_state, 0, 0, 0, 0, 0)
            text = f"{header}\n\nКвесты еще не загружены."
            await message.answer(markdownify(text))
            return

        results = [
            (
                quest_data,
                None,
            )
            for quest_data in INITIAL_QUESTS
        ]

    stage_order = [
        RelationshipStage.stranger,
        RelationshipStage.acquaintance,
        RelationshipStage.friend,
        RelationshipStage.close_friend,
        RelationshipStage.romantic,
    ]
    current_stage_index = stage_order.index(persona_state.relationship_stage)

    status_labels = {
        QuestStatus.completed: "ГОТОВО",
        QuestStatus.in_progress: "В ПРОЦЕССЕ",
        QuestStatus.available: "ДОСТУПНО",
        QuestStatus.locked: "ЗАКРЫТО",
    }

    completed_count = 0
    in_progress_count = 0
    available_count = 0
    locked_count = 0
    lines: list[str] = []

    for quest, user_quest in results:
        if isinstance(quest, dict):
            quest_name = quest.get("achievement_name", "Без названия")
            quest_title = quest.get("title", "")
            required_stage = quest.get("required_stage", RelationshipStage.stranger)
        else:
            quest_name = quest.achievement_name
            quest_title = quest.title
            required_stage = quest.required_stage

        if user_quest:
            status = user_quest.status
        else:
            required_index = stage_order.index(required_stage)
            status = (
                QuestStatus.available
                if required_index <= current_stage_index
                else QuestStatus.locked
            )

        if status == QuestStatus.completed:
            completed_count += 1
        elif status == QuestStatus.in_progress:
            in_progress_count += 1
        elif status == QuestStatus.available:
            available_count += 1
        else:
            locked_count += 1

        status_label = status_labels.get(status, status.value)
        if quest_title:
            lines.append(f"{status_label}: {quest_name} - {quest_title}")
        else:
            lines.append(f"{status_label}: {quest_name}")

    header = _format_achievements_header(
        persona_state,
        completed_count,
        in_progress_count,
        available_count,
        locked_count,
        len(lines),
    )
    text = f"{header}\n\n" + "\n".join(lines)
    await message.answer(markdownify(text))


async def download_file(message: Message):
    assert message.bot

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
    file = await message.bot.get_file(file_id)
    if not file or not file.file_size or file.file_size > 100 * 1024 * 1024:
        return None

    file_path = file.file_path
    if not file_path:
        return None

    bytes_io_file = await message.bot.download_file(file_path)
    if not bytes_io_file:
        return None
    return bytes_io_file.read(), file_path


async def delete_last_message(bot: Bot, session: AsyncSession, user: DbUser):
    last_message = await get_last_assistant_message(user.id, session)
    if not last_message:
        return
    assert last_message.message_telegram_id is not None
    await bot.delete_message(user.telegram_id, last_message.message_telegram_id)
    await session.delete(last_message)


async def edit_last_message(bot: Bot, session: AsyncSession, user: DbUser, text: str):
    last_message = await get_last_assistant_message(user.id, session)
    if not last_message:
        return

    if last_message.message_telegram_id is None:
        logger.warning("Cannot edit message without telegram ID (might be tool call result)")
        return

    await bot.edit_message_text(
        markdownify(text),
        chat_id=user.telegram_id,
        message_id=last_message.message_telegram_id,
    )
    last_message.text = text


async def process_action(
    action: Action, bot: Bot, session: AsyncSession, user: DbUser, storage: Storage
):
    if isinstance(action, ActionAnswerText):
        logger.info(f"Sending text to {user.telegram_id}: {action.text[:50]}...")
        sent = await bot.send_message(
            chat_id=user.telegram_id,
            text=markdownify(action.text),
            reply_to_message_id=action.reply_to_message_id,
        )
        logger.info(f"Text sent, message_id={sent.message_id}")
        await save_message(
            user,
            sent,
            session,
            storage,
            role=MessageRole.assistant,
        )
    elif isinstance(action, ActionReaction):
        await bot.set_message_reaction(
            chat_id=user.telegram_id,
            message_id=action.message_id,
            reaction=[ReactionTypeEmoji(emoji=action.reaction)],
        )
    elif isinstance(action, ActionWait):
        await asyncio.sleep(float(action.wait_time) / 1000)
    elif isinstance(action, ActionDeleteLastMessage):
        await delete_last_message(bot, session, user)
    elif isinstance(action, ActionEditLastMessage):
        await edit_last_message(bot, session, user, action.text)
    elif isinstance(action, ActionAnswerVoice):
        voice = await generate_voice(action.text, action.style_prompt)

        filename = f"voice_{user.telegram_id}_{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}.ogg"
        voice_input = BufferedInputFile(voice.audio_bytes, filename=filename)
        sent = await bot.send_voice(
            chat_id=user.telegram_id,
            voice=voice_input,
            reply_to_message_id=action.reply_to_message_id,
        )
        file_id = getattr(getattr(sent, "voice", None), "file_id", None)
        logger.info(f"Generated voice message bytes={len(voice.audio_bytes)} file_id={file_id}")
        await save_message(
            user,
            sent,
            session,
            storage,
            role=MessageRole.assistant,
        )

    elif isinstance(action, ActionSendMyPhoto):
        relevant_messages = (
            await session.scalars(
                select(DbMessage)
                .where(DbMessage.user_id == user.id)
                .where(DbMessage.message_telegram_id.in_(action.relevant_photos_message_ids))
                .order_by(DbMessage.created_at_ts.asc())
            )
        ).all()

        logger.info(f"Messages for photo generation: len={len(relevant_messages)}")

        reference_paths = get_reference_photo_paths()
        if not reference_paths:
            logger.error("No reference photos found for photo generation")
            await _send_bot_text(
                bot,
                user=user,
                session=session,
                storage=storage,
                text=Lexicon.PHOTO_REFERENCE_MISSING_MESSAGE,
                reply_to_message_id=action.reply_to_message_id,
            )
            return

        photo_bytes = await generate_photo(action.prompt, reference_paths)
        if not photo_bytes:
            logger.error("Failed to generate photo")
            await _send_bot_text(
                bot,
                user=user,
                session=session,
                storage=storage,
                text=Lexicon.PHOTO_GENERATION_FAILED_MESSAGE,
                reply_to_message_id=action.reply_to_message_id,
            )
            return

        filename = f"photo_{user.telegram_id}_{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}.png"
        sent = await _send_photo_with_caption(
            bot,
            chat_id=user.telegram_id,
            photo_bytes=photo_bytes,
            filename=filename,
            caption=action.caption,
            reply_to_message_id=action.reply_to_message_id,
        )
        assert sent.photo
        logger.info(f"Generated photo {sent.photo[-1].file_id}")

        await save_message(
            user,
            sent,
            session,
            storage,
            role=MessageRole.assistant,
        )
    elif isinstance(action, ActionSendPicture):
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
            )
            return

        filename = f"picture_{user.telegram_id}_{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}.png"
        sent = await _send_photo_with_caption(
            bot,
            chat_id=user.telegram_id,
            photo_bytes=photo_bytes,
            filename=filename,
            caption=action.caption,
            reply_to_message_id=action.reply_to_message_id,
        )
        assert sent.photo
        logger.info(f"Generated picture {sent.photo[-1].file_id}")

        await save_message(
            user,
            sent,
            session,
            storage,
            role=MessageRole.assistant,
        )
    elif isinstance(action, ActionSendMyVideoNote):
        try:
            video_bytes = await generate_video_note(action.prompt, speech=action.speech)
        except Exception as exc:
            logger.error("Failed to generate video note: %s", exc)
            fallback = await bot.send_message(
                chat_id=user.telegram_id,
                text=markdownify("не смогла собрать кружок, сорян. давай пока текстом."),
                reply_to_message_id=action.reply_to_message_id,
            )
            await save_message(user, fallback, session, storage, role=MessageRole.assistant)
            return
        filename = (
            f"video_note_{user.telegram_id}_{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}.mp4"
        )
        video_input = BufferedInputFile(video_bytes, filename=filename)
        sent = await bot.send_video_note(
            chat_id=user.telegram_id,
            video_note=video_input,
            reply_to_message_id=action.reply_to_message_id,
        )
        assert sent.video_note
        logger.info(
            "Generated video note bytes=%d file_id=%s",
            len(video_bytes),
            sent.video_note.file_id,
        )
        await save_message(
            user,
            sent,
            session,
            storage,
            role=MessageRole.assistant,
        )
    elif isinstance(action, ActionScheduleTask):
        from shared.models import Task, TaskStatus

        scheduled_at = action.scheduled_at
        if scheduled_at.tzinfo is None:
            logger.warning(
                f"schedule_task received naive datetime; assuming UTC. iso={scheduled_at.isoformat()}",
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
            f"Scheduled task {task.id} for user {user.telegram_id} at {scheduled_at_utc.isoformat()} (ts={scheduled_at_ts})"
        )

    elif isinstance(action, ActionUpdateLocation):
        from shared.models import Mood, PersonaState

        user.location = action.location
        user.timezone = action.timezone

        result = await session.execute(select(PersonaState).where(PersonaState.user_id == user.id))
        persona_state = result.scalar_one_or_none()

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
            f"Updated location for user {user.telegram_id}: {action.location}, timezone: {action.timezone}"
        )

    elif isinstance(action, ActionTypoCorrection):
        sent = await bot.send_message(
            chat_id=user.telegram_id,
            text=action.correction,
        )
        await save_message(user, sent, session, storage, role=MessageRole.assistant)
        logger.info(f"Sent typo correction to {user.telegram_id}: {action.correction}")

    elif isinstance(action, ActionReadWithoutReply):
        logger.info(
            f"Read without reply for user {user.telegram_id}: {action.reason}, "
            f"follow_up in {action.follow_up_minutes} min"
        )
        if action.follow_up_minutes > 0:
            from datetime import timedelta

            from shared.models import Task, TaskStatus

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
            logger.info(f"Scheduled follow-up task for {follow_up_at.isoformat()}")

    elif isinstance(action, ActionCooldown):
        duration = max(int(action.duration_minutes), 0)
        until_ts = int(datetime.now(UTC).timestamp()) + duration * 60
        await set_user_mute(session, user.id, until_ts, action.reason)
        logger.info(
            "Muted user %s for %s minutes (until %s). Reason=%s",
            user.telegram_id,
            duration,
            datetime.fromtimestamp(until_ts, tz=UTC).isoformat(),
            action.reason,
        )

    elif isinstance(action, ActionSetPreference):
        await set_user_preference(session, user.id, action.key, action.value)
        logger.info(
            "Stored preference for user %s: %s=%s",
            user.telegram_id,
            action.key,
            action.value,
        )

    elif isinstance(action, ActionForwardOldMessage):
        sent = await bot.send_message(
            chat_id=user.telegram_id,
            text=markdownify(action.context),
        )
        await save_message(user, sent, session, storage, role=MessageRole.assistant)
        logger.info(f"Forwarded old topic to {user.telegram_id}: {action.reference_topic}")

    else:
        raise ValueError(f"Unknown action: {action}")


async def process_response(
    response: Response, bot: Bot, session: AsyncSession, user: DbUser, storage: Storage
):
    logger.info(f"Processing {len(response.actions)} actions")
    for i, action in enumerate(normalize_actions(response.actions)):
        try:
            logger.info(f"Processing action {i + 1}: {action.type}")
            await process_action(action, bot, session, user, storage)
            try:
                await session.commit()
            except Exception:
                logger.exception(
                    "Failed to commit after action %s for user %s", action.type, user.telegram_id
                )
                try:
                    await session.rollback()
                except Exception:
                    pass
            logger.info(f"Action {i + 1} completed")
        except Exception as e:
            logger.error(f"Error processing action {action.type}: {e}", exc_info=True)
            try:
                await session.rollback()
            except Exception:
                pass


async def reply(
    bot: Bot,
    session_pool: async_sessionmaker[AsyncSession],
    storage: Storage,
    user_id: int,
):
    async with session_pool() as session:
        user = await session.get(DbUser, user_id)
        if not user:
            logger.error(f"User with id {user_id} not found.")
            return
        if await is_user_muted(session, user.id):
            logger.info("User %s is muted; skipping reply.", user.telegram_id)
            return
        last_user_message = await get_last_user_message(user.id, session)
        last_assistant_message = await get_last_assistant_message(user.id, session)
        if last_user_message and last_assistant_message:
            if last_assistant_message.created_at_ts >= last_user_message.created_at_ts:
                logger.info(
                    "Skipping reply for user %s: already responded after last user message.",
                    user.telegram_id,
                )
                return

        async with ChatActionSender.typing(bot=bot, chat_id=user.telegram_id):
            await session.refresh(user, attribute_names=["messages"])
            content = await generate_assistant_reply_content(user, storage, session)

            last_message = await get_last_user_message(user.id, session)
            assert last_message
            if last_message.created_at_ts > user.messages[-1].created_at_ts:
                logger.info("New message has come, skipping current response.")
                logger.info(f"Last user message timestamp: {last_message.created_at_ts}")
                return

            await process_response(content, bot, session, user, storage)

            try:
                completed_quests = await update_relationship_after_response(
                    user, last_message, content, session
                )
            except Exception as exc:
                logger.error(
                    "Relationship update failed for user %s: %s",
                    user.telegram_id,
                    exc,
                    exc_info=True,
                )
                try:
                    await session.rollback()
                except Exception:
                    pass
                completed_quests = []

            if completed_quests:
                await send_achievement_notifications(
                    bot, user.telegram_id, completed_quests, session
                )


async def send_achievement_notifications(
    bot: Bot,
    chat_id: int,
    completed_quests: list,
    session: AsyncSession,
):
    for quest in completed_quests:
        achievement_text = (
            f"🏆 *Достижение разблокировано!*\n\n{quest.achievement_name}\n_{quest.title}_"
        )

        try:
            await bot.send_message(
                chat_id=chat_id,
                text=achievement_text,
                parse_mode="Markdown",
            )
            await asyncio.sleep(0.5)
        except Exception as e:
            logger.error(f"Failed to send achievement notification: {e}")


async def update_relationship_after_response(
    user: DbUser,
    last_user_message: DbMessage,
    response: Response,
    session: AsyncSession,
) -> list:
    user_text = last_user_message.text or "[медиа]"

    assistant_texts = []
    for action in response.actions:
        if isinstance(action, ActionAnswerText):
            assistant_texts.append(action.text)
        elif isinstance(action, ActionAnswerVoice):
            assistant_texts.append(action.text)

    if not assistant_texts:
        return []

    assistant_text = " ".join(assistant_texts)

    persona_state = await session.scalar(
        select(PersonaState).where(PersonaState.user_id == user.id)
    )
    if not persona_state:
        persona_state = PersonaState(
            user_id=user.id,
            current_mood=Mood.neutral,
            energy_level=5,
            closeness=5,
            trust=5,
            affection=5,
            relationship_stage=RelationshipStage.stranger,
        )
        session.add(persona_state)
        try:
            await session.commit()
        except Exception:
            logger.exception("Failed to initialize PersonaState for user %s", user.telegram_id)
            await session.rollback()

            return []

    delta = await analyze_relationship_change(
        last_user_message=user_text,
        assistant_response=assistant_text,
        current_closeness=persona_state.closeness,
        current_trust=persona_state.trust,
        current_affection=persona_state.affection,
    )

    original_deltas = (
        delta.closeness_delta,
        delta.trust_delta,
        delta.affection_delta,
    )
    closeness_delta, trust_delta, affection_delta = _tune_relationship_deltas(
        delta,
        persona_state.closeness,
        persona_state.trust,
        persona_state.affection,
    )
    if (closeness_delta, trust_delta, affection_delta) != original_deltas:
        logger.info(
            "Adjusted relationship deltas for user %s: %s -> %s",
            user.telegram_id,
            original_deltas,
            (closeness_delta, trust_delta, affection_delta),
        )

    old_closeness = persona_state.closeness
    old_trust = persona_state.trust
    old_affection = persona_state.affection

    persona_state.closeness = max(0, min(100, persona_state.closeness + closeness_delta))
    persona_state.trust = max(0, min(100, persona_state.trust + trust_delta))
    persona_state.affection = max(0, min(100, persona_state.affection + affection_delta))

    old_stage = persona_state.relationship_stage
    new_stage = _calculate_relationship_stage(
        persona_state.closeness, persona_state.trust, persona_state.affection
    )
    if new_stage != old_stage:
        persona_state.relationship_stage = new_stage
        logger.info(
            f"Relationship stage changed for user {user.telegram_id}: "
            f"{old_stage.value} → {new_stage.value}"
        )
    try:
        await session.commit()
    except Exception:
        logger.exception("Failed to persist relationship metrics for user %s", user.telegram_id)
        await session.rollback()
        return []

    logger.info(
        f"Relationship updated for user {user.telegram_id}: "
        f"closeness {old_closeness}→{persona_state.closeness} ({closeness_delta:+d}), "
        f"trust {old_trust}→{persona_state.trust} ({trust_delta:+d}), "
        f"affection {old_affection}→{persona_state.affection} ({affection_delta:+d}). "
        f"Reason: {delta.reasoning}"
    )

    try:
        completed_quests = await check_and_complete_quests(user, session, user_text, assistant_text)
        await session.commit()
    except Exception:
        logger.exception("Quest completion update failed for user %s", user.telegram_id)
        await session.rollback()
        return []
    return completed_quests


def _calculate_relationship_stage(closeness: int, trust: int, affection: int) -> RelationshipStage:
    avg = (closeness + trust + affection) / 3

    if avg >= 85:
        return RelationshipStage.romantic
    elif avg >= 65:
        return RelationshipStage.close_friend
    elif avg >= 45:
        return RelationshipStage.friend
    elif avg >= 25:
        return RelationshipStage.acquaintance
    else:
        return RelationshipStage.stranger


async def check_and_complete_quests(
    user: DbUser,
    session: AsyncSession,
    user_message: str,
    assistant_response: str,
) -> list[Quest]:
    from datetime import UTC, datetime

    persona_state = await session.scalar(
        select(PersonaState).where(PersonaState.user_id == user.id)
    )
    if not persona_state:
        return []

    current_stage = persona_state.relationship_stage

    available_user_quests = await session.scalars(
        select(UserQuest)
        .join(Quest)
        .where(UserQuest.user_id == user.id)
        .where(UserQuest.status.in_([QuestStatus.available, QuestStatus.in_progress]))
    )
    available_user_quests = list(available_user_quests)

    if not available_user_quests:
        await unlock_available_quests(user.id, current_stage, session)
        return []

    quest_ids = [uq.quest_id for uq in available_user_quests]
    quests = await session.scalars(select(Quest).where(Quest.id.in_(quest_ids)))
    quests_map = {q.id: q for q in quests}

    quests_for_analysis = [
        {
            "quest_key": quests_map[uq.quest_id].quest_key,
            "title": quests_map[uq.quest_id].title,
            "trigger_hints": quests_map[uq.quest_id].trigger_hints,
        }
        for uq in available_user_quests
        if uq.quest_id in quests_map
    ]

    if not quests_for_analysis:
        return []

    conversation_context = f"""Пользователь: {user_message}

Аня: {assistant_response}"""

    analysis_result = await analyze_quest_completion(
        conversation_context=conversation_context,
        available_quests=quests_for_analysis,
    )

    completed_quests = []
    current_ts = int(datetime.now(UTC).timestamp())

    for completion in analysis_result.completed_quests:
        quest = await session.scalar(select(Quest).where(Quest.quest_key == completion.quest_key))
        if not quest:
            continue

        user_quest = await session.scalar(
            select(UserQuest)
            .where(UserQuest.user_id == user.id)
            .where(UserQuest.quest_id == quest.id)
        )
        if not user_quest or user_quest.status == QuestStatus.completed:
            continue

        user_quest.status = QuestStatus.completed
        user_quest.completed_at_ts = current_ts
        user_quest.progress_notes = completion.evidence

        reward_multiplier = _quest_reward_multiplier(persona_state.relationship_stage)
        closeness_reward = _scale_quest_reward(quest.closeness_reward, reward_multiplier)
        trust_reward = _scale_quest_reward(quest.trust_reward, reward_multiplier)
        affection_reward = _scale_quest_reward(quest.affection_reward, reward_multiplier)

        persona_state.closeness = min(100, persona_state.closeness + closeness_reward)
        persona_state.trust = min(100, persona_state.trust + trust_reward)
        persona_state.affection = min(100, persona_state.affection + affection_reward)

        completed_quests.append(quest)

        logger.info(
            f"Quest completed for user {user.telegram_id}: {quest.quest_key} "
            f"({quest.achievement_name}). Evidence: {completion.evidence}"
        )

    if completed_quests:
        new_stage = _calculate_relationship_stage(
            persona_state.closeness, persona_state.trust, persona_state.affection
        )
        if new_stage != persona_state.relationship_stage:
            old_stage = persona_state.relationship_stage
            persona_state.relationship_stage = new_stage
            logger.info(
                f"Stage upgraded after quest completion: {old_stage.value} → {new_stage.value}"
            )

        await session.flush()

        await unlock_available_quests(user.id, persona_state.relationship_stage, session)

    return completed_quests


async def unlock_available_quests(
    user_id: int,
    current_stage: RelationshipStage,
    session: AsyncSession,
):
    from datetime import UTC, datetime

    stage_order = [
        RelationshipStage.stranger,
        RelationshipStage.acquaintance,
        RelationshipStage.friend,
        RelationshipStage.close_friend,
        RelationshipStage.romantic,
    ]
    current_index = stage_order.index(current_stage)
    available_stages = stage_order[: current_index + 1]

    available_quests = await session.scalars(
        select(Quest).where(Quest.required_stage.in_(available_stages))
    )

    current_ts = int(datetime.now(UTC).timestamp())

    for quest in available_quests:
        existing = await session.scalar(
            select(UserQuest)
            .where(UserQuest.user_id == user_id)
            .where(UserQuest.quest_id == quest.id)
        )

        if not existing:
            new_user_quest = UserQuest(
                user_id=user_id,
                quest_id=quest.id,
                status=QuestStatus.available,
            )

            new_user_quest.created_at_ts = current_ts
            session.add(new_user_quest)
            logger.info(f"Unlocked quest {quest.quest_key} for user {user_id}")

    await session.flush()


@router.message(F.text | F.voice | F.photo | F.audio)
async def handle_message(message: Message, session: AsyncSession, storage: Storage):
    assert message.from_user
    assert message.bot

    async with ChatActionSender.typing(bot=message.bot, chat_id=message.chat.id):
        user_telegram_id = message.from_user.id
        user = await session.scalar(select(DbUser).where(DbUser.telegram_id == user_telegram_id))

        if not user:
            user = await create_user(message, session)

        await save_message(user, message, session, storage)


@router.edited_message(F.text | F.voice | F.photo | F.audio)
async def handle_edited_message(message: Message, session: AsyncSession, storage: Storage):
    assert message.from_user
    assert message.bot

    user_telegram_id = message.from_user.id
    user = await session.scalar(select(DbUser).where(DbUser.telegram_id == user_telegram_id))
    if not user:
        return

    edited_msg = await session.scalar(
        select(DbMessage)
        .where(DbMessage.user_id == user.id)
        .where(DbMessage.message_telegram_id == message.message_id)
    )

    if not edited_msg:
        logger.warning(f"Edited message {message.message_id} not found in DB")
        return

    messages_to_delete = await session.scalars(
        select(DbMessage)
        .where(DbMessage.user_id == user.id)
        .where(DbMessage.created_at_ts > edited_msg.created_at_ts)
    )

    message_ids_to_delete = [
        msg.message_telegram_id for msg in messages_to_delete if msg.message_telegram_id is not None
    ]

    await session.execute(
        delete(DbMessage)
        .where(DbMessage.user_id == user.id)
        .where(DbMessage.created_at_ts > edited_msg.created_at_ts)
    )

    bot = message.bot
    assert bot

    async def delete_message_safe(msg_id: int):
        try:
            await bot.delete_message(user.telegram_id, msg_id)
        except Exception as e:
            logger.warning(f"Could not delete message {msg_id} from chat {user.telegram_id}: {e}")

    await asyncio.gather(*(delete_message_safe(msg_id) for msg_id in message_ids_to_delete))

    if edited_msg:
        await session.delete(edited_msg)

    await save_message(user, message, session, storage)
