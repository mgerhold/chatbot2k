"""Add a table for the limiters of the audio mixer (#386): one per channel

Revision ID: c3f8a1d6e924
Revises: a4d7e2c9f310
Create Date: 2026-12-21 15:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c3f8a1d6e924"
down_revision: str | Sequence[str] | None = "a4d7e2c9f310"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "limitersetting",
        sa.Column("channel", sa.String(), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), nullable=False),
        sa.Column("ceiling_db", sa.Float(), nullable=False),
        sa.Column("input_gain_db", sa.Float(), nullable=False),
        sa.Column("release_ms", sa.Float(), nullable=False),
        sa.Column("lookahead_ms", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("channel"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("limitersetting")
