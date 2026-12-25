"""Add analysis queue and published results to conversations."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import BIGINT, INTEGER


revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("conversations", sa.Column(
        "analysis_source_revision", BIGINT(unsigned=True), nullable=False, server_default="1",
    ))
    op.add_column("conversations", sa.Column("analysis_analyzed_revision", BIGINT(unsigned=True)))
    op.add_column("conversations", sa.Column("analysis_config_version", BIGINT(unsigned=True)))
    op.add_column("conversations", sa.Column(
        "analysis_status", sa.String(16), nullable=False, server_default="pending",
    ))
    op.add_column("conversations", sa.Column("analysis_completed_at", BIGINT(unsigned=True)))
    op.add_column("conversations", sa.Column("analysis_last_message_id", BIGINT(unsigned=True)))
    op.add_column("conversations", sa.Column("analysis_result", sa.JSON(none_as_null=True)))
    op.add_column("conversations", sa.Column("real_nsfw", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("conversations", sa.Column(
        "analysis_attempts", INTEGER(unsigned=True), nullable=False, server_default="0",
    ))
    op.add_column("conversations", sa.Column("analysis_error", sa.String(64)))
    op.add_column("conversations", sa.Column("analysis_next_attempt_at", BIGINT(unsigned=True)))
    op.add_column("conversations", sa.Column("analysis_lease_until", BIGINT(unsigned=True)))
    op.create_index(
        "ix_conversations_analysis_queue", "conversations", ["analysis_status", "analysis_next_attempt_at", "id"],
    )
    op.create_index(
        "ix_conversations_analysis_lease", "conversations", ["analysis_status", "analysis_lease_until", "id"],
    )
    op.create_index("ix_conversations_analysis_version", "conversations", ["analysis_config_version", "id"])


def downgrade():
    op.drop_index("ix_conversations_analysis_version", table_name="conversations")
    op.drop_index("ix_conversations_analysis_lease", table_name="conversations")
    op.drop_index("ix_conversations_analysis_queue", table_name="conversations")
    op.drop_column("conversations", "analysis_lease_until")
    op.drop_column("conversations", "analysis_next_attempt_at")
    op.drop_column("conversations", "analysis_error")
    op.drop_column("conversations", "analysis_attempts")
    op.drop_column("conversations", "real_nsfw")
    op.drop_column("conversations", "analysis_result")
    op.drop_column("conversations", "analysis_last_message_id")
    op.drop_column("conversations", "analysis_completed_at")
    op.drop_column("conversations", "analysis_status")
    op.drop_column("conversations", "analysis_config_version")
    op.drop_column("conversations", "analysis_analyzed_revision")
    op.drop_column("conversations", "analysis_source_revision")
