from __future__ import annotations

import logging

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from shared.instance_paths import episodes_dir, memories_dir, profiles_dir
from shared.models import Message as DbMessage
from shared.models import PersonaState, Task, UserMute, UserQuest

logger = logging.getLogger(__name__)


async def wipe_user_conversation_state(session: AsyncSession, user) -> None:
    await wipe_user_conversation_state_scoped(session, user)


async def wipe_user_conversation_state_scoped(
    session: AsyncSession,
    user,
    *,
    wipe_files: bool = True,
    bot_id: int | None = None,
) -> None:
    await session.execute(delete(DbMessage).where(DbMessage.user_id == user.id))
    await session.execute(delete(PersonaState).where(PersonaState.user_id == user.id))
    await session.execute(delete(UserQuest).where(UserQuest.user_id == user.id))
    await session.execute(delete(Task).where(Task.user_id == user.id))
    await session.execute(delete(UserMute).where(UserMute.user_id == user.id))

    user.processing_started_at_ts = None
    user.last_updated_at_ts = None
    await session.flush()

    if not wipe_files:
        return

    for directory in (
        episodes_dir(bot_id=bot_id),
        memories_dir(bot_id=bot_id),
        profiles_dir(bot_id=bot_id),
    ):
        path = directory / f"{user.id}.json"
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            logger.debug("Failed to delete %s for user %s: %s", path, user.id, exc)
