"""Create analysis runs and their resumable parts."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import BIGINT, INTEGER, VARCHAR


revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "analysis_runs",
        sa.Column("id", BIGINT(unsigned=True), nullable=False, autoincrement=True),
        sa.Column("conversation_id", BIGINT(unsigned=True), nullable=False),
        sa.Column("source_revision", BIGINT(unsigned=True), nullable=False),
        sa.Column("config_version", BIGINT(unsigned=True), nullable=False),
        sa.Column("last_message_id", BIGINT(unsigned=True)),
        sa.Column("provider_id", BIGINT(unsigned=True), nullable=False),
        sa.Column("model", VARCHAR(64, collation="utf8mb4_0900_bin"), nullable=False),
        sa.Column("prompt_version", INTEGER(unsigned=True), nullable=False),
        sa.Column("schema_version", INTEGER(unsigned=True), nullable=False),
        sa.Column("budget", sa.JSON(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False, server_default="running"),
        sa.Column(
            "active_slot", sa.SmallInteger(),
            sa.Computed("CASE WHEN state IN ('running', 'retry_wait') THEN 1 ELSE NULL END", persisted=True),
        ),
        sa.Column("lease_token", sa.BINARY(16)),
        sa.Column("source_tokens", BIGINT(unsigned=True)),
        sa.Column("parts_count", INTEGER(unsigned=True)),
        sa.Column("error_code", sa.String(64)),
        sa.Column("added_at", BIGINT(unsigned=True), nullable=False),
        sa.Column("updated_at", BIGINT(unsigned=True), nullable=False),
        sa.Column("finished_at", BIGINT(unsigned=True)),
        sa.PrimaryKeyConstraint("id", name="pk_analysis_runs"),
        sa.ForeignKeyConstraint(
            ["conversation_id"], ["conversations.id"],
            name="fk_analysis_runs_conversation_id_conversations", ondelete="CASCADE",
        ),
        sa.UniqueConstraint("conversation_id", "active_slot", name="uq_analysis_active"),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
    )
    op.create_index("ix_analysis_revision", "analysis_runs", ["conversation_id", "source_revision", "config_version"])
    op.create_table(
        "analysis_parts",
        sa.Column("id", BIGINT(unsigned=True), nullable=False, autoincrement=True),
        sa.Column("run_id", BIGINT(unsigned=True), nullable=False),
        sa.Column("level", INTEGER(unsigned=True), nullable=False, server_default="0"),
        sa.Column("part_number", INTEGER(unsigned=True), nullable=False),
        sa.Column("source_token_start", BIGINT(unsigned=True), nullable=False),
        sa.Column("source_token_end", BIGINT(unsigned=True), nullable=False),
        sa.Column(
            "primary_token_count", BIGINT(unsigned=True),
            sa.Computed("source_token_end - source_token_start", persisted=True), nullable=False,
        ),
        sa.Column("state", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("attempts", INTEGER(unsigned=True), nullable=False, server_default="0"),
        sa.Column("result", sa.JSON(none_as_null=True)),
        sa.Column("error_code", sa.String(64)),
        sa.Column("added_at", BIGINT(unsigned=True), nullable=False),
        sa.Column("updated_at", BIGINT(unsigned=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_analysis_parts"),
        sa.ForeignKeyConstraint(
            ["run_id"], ["analysis_runs.id"], name="fk_analysis_parts_run_id_analysis_runs", ondelete="CASCADE",
        ),
        sa.UniqueConstraint("run_id", "level", "part_number", name="uq_analysis_part"),
        sa.CheckConstraint("source_token_end > source_token_start", name="ck_analysis_parts_range"),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
    )
    op.create_index("ix_analysis_parts_state", "analysis_parts", ["run_id", "state", "level", "part_number"])


def downgrade():
    op.drop_table("analysis_parts")
    op.drop_table("analysis_runs")
