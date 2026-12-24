"""Carries out the actions the model chose."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from aiogram import Bot
from aiogram.types import ReactionTypeEmoji
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.bot.core.media_actions import send_picture, send_selfie, send_video_note, send_voice
from bot.bot.core.messaging import get_chat_id
from bot.bot.core.turn import ConversationGone, Turn
from bot.llm.memory import add_memory, update_user_profile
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
    ActionRememberEvent,
    ActionRememberFact,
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
from shared.models import Mood, PersonaState, Task, TaskStatus, User
from shared.storage import Storage
from shared.user_state import is_internal_preference, set_user_mute, set_user_preference

logger = logging.getLogger(__name__)
LONGEST_COOLDOWN = timedelta(days=3650)  # a block, as a number that fits into the database


async def answer_text(turn: Turn, action: ActionAnswerText) -> None:
    if text := action.text.strip():
        await turn.say(text, action.reply_to_message_id)


async def react(turn: Turn, action: ActionReaction) -> None:
    await turn.bot.set_message_reaction(
        chat_id=turn.chat_id,
        message_id=action.message_id,
        reaction=[ReactionTypeEmoji(emoji=action.reaction)],
    )


async def wait(turn: Turn, action: ActionWait) -> None:
    await asyncio.sleep(action.wait_time / 1000)


async def delete_last(turn: Turn, action: ActionDeleteLastMessage) -> None:
    await turn.delete_last()


async def edit_last(turn: Turn, action: ActionEditLastMessage) -> None:
    await turn.edit_last(action.text)


async def correct_typo(turn: Turn, action: ActionTypoCorrection) -> None:
    await turn.send(turn.bot.send_message, text=action.correction)


async def return_to_old_topic(turn: Turn, action: ActionForwardOldMessage) -> None:
    await turn.say(action.context)


async def schedule_task(turn: Turn, action: ActionScheduleTask) -> None:
    at = action.scheduled_at
    if at.tzinfo is None:
        logger.warning("The model gave a time without a zone, using UTC: %s", at.isoformat())
        at = at.replace(tzinfo=UTC)
    _add_task(turn, at, action.prompt, action.description)


async def read_without_reply(turn: Turn, action: ActionReadWithoutReply) -> None:
    if action.follow_up_minutes > 0:
        _add_task(
            turn,
            datetime.now(UTC) + timedelta(minutes=action.follow_up_minutes),
            f"Ответь на последнее сообщение (было отложено: {action.reason})",
            f"Delayed reply: {action.reason}",
        )


def _add_task(turn: Turn, at: datetime, prompt: str, description: str | None) -> None:
    turn.session.add(
        Task(
            user_id=turn.user.id,
            scheduled_at_ts=int(at.timestamp()),
            prompt=prompt,
            description=description,
            status=TaskStatus.pending,
        )
    )


async def update_location(turn: Turn, action: ActionUpdateLocation) -> None:
    ZoneInfo(action.timezone)  # raises if the model made it up: background jobs rely on it
    turn.user.location = action.location
    turn.user.timezone = action.timezone

    state = await turn.session.scalar(
        select(PersonaState).where(PersonaState.user_id == turn.user.id)
    )
    if not state:
        turn.session.add(
            PersonaState(
                user_id=turn.user.id,
                current_mood=Mood.neutral,
                energy_level=3,
                mood_reason="залипаю в телефоне",
                last_day_summary="только начали общаться, ничего срочного не делаю",
            )
        )


async def cool_down(turn: Turn, action: ActionCooldown) -> None:
    seconds = min(max(action.duration_minutes, 0) * 60, int(LONGEST_COOLDOWN.total_seconds()))
    until_ts = int(datetime.now(UTC).timestamp()) + seconds
    await set_user_mute(turn.session, turn.user.id, until_ts, action.reason)


async def set_preference(turn: Turn, action: ActionSetPreference) -> None:
    if is_internal_preference(action.key):
        logger.warning("The model tried to change %s of user %s", action.key, turn.user.id)
        return
    await set_user_preference(turn.session, turn.user.id, action.key, action.value)


async def remember_event(turn: Turn, action: ActionRememberEvent) -> None:
    event = {"title": action.title, "note": action.note}
    add_memory(turn.user.id, {"ts": datetime.now(UTC).isoformat(), **event})


async def remember_fact(turn: Turn, action: ActionRememberFact) -> None:
    update_user_profile(turn.user.id, action.key, action.value)


HANDLERS: dict[type, Callable[[Turn, Any], Awaitable[None]]] = {
    ActionAnswerText: answer_text,
    ActionAnswerVoice: send_voice,
    ActionReaction: react,
    ActionWait: wait,
    ActionDeleteLastMessage: delete_last,
    ActionEditLastMessage: edit_last,
    ActionSendMyPhoto: send_selfie,
    ActionSendPicture: send_picture,
    ActionSendMyVideoNote: send_video_note,
    ActionScheduleTask: schedule_task,
    ActionUpdateLocation: update_location,
    ActionTypoCorrection: correct_typo,
    ActionReadWithoutReply: read_without_reply,
    ActionCooldown: cool_down,
    ActionSetPreference: set_preference,
    ActionForwardOldMessage: return_to_old_topic,
    ActionRememberEvent: remember_event,
    ActionRememberFact: remember_fact,
}


async def process_action(
    action: Action,
    bot: Bot,
    session: AsyncSession,
    user: User,
    storage: Storage,
    reason: Select[tuple[int]] | None,
) -> None:
    turn = Turn(bot, session, user, storage, await get_chat_id(user, session), reason)
    await turn.check()
    await HANDLERS[type(action)](turn, action)


async def process_response(
    response: Response,
    bot: Bot,
    session: AsyncSession,
    user: User,
    storage: Storage,
    reason: Select[tuple[int]] | None,
) -> list[Exception]:
    """Each action is saved on its own, so a failed one does not undo or stop the others.

    The rest is dropped when the reason, a message or a task, is no longer there.

    Return the errors of the failed actions.
    """
    user_id = user.id
    errors: list[Exception] = []
    for action in response.actions:
        try:
            await process_action(action, bot, session, user, storage, reason)
            await session.commit()
            logger.info("Action %s completed for user %s", action.type, user_id)
        except ConversationGone:
            logger.info("User %s took the reason away, the rest is dropped", user_id)
            await session.rollback()
            await session.refresh(user)
            break
        except Exception as error:
            logger.exception("Action %s failed for user %s", action.type, user_id)
            await session.rollback()
            await session.refresh(user)
            errors.append(error)
    return errors
