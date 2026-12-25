"""Preserve original bot IDs and start the append-only usage journal."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import BIGINT, VARBINARY


revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("conversations", sa.Column("origin_bot_id", BIGINT(unsigned=True)))
    op.execute("UPDATE conversations SET origin_bot_id = bot_id WHERE bot_id IS NOT NULL")
    op.create_index("ix_conversations_origin_bot", "conversations", ["origin_bot_id", "id"])
    op.create_table(
        "usage_events",
        sa.Column("id", BIGINT(unsigned=True), nullable=False, autoincrement=True),
        sa.Column("created_at", BIGINT(unsigned=True), nullable=False),
        sa.Column("event_type", sa.String(48), nullable=False),
        sa.Column("user_id", BIGINT(unsigned=True)),
        sa.Column("bot_id", BIGINT(unsigned=True)),
        sa.Column("conversation_id", BIGINT(unsigned=True)),
        sa.Column("message_id", BIGINT(unsigned=True)),
        sa.Column("amount", BIGINT(unsigned=True), nullable=False, server_default="1"),
        sa.Column("event_key", VARBINARY(160), nullable=False),
        sa.Column("metadata", sa.JSON(none_as_null=True)),
        sa.PrimaryKeyConstraint("id", name="pk_usage_events"),
        sa.CheckConstraint("amount > 0", name="ck_usage_events_positive_amount"),
        sa.UniqueConstraint("event_key", name="uq_usage_events_event_key"),
        mysql_engine="InnoDB", mysql_charset="utf8mb4",
    )
    op.create_index("ix_usage_events_type_time", "usage_events", ["event_type", "created_at"])
    op.create_index("ix_usage_events_bot_time_type", "usage_events", ["bot_id", "created_at", "event_type"])
    op.create_index("ix_usage_events_time_id", "usage_events", ["created_at", "id"])
    op.execute("""
        INSERT INTO usage_events (event_type, created_at, event_key)
        VALUES ('collection_started', UNIX_TIMESTAMP(), 'collection_started')
    """)


def downgrade():
    op.drop_table("usage_events")
    op.drop_index("ix_conversations_origin_bot", table_name="conversations")
    op.drop_column("conversations", "origin_bot_id")
