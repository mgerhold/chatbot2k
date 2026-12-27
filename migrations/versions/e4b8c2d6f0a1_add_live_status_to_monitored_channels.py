"""Add when the monitored channels were live to the live notification channels (#97)

Revision ID: e4b8c2d6f0a1
Revises: a3d5f7b9c1e2
Create Date: 2026-12-27 15:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e4b8c2d6f0a1"
down_revision: str | Sequence[str] | None = "a3d5f7b9c1e2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("livenotificationchannel", schema=None) as batch_op:
        batch_op.add_column(sa.Column("live_since", sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column("last_live_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("livenotificationchannel", schema=None) as batch_op:
        batch_op.drop_column("last_live_at")
        batch_op.drop_column("live_since")
