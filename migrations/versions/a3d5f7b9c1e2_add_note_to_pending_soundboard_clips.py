"""Add the uploader's note to pending soundboard clips (#125)

Revision ID: a3d5f7b9c1e2
Revises: c7e3a9d2f514
Create Date: 2026-12-27 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a3d5f7b9c1e2"
down_revision: str | Sequence[str] | None = "c7e3a9d2f514"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("pendingsoundboardclip", schema=None) as batch_op:
        batch_op.add_column(sa.Column("note", sa.String(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("pendingsoundboardclip", schema=None) as batch_op:
        batch_op.drop_column("note")
