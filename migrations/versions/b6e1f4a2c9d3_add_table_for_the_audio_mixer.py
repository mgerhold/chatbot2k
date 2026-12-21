"""Add a table for the audio mixer (#318): a volume and a mute switch per channel

Revision ID: b6e1f4a2c9d3
Revises: a4d9e2c6b813
Create Date: 2026-12-20 23:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b6e1f4a2c9d3"
down_revision: str | Sequence[str] | None = "a4d9e2c6b813"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "mixerchannelsetting",
        sa.Column("channel", sa.String(), nullable=False),
        sa.Column("volume", sa.Float(), nullable=False),
        sa.Column("is_muted", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("channel"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("mixerchannelsetting")
