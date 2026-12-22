"""Add the script editor view to user profiles: the tab ("blocks" or "code") the script editors open with (#436)

Revision ID: d4e7a1b9c352
Revises: c6a8e0f2b347
Create Date: 2026-12-22 20:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d4e7a1b9c352"
down_revision: str | Sequence[str] | None = "c6a8e0f2b347"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("userprofile", schema=None) as batch_op:
        batch_op.add_column(sa.Column("script_editor_view", sa.String(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("userprofile", schema=None) as batch_op:
        batch_op.drop_column("script_editor_view")
