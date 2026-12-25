"""Add the singleton service settings row."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import BIGINT, INTEGER, TINYINT, VARCHAR

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def _u64():
    return sa.BigInteger().with_variant(BIGINT(unsigned=True), "mysql")


def _u32():
    return sa.Integer().with_variant(INTEGER(unsigned=True), "mysql")


def upgrade():
    op.create_table(
        "service_settings",
        sa.Column("id", sa.SmallInteger().with_variant(TINYINT(unsigned=True), "mysql"), primary_key=True,
                  autoincrement=False, server_default="1"),
        sa.Column("generation_defaults", sa.JSON(), nullable=False),
        sa.Column("fallback_limits", sa.JSON(), nullable=False),
        sa.Column("analysis_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("analysis_provider_id", _u64(), sa.ForeignKey("providers.id", ondelete="SET NULL")),
        sa.Column("analysis_model", sa.String(64).with_variant(VARCHAR(64, collation="utf8mb4_0900_bin"), "mysql")),
        sa.Column("analysis_config_version", _u64(), nullable=False, server_default="1"),
        sa.Column("analysis_prompt_version", _u32(), nullable=False, server_default="1"),
        sa.Column("analysis_schema_version", _u32(), nullable=False, server_default="2"),
        sa.Column("analysis_output_tokens", _u32(), nullable=False, server_default="1024"),
        sa.Column("analysis_interval_seconds", _u32(), nullable=False, server_default="60"),
        sa.Column("analysis_batch_size", _u32(), nullable=False, server_default="10"),
        sa.Column("analysis_max_attempts", _u32(), nullable=False, server_default="3"),
        sa.Column("analysis_lease_seconds", _u32(), nullable=False, server_default="300"),
        sa.Column("real_nsfw_rules", sa.JSON(), nullable=False),
        sa.Column("added_at", _u64(), nullable=False),
        sa.Column("updated_at", _u64(), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_service_settings_singleton"),
        mysql_engine="InnoDB", mysql_charset="utf8mb4",
    )
    op.execute("""
        INSERT INTO service_settings
            (id, generation_defaults, fallback_limits, analysis_enabled,
             analysis_config_version, analysis_prompt_version, analysis_schema_version,
             analysis_output_tokens, analysis_interval_seconds, analysis_batch_size,
             analysis_max_attempts, analysis_lease_seconds, real_nsfw_rules,
             added_at, updated_at)
        VALUES
            (1, '{}', '{}', FALSE, 1, 1, 2, 1024, 60, 10, 3, 300,
             JSON_OBJECT('adult_content', 70, 'explicit_sexual_content', 50),
             UNIX_TIMESTAMP(), UNIX_TIMESTAMP())
    """)


def downgrade():
    op.drop_table("service_settings")
