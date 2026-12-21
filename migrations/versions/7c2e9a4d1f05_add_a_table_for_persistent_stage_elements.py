"""Add a table for the elements on the overlay that scripts made persistent (#347)

Revision ID: 7c2e9a4d1f05
Revises: 60479d9c4c68
Create Date: 2026-12-21 23:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "7c2e9a4d1f05"
down_revision: str | Sequence[str] | None = "60479d9c4c68"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "stageelement",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("data", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_stageelement")),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("stageelement")
