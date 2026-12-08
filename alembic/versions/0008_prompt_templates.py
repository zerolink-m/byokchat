"""Add user-owned prompt templates."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import BIGINT


revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "prompt_templates",
        sa.Column("id", BIGINT(unsigned=True), nullable=False, autoincrement=True),
        sa.Column("user_id", BIGINT(unsigned=True), nullable=False),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("added_at", BIGINT(unsigned=True), nullable=False),
        sa.Column("updated_at", BIGINT(unsigned=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_prompt_templates"),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_prompt_templates_user_id_users", ondelete="CASCADE",
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
    )
    op.create_index("ix_prompt_templates_user", "prompt_templates", ["user_id", "id"])


def downgrade():
    op.drop_table("prompt_templates")
