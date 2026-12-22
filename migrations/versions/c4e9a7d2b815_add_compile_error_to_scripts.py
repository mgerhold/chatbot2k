"""Add the compile error of scripts: why a script is disabled after compiling its source code again at startup failed
(language versions, #329)

Revision ID: c4e9a7d2b815
Revises: 7c2e9a4d1f05
Create Date: 2026-12-21 23:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c4e9a7d2b815"
down_revision: str | Sequence[str] | None = "7c2e9a4d1f05"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("script", schema=None) as batch_op:
        batch_op.add_column(sa.Column("compile_error", sa.String(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("script", schema=None) as batch_op:
        batch_op.drop_column("compile_error")
