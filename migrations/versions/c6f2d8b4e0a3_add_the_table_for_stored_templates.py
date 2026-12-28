"""Add the table for stored templates (#578): templates the broadcaster makes (for the alert editor, #349), next to the
built-in ones in code. Additive: nothing existing changes.

Revision ID: c6f2d8b4e0a3
Revises: b5e1c7a3d9f2
Create Date: 2026-12-27 23:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c6f2d8b4e0a3"
down_revision: str | Sequence[str] | None = "b5e1c7a3d9f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "stage_template",
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("data", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("name"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("stage_template")
