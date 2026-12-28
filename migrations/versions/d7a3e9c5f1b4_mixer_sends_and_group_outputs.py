"""Add the mixer's sends and group outputs (#398, ducking): the sends of each layer's strip (JSON, none at first) and
where each group goes ("master" at first). Existing setups sound the same: no sends, every group into the master.

Revision ID: d7a3e9c5f1b4
Revises: c6f2d8b4e0a3
Create Date: 2026-12-28 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d7a3e9c5f1b4"
down_revision: str | Sequence[str] | None = "c6f2d8b4e0a3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("stagelayer") as batch_op:
        batch_op.add_column(sa.Column("sends_json", sa.Text(), nullable=False, server_default=sa.text("'[]'")))
    with op.batch_alter_table("mixergroup") as batch_op:
        batch_op.add_column(sa.Column("output", sa.String(), nullable=False, server_default=sa.text("'master'")))


def downgrade() -> None:
    """Downgrade schema (the sends and side-chain routings are lost; every group goes into the master again)."""
    with op.batch_alter_table("mixergroup") as batch_op:
        batch_op.drop_column("output")
    with op.batch_alter_table("stagelayer") as batch_op:
        batch_op.drop_column("sends_json")
