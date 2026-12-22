"""Add a placement on the overlay to soundboard clips and entrance sounds: where their video shows (#432)

Revision ID: c6a8e0f2b347
Revises: b8f2c4d6e013
Create Date: 2026-12-22 15:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c6a8e0f2b347"
down_revision: str | Sequence[str] | None = "b8f2c4d6e013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("soundboardcommand", "entrancesound")
_COLUMNS = ("placement_x", "placement_y", "placement_width", "placement_height")


def upgrade() -> None:
    """Upgrade schema."""
    for table in _TABLES:
        with op.batch_alter_table(table, schema=None) as batch_op:
            for column in _COLUMNS:
                batch_op.add_column(sa.Column(column, sa.Integer(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    for table in _TABLES:
        with op.batch_alter_table(table, schema=None) as batch_op:
            for column in reversed(_COLUMNS):
                batch_op.drop_column(column)
