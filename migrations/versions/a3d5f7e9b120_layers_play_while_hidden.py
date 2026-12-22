"""Add "play while hidden" to the Stage layers: a hidden layer mutes its sounds, unless the broadcaster unmuted it while
it was hidden (#433)

Revision ID: a3d5f7e9b120
Revises: c4e9a7d2b5f1
Create Date: 2026-12-22 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a3d5f7e9b120"
down_revision: str | Sequence[str] | None = "c4e9a7d2b5f1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("stagelayer", schema=None) as batch_op:
        batch_op.add_column(sa.Column("plays_while_hidden", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("stagelayer", schema=None) as batch_op:
        batch_op.drop_column("plays_while_hidden")
