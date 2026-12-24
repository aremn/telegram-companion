"""One row per user and quest. A shared link may bring several users with one metrika id."""

from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade() -> None:
    op.execute(
        """
        DELETE FROM user_quests WHERE id IN (
            SELECT id FROM (
                SELECT id, row_number() OVER (
                    PARTITION BY user_id, quest_id ORDER BY (status = 'completed') DESC, id
                ) AS position
                FROM user_quests
            ) AS numbered
            WHERE position > 1
        )
        """
    )
    op.create_unique_constraint(
        "uq_user_quests_user_id_quest_id", "user_quests", ["user_id", "quest_id"]
    )
    op.drop_index("ix_users_metrika_id", table_name="users")
    op.create_index("ix_users_metrika_id", "users", ["metrika_id"])


def downgrade() -> None:
    op.drop_index("ix_users_metrika_id", table_name="users")
    op.create_index("ix_users_metrika_id", "users", ["metrika_id"], unique=True)
    op.drop_constraint("uq_user_quests_user_id_quest_id", "user_quests")
