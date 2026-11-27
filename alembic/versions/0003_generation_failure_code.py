"""Keep the application error code when replaying a failed generation."""

import sqlalchemy as sa
from alembic import op


revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("messages", sa.Column("error_code", sa.String(3), nullable=True))
    op.execute("UPDATE messages SET error_code = '418' WHERE kind = 'generation_error'")


def downgrade():
    op.drop_column("messages", "error_code")
