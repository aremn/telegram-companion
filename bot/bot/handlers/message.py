import logging
from datetime import UTC, datetime

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import BufferedInputFile, InputMediaPhoto, Message
from aiogram.utils.chat_action import ChatActionSender
from sqlalchemy import and_, delete, select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.ext.asyncio import AsyncSession

from bot.bot.core.messaging import save_message
from bot.bot.core.relationship import get_persona_state, unlock_quests
from bot.bot.core.reset import delete_unused_files, lock_history, wipe_user_conversation_state
from bot.bot.lexicon import Lexicon
from bot.llm.reference_photos import get_reference_photo_paths
from shared.models import Message as DbMessage
from shared.models import (
    Quest,
    QuestStatus,
    RelationshipStage,
    UserQuest,
)
from shared.models import User as DbUser
from shared.persona import PersonaProfile, load_persona_profile
from shared.storage import Storage
from shared.user_state import get_user_preferences

logger = logging.getLogger(__name__)
DELETE_LIMIT = 100  # of Telegram, per request
DOWNLOAD_LIMIT = 20 * 1024 * 1024  # of Telegram, for bots
router = Router()


async def send_profile_intro(message: Message, persona: PersonaProfile) -> None:
    bio = f"{persona.name}, {persona.age}. {persona.city}.\n{persona.intro}".strip()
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
            caption = bio if idx == 0 else None
            media.append(InputMediaPhoto(media=input_file, caption=caption))

        if media:
            await message.answer_media_group(media=media)
            return

    await message.answer(bio)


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


@router.message(CommandStart())
async def start_command(message: Message, session: AsyncSession, command: CommandObject):
    if not message.from_user:
        return

    user = await session.scalar(select(DbUser).where(DbUser.telegram_id == message.from_user.id))
    if not user:
        user = await create_user(message, session, metrika_id=command.args)

    preferences = await get_user_preferences(session, user.id)
    await send_profile_intro(message, load_persona_profile(preferences))


@router.message(Command("clear_memory"))
async def clear_memory_command(message: Message, session: AsyncSession, storage: Storage):
    if not message.from_user:
        return

    user = await session.scalar(select(DbUser).where(DbUser.telegram_id == message.from_user.id))
    if user:
        files = await session.scalars(
            select(DbMessage.media_file_key).where(DbMessage.user_id == user.id)
        )
        files = files.all()
        await wipe_user_conversation_state(session, user)
        await session.commit()
        await delete_unused_files(session, storage, files)
    await message.answer(Lexicon.MEMORY_CLEARED_MESSAGE)


STAGE_LABELS = {
    RelationshipStage.stranger: "незнакомка",
    RelationshipStage.acquaintance: "знакомая",
    RelationshipStage.friend: "подруга",
    RelationshipStage.close_friend: "близкая подруга",
    RelationshipStage.romantic: "романтика",
}
STATUS_LABELS = {
    QuestStatus.completed: "ГОТОВО",
    QuestStatus.in_progress: "В ПРОЦЕССЕ",
    QuestStatus.available: "ДОСТУПНО",
    QuestStatus.locked: "ЗАКРЫТО",
}


@router.message(Command("achievements"))
async def achievements_command(message: Message, session: AsyncSession):
    if not message.from_user:
        return

    user = await session.scalar(select(DbUser).where(DbUser.telegram_id == message.from_user.id))
    if not user:
        user = await create_user(message, session)

    state = await get_persona_state(session, user.id)
    await unlock_quests(session, user.id, state.relationship_stage)

    rows = await session.execute(
        select(Quest, UserQuest.status)
        .outerjoin(UserQuest, and_(UserQuest.quest_id == Quest.id, UserQuest.user_id == user.id))
        .order_by(Quest.priority.desc(), Quest.id)
    )
    quests = [(quest, status or QuestStatus.locked) for quest, status in rows]
    completed = sum(status == QuestStatus.completed for _, status in quests)
    lines = [
        "Отношения:",
        f"Близость: {state.closeness}",
        f"Доверие: {state.trust}",
        f"Симпатия: {state.affection}",
        f"Стадия: {STAGE_LABELS[state.relationship_stage]}",
        f"Ачивки: {completed}/{len(quests)}",
        "",
        *(
            f"{STATUS_LABELS[status]}: {quest.achievement_name} - {quest.title}"
            for quest, status in quests
        ),
    ]
    await message.answer("\n".join(lines))


def is_large_recording(message: Message) -> bool:
    recording = message.voice or message.audio
    return recording is not None and (recording.file_size or 0) > DOWNLOAD_LIMIT


@router.message(is_large_recording)
async def handle_large_recording(message: Message):
    await message.answer(Lexicon.FILE_TOO_LARGE_MESSAGE)


@router.message(F.text | F.voice | F.photo | F.audio)
async def handle_message(message: Message, session: AsyncSession, storage: Storage):
    assert message.from_user
    assert message.bot

    async with ChatActionSender.typing(bot=message.bot, chat_id=message.chat.id):
        user_telegram_id = message.from_user.id
        user = await session.scalar(select(DbUser).where(DbUser.telegram_id == user_telegram_id))

        if not user:
            user = await create_user(message, session)

        await save_message(user, message, session, storage, message.bot)


@router.edited_message(F.text | F.voice | F.photo | F.audio)
async def handle_edited_message(message: Message, session: AsyncSession, storage: Storage):
    """The conversation continues from the edited message, everything after it is removed."""
    assert message.from_user
    assert message.bot

    user = await session.scalar(select(DbUser).where(DbUser.telegram_id == message.from_user.id))
    if not user:
        return
    edited_id = await session.scalar(
        select(DbMessage.id).where(
            DbMessage.user_id == user.id,
            DbMessage.chat_id == message.chat.id,
            DbMessage.message_telegram_id == message.message_id,
        )
    )
    if edited_id is None:
        logger.warning("Edited message %s not found in DB", message.message_id)
        return

    await lock_history(session, user)
    result = await session.execute(
        delete(DbMessage)
        .where(DbMessage.user_id == user.id, DbMessage.id >= edited_id)
        .returning(DbMessage.chat_id, DbMessage.message_telegram_id, DbMessage.media_file_key)
    )
    removed = result.all()
    later = [
        message_id
        for chat_id, message_id, _ in removed
        if chat_id == message.chat.id and message_id != message.message_id
    ]
    for start in range(0, len(later), DELETE_LIMIT):
        try:
            await message.bot.delete_messages(message.chat.id, later[start : start + DELETE_LIMIT])
        except TelegramBadRequest:
            logger.warning("Telegram did not delete the later messages", exc_info=True)

    await save_message(user, message, session, storage, message.bot)
    await session.commit()
    await delete_unused_files(session, storage, [key for _, _, key in removed])
