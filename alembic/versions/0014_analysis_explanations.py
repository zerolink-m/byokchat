"""Link published analyses to runs and store resumable explanations."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import BIGINT, INTEGER


revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


SETTINGS = (
    ("analysis_explanations_enabled", sa.Boolean(), sa.false()),
    ("analysis_explanation_output_tokens", INTEGER(unsigned=True), "4096"),
    ("analysis_description_max_chars", INTEGER(unsigned=True), "350"),
    ("analysis_max_citations", INTEGER(unsigned=True), "2"),
    ("analysis_quote_max_chars", INTEGER(unsigned=True), "200"),
    ("analysis_explanation_language", sa.String(16), "ru"),
    ("explanation_config_version", BIGINT(unsigned=True), "1"),
)


def upgrade():
    for name, column_type, default in SETTINGS:
        op.add_column("service_settings", sa.Column(name, column_type, nullable=False, server_default=default))

    op.add_column("conversations", sa.Column("analysis_run_id", BIGINT(unsigned=True)))
    # Never choose between repeated runs or enqueue work for existing chats.
    op.execute("""
        UPDATE conversations AS c
        SET analysis_run_id = (
            SELECT MIN(r.id) FROM analysis_runs AS r
            WHERE r.conversation_id = c.id
              AND r.state = 'completed'
              AND r.source_revision = c.analysis_analyzed_revision
              AND r.config_version = c.analysis_config_version
              AND (r.last_message_id = c.analysis_last_message_id
                   OR (r.last_message_id IS NULL AND c.analysis_last_message_id IS NULL))
            HAVING COUNT(*) = 1
        )
        WHERE c.analysis_status = 'completed'
          AND c.analysis_result IS NOT NULL
          AND c.analysis_analyzed_revision = c.analysis_source_revision
    """)

    op.create_table(
        "analysis_explanations",
        sa.Column("id", BIGINT(unsigned=True), nullable=False, autoincrement=True),
        sa.Column("conversation_id", BIGINT(unsigned=True), nullable=False),
        sa.Column("run_id", BIGINT(unsigned=True), nullable=False),
        sa.Column("source_revision", BIGINT(unsigned=True), nullable=False),
        sa.Column("config_version", BIGINT(unsigned=True), nullable=False),
        sa.Column("explanation_config_version", BIGINT(unsigned=True), nullable=False, server_default="1"),
        sa.Column("schema_version", INTEGER(unsigned=True), nullable=False, server_default="1"),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("result", sa.JSON(none_as_null=True)),
        sa.Column("checkpoint", sa.JSON(none_as_null=True)),
        sa.Column("attempts", INTEGER(unsigned=True), nullable=False, server_default="0"),
        sa.Column("error_code", sa.String(64)),
        sa.Column("next_attempt_at", BIGINT(unsigned=True)),
        sa.Column("lease_until", BIGINT(unsigned=True)),
        sa.Column("lease_token", sa.BINARY(16)),
        sa.Column("completed_at", BIGINT(unsigned=True)),
        sa.Column("added_at", BIGINT(unsigned=True), nullable=False),
        sa.Column("updated_at", BIGINT(unsigned=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_analysis_explanations"),
        sa.UniqueConstraint("conversation_id", name="uq_analysis_explanations_conversation_id"),
        sa.ForeignKeyConstraint(
            ["conversation_id"], ["conversations.id"],
            name="fk_analysis_explanations_conversation_id_conversations", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_id"], ["analysis_runs.id"],
            name="fk_analysis_explanations_run_id_analysis_runs", ondelete="CASCADE",
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
    )
    op.create_index("ix_analysis_explanations_queue", "analysis_explanations", ["status", "next_attempt_at", "id"])
    op.create_index("ix_analysis_explanations_lease", "analysis_explanations", ["status", "lease_until", "id"])


def downgrade():
    op.drop_table("analysis_explanations")
    op.drop_column("conversations", "analysis_run_id")
    for name, _, _ in reversed(SETTINGS):
        op.drop_column("service_settings", name)
