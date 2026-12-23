"""Add the time of the replay to event script runs: runs started by the Replay button of the Event Log are marked with
it (#418)

Revision ID: a3f9d2c7e418
Revises: e8b2c4d6f013
Create Date: 2026-12-23 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a3f9d2c7e418"
down_revision: str | Sequence[str] | None = "e8b2c4d6f013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("twitcheventscriptrun", schema=None) as batch_op:
        batch_op.add_column(sa.Column("replayed_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("twitcheventscriptrun", schema=None) as batch_op:
        batch_op.drop_column("replayed_at")
