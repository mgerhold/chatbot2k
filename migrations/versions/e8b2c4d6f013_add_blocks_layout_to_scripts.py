"""Add the layout of the blocks to scripts: where the stacks of the block editor are, and which blocks are collapsed
(#436)

Revision ID: e8b2c4d6f013
Revises: d4e7a1b9c352
Create Date: 2026-12-22 22:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e8b2c4d6f013"
down_revision: str | Sequence[str] | None = "d4e7a1b9c352"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("script", schema=None) as batch_op:
        batch_op.add_column(sa.Column("blocks_layout", sa.String(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("script", schema=None) as batch_op:
        batch_op.drop_column("blocks_layout")
