"""Add lanes and run modes of scripts (#342): the lane and run mode of each script, and the limits of the lanes

Revision ID: f4c1d8a7b302
Revises: e3a7c5d9b281
Create Date: 2026-12-24 20:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f4c1d8a7b302"
down_revision: str | Sequence[str] | None = "e3a7c5d9b281"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    # Existing scripts run in parallel, as before.
    with op.batch_alter_table("script", schema=None) as batch_op:
        batch_op.add_column(sa.Column("run_mode", sa.String(), nullable=False, server_default="parallel"))
        batch_op.add_column(sa.Column("lane", sa.String(), nullable=True))
    op.create_table(
        "lanelimits",
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("max_waiting_runs", sa.Integer(), nullable=False),
        sa.Column("max_age_seconds", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("name"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("lanelimits")
    with op.batch_alter_table("script", schema=None) as batch_op:
        batch_op.drop_column("lane")
        batch_op.drop_column("run_mode")
