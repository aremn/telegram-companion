"""Tables of the first version."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "quests",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("quest_key", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("achievement_name", sa.String(length=128), nullable=False),
        sa.Column(
            "category",
            sa.Enum(
                "childhood",
                "dreams",
                "fears",
                "relationships",
                "family",
                "secrets",
                "flirt",
                "deep_talk",
                "humor",
                "support",
                name="questcategory",
            ),
            nullable=False,
        ),
        sa.Column("trigger_hints", sa.Text(), nullable=False),
        sa.Column(
            "required_stage",
            sa.Enum(
                "stranger",
                "acquaintance",
                "friend",
                "close_friend",
                "romantic",
                name="relationshipstage",
            ),
            nullable=False,
        ),
        sa.Column("closeness_reward", sa.Integer(), nullable=False),
        sa.Column("trust_reward", sa.Integer(), nullable=False),
        sa.Column("affection_reward", sa.Integer(), nullable=False),
        sa.Column("story_content", sa.Text(), nullable=True),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("created_at_ts", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_quests_quest_key"), "quests", ["quest_key"], unique=True)
    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("telegram_id", sa.BigInteger(), nullable=False),
        sa.Column("telegram_username", sa.String(length=255), nullable=True),
        sa.Column("first_name", sa.String(length=255), nullable=False),
        sa.Column("last_name", sa.String(length=255), nullable=True),
        sa.Column("metrika_id", sa.String(length=255), nullable=True),
        sa.Column("location", sa.String(length=255), nullable=True),
        sa.Column("timezone", sa.String(length=64), nullable=True),
        sa.Column("processing_started_at_ts", sa.BigInteger(), nullable=True),
        sa.Column("last_updated_at_ts", sa.BigInteger(), nullable=True),
        sa.Column("created_at_ts", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_users_last_updated_at_ts"), "users", ["last_updated_at_ts"], unique=False
    )
    op.create_index(op.f("ix_users_metrika_id"), "users", ["metrika_id"], unique=True)
    op.create_index(
        op.f("ix_users_processing_started_at_ts"),
        "users",
        ["processing_started_at_ts"],
        unique=False,
    )
    op.create_index(op.f("ix_users_telegram_id"), "users", ["telegram_id"], unique=True)
    op.create_table(
        "messages",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("role", sa.Enum("user", "assistant", name="messagerole"), nullable=False),
        sa.Column("message_telegram_id", sa.BigInteger(), nullable=True),
        sa.Column("text", sa.Text(), nullable=True),
        sa.Column(
            "media_type",
            sa.Enum(
                "photo",
                "voice",
                "audio",
                "video",
                "document",
                "sticker",
                "animation",
                "video_note",
                name="mediatype",
            ),
            nullable=True,
        ),
        sa.Column("media_file_key", sa.String(length=512), nullable=True),
        sa.Column("media_sha256", sa.String(length=64), nullable=True),
        sa.Column("media_size", sa.Integer(), nullable=True),
        sa.Column("mime_type", sa.String(length=128), nullable=True),
        sa.Column("media_group_id", sa.String(length=255), nullable=True),
        sa.Column("is_forward", sa.Boolean(), nullable=False),
        sa.Column("message_from_name", sa.String(length=255), nullable=True),
        sa.Column("reply_to_telegram_id", sa.BigInteger(), nullable=True),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("created_at_ts", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_messages_media_group_id"), "messages", ["media_group_id"], unique=False
    )
    op.create_index(op.f("ix_messages_media_sha256"), "messages", ["media_sha256"], unique=False)
    op.create_index(
        op.f("ix_messages_message_telegram_id"), "messages", ["message_telegram_id"], unique=False
    )
    op.create_table(
        "persona_states",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column(
            "current_mood",
            sa.Enum(
                "neutral",
                "happy",
                "excited",
                "tired",
                "sleepy",
                "annoyed",
                "sad",
                "playful",
                "flirty",
                "bored",
                name="mood",
            ),
            nullable=False,
        ),
        sa.Column("mood_reason", sa.Text(), nullable=True),
        sa.Column("energy_level", sa.Integer(), nullable=False),
        sa.Column("last_day_summary", sa.Text(), nullable=True),
        sa.Column("last_updated_ts", sa.BigInteger(), nullable=False),
        sa.Column("closeness", sa.Integer(), nullable=False),
        sa.Column("trust", sa.Integer(), nullable=False),
        sa.Column("affection", sa.Integer(), nullable=False),
        sa.Column(
            "relationship_stage",
            sa.Enum(
                "stranger",
                "acquaintance",
                "friend",
                "close_friend",
                "romantic",
                name="relationshipstage",
            ),
            nullable=False,
        ),
        sa.Column("created_at_ts", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_persona_states_user_id"), "persona_states", ["user_id"], unique=True)
    op.create_table(
        "tasks",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("scheduled_at_ts", sa.BigInteger(), nullable=False),
        sa.Column("prompt", sa.Text(), nullable=False),
        sa.Column(
            "status",
            sa.Enum("pending", "completed", "failed", "cancelled", name="taskstatus"),
            nullable=False,
        ),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("executed_at_ts", sa.BigInteger(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at_ts", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_tasks_scheduled_at_ts"), "tasks", ["scheduled_at_ts"], unique=False)
    op.create_index(op.f("ix_tasks_status"), "tasks", ["status"], unique=False)
    op.create_index(op.f("ix_tasks_user_id"), "tasks", ["user_id"], unique=False)
    op.create_table(
        "user_mutes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("muted_until_ts", sa.BigInteger(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("updated_at_ts", sa.BigInteger(), nullable=False),
        sa.Column("created_at_ts", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_user_mutes_muted_until_ts"), "user_mutes", ["muted_until_ts"], unique=False
    )
    op.create_index(op.f("ix_user_mutes_user_id"), "user_mutes", ["user_id"], unique=True)
    op.create_table(
        "user_preferences",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("key", sa.String(length=128), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("updated_at_ts", sa.BigInteger(), nullable=False),
        sa.Column("created_at_ts", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "key", name="uq_user_preferences_user_id_key"),
    )
    op.create_index(
        op.f("ix_user_preferences_user_id"), "user_preferences", ["user_id"], unique=False
    )
    op.create_table(
        "user_quests",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("quest_id", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            sa.Enum("locked", "available", "in_progress", "completed", name="queststatus"),
            nullable=False,
        ),
        sa.Column("progress_notes", sa.Text(), nullable=True),
        sa.Column("completed_at_ts", sa.BigInteger(), nullable=True),
        sa.Column("achievement_shown", sa.Boolean(), nullable=False),
        sa.Column("created_at_ts", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["quest_id"],
            ["quests.id"],
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_user_quests_quest_id"), "user_quests", ["quest_id"], unique=False)
    op.create_index(op.f("ix_user_quests_user_id"), "user_quests", ["user_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_user_quests_user_id"), table_name="user_quests")
    op.drop_index(op.f("ix_user_quests_quest_id"), table_name="user_quests")
    op.drop_table("user_quests")
    op.drop_index(op.f("ix_user_preferences_user_id"), table_name="user_preferences")
    op.drop_table("user_preferences")
    op.drop_index(op.f("ix_user_mutes_user_id"), table_name="user_mutes")
    op.drop_index(op.f("ix_user_mutes_muted_until_ts"), table_name="user_mutes")
    op.drop_table("user_mutes")
    op.drop_index(op.f("ix_tasks_user_id"), table_name="tasks")
    op.drop_index(op.f("ix_tasks_status"), table_name="tasks")
    op.drop_index(op.f("ix_tasks_scheduled_at_ts"), table_name="tasks")
    op.drop_table("tasks")
    op.drop_index(op.f("ix_persona_states_user_id"), table_name="persona_states")
    op.drop_table("persona_states")
    op.drop_index(op.f("ix_messages_message_telegram_id"), table_name="messages")
    op.drop_index(op.f("ix_messages_media_sha256"), table_name="messages")
    op.drop_index(op.f("ix_messages_media_group_id"), table_name="messages")
    op.drop_table("messages")
    op.drop_index(op.f("ix_users_telegram_id"), table_name="users")
    op.drop_index(op.f("ix_users_processing_started_at_ts"), table_name="users")
    op.drop_index(op.f("ix_users_metrika_id"), table_name="users")
    op.drop_index(op.f("ix_users_last_updated_at_ts"), table_name="users")
    op.drop_table("users")
    op.drop_index(op.f("ix_quests_quest_key"), table_name="quests")
    op.drop_table("quests")
    for name in (
        "queststatus",
        "taskstatus",
        "mood",
        "mediatype",
        "messagerole",
        "relationshipstage",
        "questcategory",
    ):
        sa.Enum(name=name).drop(op.get_bind(), checkfirst=True)
