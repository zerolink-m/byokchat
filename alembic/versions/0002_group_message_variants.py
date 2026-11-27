"""Group regenerated replies at a stable position in the conversation."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import BIGINT


revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("messages", sa.Column("variant_group_id", BIGINT(unsigned=True), nullable=True))
    op.execute("""
        UPDATE messages AS message
        LEFT JOIN (
            SELECT conversation_id, reply_to_id, MIN(id) AS first_reply_id
            FROM messages
            WHERE role = 'assistant' AND kind <> 'greeting' AND reply_to_id IS NOT NULL
            GROUP BY conversation_id, reply_to_id
        ) AS replies ON replies.conversation_id = message.conversation_id
                    AND replies.reply_to_id = message.reply_to_id
        SET message.variant_group_id = COALESCE(replies.first_reply_id, message.id)
        WHERE message.role = 'assistant' AND message.kind <> 'greeting'
    """)
    op.execute("""
        UPDATE conversations AS conversation
        JOIN messages AS message ON message.id = conversation.memory_through_id
        SET conversation.memory_through_id = message.variant_group_id
        WHERE message.variant_group_id IS NOT NULL
    """)
    op.create_index("ix_messages_variant_group", "messages", ["conversation_id", "variant_group_id"])


def downgrade():
    op.drop_index("ix_messages_variant_group", table_name="messages")
    op.drop_column("messages", "variant_group_id")
