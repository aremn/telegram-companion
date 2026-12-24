"""Which chat a message is in. Telegram numbers the messages of every group separately."""

import sqlalchemy as sa

from alembic import op

revision = "0004"
down_revision = "0003"


def upgrade() -> None:
    op.add_column("messages", sa.Column("chat_id", sa.BigInteger(), nullable=True))
    # Older messages of people may come from any group. The bot itself wrote to the private chat,
    # unless another chat was set.
    op.execute(
        """
        UPDATE messages SET chat_id = users.telegram_id
        FROM users
        WHERE users.id = messages.user_id AND messages.role = 'assistant' AND NOT EXISTS (
            SELECT 1 FROM user_preferences
            WHERE user_preferences.user_id = users.id AND key = 'last_chat_id'
        )
        """
    )


def downgrade() -> None:
    op.drop_column("messages", "chat_id")
