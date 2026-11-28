"""Add the optional account-wide prompt."""

import sqlalchemy as sa
from alembic import op


revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("prompt", sa.Text(), nullable=True))


def downgrade():
    op.drop_column("users", "prompt")
