from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.models import UserMute, UserPreference

# They decide where the bot sends messages and which files it reads.
_INTERNAL_PREFERENCES = ("last_chat_id", "persona_reference_", "self_chat_")


def is_internal_preference(key: str) -> bool:
    return key.strip().lower().startswith(_INTERNAL_PREFERENCES)


def _now_ts() -> int:
    return int(datetime.now(UTC).timestamp())


async def get_user_mute_until_ts(session: AsyncSession, user_id: int) -> int | None:
    mute = await session.scalar(select(UserMute).where(UserMute.user_id == user_id))
    if not mute:
        return None

    now_ts = _now_ts()
    if mute.muted_until_ts <= now_ts:
        await session.delete(mute)
        await session.flush()
        return None
    return int(mute.muted_until_ts)


async def is_user_muted(session: AsyncSession, user_id: int) -> bool:
    return await get_user_mute_until_ts(session, user_id) is not None


async def set_user_mute(
    session: AsyncSession,
    user_id: int,
    until_ts: int,
    reason: str | None,
) -> None:
    now_ts = _now_ts()
    mute = await session.scalar(select(UserMute).where(UserMute.user_id == user_id))
    if mute:
        mute.muted_until_ts = until_ts
        mute.reason = reason
        mute.updated_at_ts = now_ts
    else:
        mute = UserMute(
            user_id=user_id,
            muted_until_ts=until_ts,
            reason=reason,
            updated_at_ts=now_ts,
        )
        session.add(mute)
    await session.flush()


async def get_user_preferences(session: AsyncSession, user_id: int) -> dict[str, str]:
    rows = await session.scalars(select(UserPreference).where(UserPreference.user_id == user_id))
    prefs: dict[str, str] = {}
    for row in rows:
        prefs[str(row.key)] = str(row.value)
    return prefs


async def set_user_preference(
    session: AsyncSession,
    user_id: int,
    key: str,
    value: str,
) -> None:
    key_str = str(key)
    value_str = str(value)
    now_ts = _now_ts()
    pref = await session.scalar(
        select(UserPreference)
        .where(UserPreference.user_id == user_id)
        .where(UserPreference.key == key_str)
    )
    if pref:
        pref.value = value_str
        pref.updated_at_ts = now_ts
    else:
        pref = UserPreference(
            user_id=user_id,
            key=key_str,
            value=value_str,
            updated_at_ts=now_ts,
        )
        session.add(pref)
    await session.flush()
