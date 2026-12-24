import asyncio
import io
import logging
from datetime import UTC, datetime

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import BufferedInputFile, InputMediaPhoto, Message
from aiogram.utils.chat_action import ChatActionSender
from sqlalchemy import and_, delete, select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from telegramify_markdown import customize, markdownify

from bot.bot.core.messaging import save_message
from bot.bot.core.relationship import (
    _calculate_relationship_stage,
    unlock_available_quests,
)
from bot.bot.core.reset import wipe_user_conversation_state_scoped
from bot.bot.lexicon import Lexicon
from bot.llm.reference_photos import get_reference_photo_paths
from shared.config import config
from shared.db import async_engine_kwargs
from shared.instance_paths import instance_bot_id
from shared.models import Message as DbMessage
from shared.models import (
    Mood,
    PersonaState,
    Quest,
    QuestStatus,
    RelationshipStage,
    UserQuest,
)
from shared.models import User as DbUser
from shared.sqlite_pragmas import configure_sqlite_pragmas_for_engine
from shared.storage import Storage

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

    await unlock_available_quests(
        user_id=user.id, current_stage=persona_state.relationship_stage, session=session
    )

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
