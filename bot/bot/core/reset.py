import shutil
from collections.abc import Iterable

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.instance_paths import episodes_dir, instance_var_root, memories_dir, profiles_dir
from shared.models import (
    Message,
    PersonaState,
    Task,
    User,
    UserMute,
    UserPreference,
    UserQuest,
)
from shared.persona import PREFERENCE_PREFIX
from shared.storage import Storage
from shared.user_state import is_internal_preference


async def lock_history(session: AsyncSession, user: User) -> None:
    """Wait for messages that are being saved. Without it a DELETE would not see them."""
    await session.execute(select(User.id).where(User.id == user.id).with_for_update())


async def wipe_user_conversation_state(
    session: AsyncSession, user: User, *, bot_id: int | None = None
) -> list[str | None]:
    """Forget the conversation with a user. The files are those of this bot unless another is given.

    Return the media of the messages for `delete_unused_files`.
    """
    await lock_history(session, user)
    media = await session.scalars(select(Message.media_file_key).where(Message.user_id == user.id))
    media = list(media)
    for model in (Message, PersonaState, UserQuest, Task, UserMute):
        await session.execute(delete(model).where(model.user_id == user.id))
    user.processing_started_at_ts = None
    user.last_updated_at_ts = None
    user.location = user.timezone = None
    preferences = await session.scalars(
        select(UserPreference).where(UserPreference.user_id == user.id)
    )
    for preference in preferences:
        # The persona and the chat are settings of the bot, the rest is what it noted about the user.
        key = preference.key.strip().lower()
        if not (is_internal_preference(key) or key.startswith(PREFERENCE_PREFIX)):
            await session.delete(preference)
    await session.flush()
    for directory in (episodes_dir, memories_dir, profiles_dir):
        (directory(bot_id=bot_id) / f"{user.id}.json").unlink(missing_ok=True)
    logs = instance_var_root(bot_id=bot_id) / "agent_logs" / f"user_{user.id}"
    shutil.rmtree(logs, ignore_errors=True)
    return media


async def delete_unused_files(
    session: AsyncSession, storage: Storage, keys: Iterable[str | None]
) -> None:
    """Call after the messages are gone. Equal files are stored once, so others may need them."""
    keys = {key for key in keys if key}
    used = await session.scalars(
        select(Message.media_file_key).where(Message.media_file_key.in_(keys))
    )
    for key in keys.difference(used):
        await storage.delete(key)
