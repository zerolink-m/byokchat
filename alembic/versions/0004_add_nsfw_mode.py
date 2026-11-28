"""Add account and conversation NSFW preferences."""

import sqlalchemy as sa
from alembic import op


revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade():
    for table in ("users", "conversations"):
        op.add_column(table, sa.Column("nsfw_mode", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    for table in ("conversations", "users"):
        op.drop_column(table, "nsfw_mode")
