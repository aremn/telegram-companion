from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from shared.instance_paths import episodes_dir, memories_dir, profiles_dir
from shared.models import Message, PersonaState, Task, User, UserMute, UserQuest


async def wipe_user_conversation_state(
    session: AsyncSession, user: User, *, bot_id: int | None = None
) -> None:
    """Forget the conversation with a user. The files are those of this bot unless another is given."""
    for model in (Message, PersonaState, UserQuest, Task, UserMute):
        await session.execute(delete(model).where(model.user_id == user.id))
    user.processing_started_at_ts = None
    user.last_updated_at_ts = None
    await session.flush()
    for directory in (episodes_dir, memories_dir, profiles_dir):
        (directory(bot_id=bot_id) / f"{user.id}.json").unlink(missing_ok=True)
