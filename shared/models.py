from __future__ import annotations

import enum
from datetime import UTC, datetime

from sqlalchemy import BigInteger, Enum, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, MappedAsDataclass, mapped_column, relationship


class Base(MappedAsDataclass, DeclarativeBase):
    pass


def _utc_timestamp() -> int:
    return int(datetime.now(tz=UTC).timestamp())


class BaseWithTimestamp(Base):
    __abstract__ = True

    created_at_ts: Mapped[int] = mapped_column(
        BigInteger,
        init=False,
        default_factory=_utc_timestamp,
    )

    @property
    def created_at(self) -> datetime:
        return datetime.fromtimestamp(self.created_at_ts, tz=UTC)


class MessageRole(enum.Enum):
    user = "user"
    assistant = "assistant"


class MediaType(enum.Enum):
    photo = "photo"
    voice = "voice"
    audio = "audio"
    video = "video"
    document = "document"
    sticker = "sticker"
    animation = "animation"
    video_note = "video_note"


class TaskStatus(enum.Enum):
    pending = "pending"
    completed = "completed"
    failed = "failed"
    cancelled = "cancelled"


class Mood(enum.Enum):
    neutral = "neutral"
    happy = "happy"
    excited = "excited"
    tired = "tired"
    sleepy = "sleepy"
    annoyed = "annoyed"
    sad = "sad"
    playful = "playful"
    flirty = "flirty"
    bored = "bored"


class RelationshipStage(enum.Enum):
    stranger = "stranger"
    acquaintance = "acquaintance"
    friend = "friend"
    close_friend = "close_friend"
    romantic = "romantic"


class QuestCategory(enum.Enum):
    childhood = "childhood"
    dreams = "dreams"
    fears = "fears"
    relationships = "relationships"
    family = "family"
    secrets = "secrets"
    flirt = "flirt"
    deep_talk = "deep_talk"
    humor = "humor"
    support = "support"


class QuestStatus(enum.Enum):
    locked = "locked"
    available = "available"
    in_progress = "in_progress"
    completed = "completed"


class User(BaseWithTimestamp):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    telegram_username: Mapped[str | None] = mapped_column(String(255), nullable=True)
    first_name: Mapped[str] = mapped_column(String(255), nullable=False)
    last_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Not unique: a link that a user shares brings other people with the same id.
    metrika_id: Mapped[str | None] = mapped_column(String(255), index=True, default=None)

    location: Mapped[str | None] = mapped_column(String(255), default=None)
    timezone: Mapped[str | None] = mapped_column(String(64), default=None)

    processing_started_at_ts: Mapped[int | None] = mapped_column(
        BigInteger, default=None, index=True
    )
    last_updated_at_ts: Mapped[int | None] = mapped_column(BigInteger, default=None, index=True)

    messages: Mapped[list[Message]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
        order_by="Message.id",
        lazy="raise",  # a whole conversation is loaded only where it is asked for
        init=False,
        passive_deletes=True,
    )


class Message(BaseWithTimestamp):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    role: Mapped[MessageRole] = mapped_column(Enum(MessageRole))

    message_telegram_id: Mapped[int | None] = mapped_column(BigInteger, index=True, default=None)
    chat_id: Mapped[int | None] = mapped_column(BigInteger, default=None)
    text: Mapped[str | None] = mapped_column(Text, default=None)

    media_type: Mapped[MediaType | None] = mapped_column(Enum(MediaType), default=None)
    media_file_key: Mapped[str | None] = mapped_column(String(512), default=None)
    media_sha256: Mapped[str | None] = mapped_column(String(64), index=True, default=None)
    media_size: Mapped[int | None] = mapped_column(Integer, default=None)
    mime_type: Mapped[str | None] = mapped_column(String(128), default=None)
    media_group_id: Mapped[str | None] = mapped_column(String(255), index=True, default=None)
    is_forward: Mapped[bool] = mapped_column(default=False)
    message_from_name: Mapped[str | None] = mapped_column(String(255), default=None)
    reply_to_telegram_id: Mapped[int | None] = mapped_column(BigInteger, default=None)

    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), default=None)
    user: Mapped[User] = relationship(back_populates="messages", init=False)


class Task(BaseWithTimestamp):
    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    scheduled_at_ts: Mapped[int] = mapped_column(BigInteger, index=True)
    prompt: Mapped[str] = mapped_column(Text)

    status: Mapped[TaskStatus] = mapped_column(
        Enum(TaskStatus), default=TaskStatus.pending, index=True
    )
    description: Mapped[str | None] = mapped_column(Text, default=None)
    executed_at_ts: Mapped[int | None] = mapped_column(BigInteger, default=None)
    error_message: Mapped[str | None] = mapped_column(Text, default=None)

    user: Mapped[User] = relationship(init=False)


class PersonaState(BaseWithTimestamp):
    __tablename__ = "persona_states"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), unique=True, index=True)

    current_mood: Mapped[Mood] = mapped_column(Enum(Mood), default=Mood.neutral)
    mood_reason: Mapped[str | None] = mapped_column(Text, default=None)
    energy_level: Mapped[int] = mapped_column(Integer, default=5)
    last_day_summary: Mapped[str | None] = mapped_column(Text, default=None)
    last_updated_ts: Mapped[int] = mapped_column(
        BigInteger,
        init=False,
        default_factory=_utc_timestamp,
    )
    closeness: Mapped[int] = mapped_column(Integer, default=5)
    trust: Mapped[int] = mapped_column(Integer, default=5)
    affection: Mapped[int] = mapped_column(Integer, default=5)
    relationship_stage: Mapped[RelationshipStage] = mapped_column(
        Enum(RelationshipStage), default=RelationshipStage.stranger
    )

    user: Mapped[User] = relationship(init=False)


class Quest(BaseWithTimestamp):
    __tablename__ = "quests"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)

    quest_key: Mapped[str] = mapped_column(String(64), unique=True, index=True)

    title: Mapped[str] = mapped_column(String(255))
    description: Mapped[str] = mapped_column(Text)
    achievement_name: Mapped[str] = mapped_column(String(128))

    category: Mapped[QuestCategory] = mapped_column(Enum(QuestCategory))

    trigger_hints: Mapped[str] = mapped_column(Text)

    required_stage: Mapped[RelationshipStage] = mapped_column(
        Enum(RelationshipStage), default=RelationshipStage.stranger
    )

    closeness_reward: Mapped[int] = mapped_column(Integer, default=5)
    trust_reward: Mapped[int] = mapped_column(Integer, default=5)
    affection_reward: Mapped[int] = mapped_column(Integer, default=5)

    story_content: Mapped[str | None] = mapped_column(Text, default=None)

    priority: Mapped[int] = mapped_column(Integer, default=0)


class UserQuest(BaseWithTimestamp):
    __tablename__ = "user_quests"
    __table_args__ = (
        UniqueConstraint("user_id", "quest_id", name="uq_user_quests_user_id_quest_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    quest_id: Mapped[int] = mapped_column(ForeignKey("quests.id"), index=True)

    status: Mapped[QuestStatus] = mapped_column(Enum(QuestStatus), default=QuestStatus.locked)
    progress_notes: Mapped[str | None] = mapped_column(Text, default=None)
    completed_at_ts: Mapped[int | None] = mapped_column(BigInteger, default=None)
    achievement_shown: Mapped[bool] = mapped_column(default=False)

    user: Mapped[User] = relationship(init=False)
    quest: Mapped[Quest] = relationship(init=False)


class UserPreference(BaseWithTimestamp):
    __tablename__ = "user_preferences"
    __table_args__ = (UniqueConstraint("user_id", "key", name="uq_user_preferences_user_id_key"),)

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    key: Mapped[str] = mapped_column(String(128))
    value: Mapped[str] = mapped_column(Text)
    updated_at_ts: Mapped[int] = mapped_column(
        BigInteger,
        default_factory=_utc_timestamp,
        onupdate=_utc_timestamp,
    )

    user: Mapped[User] = relationship(init=False)


class UserMute(BaseWithTimestamp):
    __tablename__ = "user_mutes"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), unique=True, index=True)
    muted_until_ts: Mapped[int] = mapped_column(BigInteger, index=True)
    reason: Mapped[str | None] = mapped_column(Text, default=None)
    updated_at_ts: Mapped[int] = mapped_column(
        BigInteger,
        default_factory=_utc_timestamp,
        onupdate=_utc_timestamp,
    )

    user: Mapped[User] = relationship(init=False)
