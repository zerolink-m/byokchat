"""Persist continuation results and errors in the generation log."""

import sqlalchemy as sa
from alembic import op


revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "generation_requests",
        sa.Column("operation", sa.String(16), server_default="generation", nullable=False),
    )
    op.add_column("generation_requests", sa.Column("response_snapshot", sa.JSON(none_as_null=True)))
    op.add_column("generation_requests", sa.Column("failure_code", sa.String(3)))


def downgrade():
    op.drop_column("generation_requests", "failure_code")
    op.drop_column("generation_requests", "response_snapshot")
    op.drop_column("generation_requests", "operation")
