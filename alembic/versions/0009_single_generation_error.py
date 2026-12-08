"""Keep a single pending generation error per conversation."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import BIGINT


revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("generation_requests", sa.Column("removed_error_id", BIGINT(unsigned=True)))
    op.create_index("ix_messages_kind", "messages", ["conversation_id", "kind", "id"])
    op.execute("""
        DELETE message FROM messages AS message
        JOIN (
            SELECT conversation_id, MAX(id) AS latest_id
            FROM messages
            WHERE role = 'assistant' AND kind IN ('text', 'generation_error')
            GROUP BY conversation_id
        ) AS latest ON latest.conversation_id = message.conversation_id
        WHERE message.kind = 'generation_error' AND message.id <> latest.latest_id
    """)
    op.execute("UPDATE messages SET variant_group_id = NULL WHERE kind = 'generation_error'")


def downgrade():
    op.execute("UPDATE messages SET variant_group_id = id WHERE kind = 'generation_error'")
    op.drop_index("ix_messages_kind", table_name="messages")
    op.drop_column("generation_requests", "removed_error_id")
