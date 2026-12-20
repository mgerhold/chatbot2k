"""Mark the moderation terms imported from the channel's blocked terms on Twitch (#314)

Revision ID: a4d9e2c6b813
Revises: e7b4c2d81f05
Create Date: 2026-12-20 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a4d9e2c6b813"
down_revision: str | Sequence[str] | None = "e7b4c2d81f05"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "moderationterm",
        sa.Column("is_from_twitch", sa.Boolean(), nullable=False, server_default=sa.text("0")),
    )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("moderationterm") as batch_op:
        batch_op.drop_column("is_from_twitch")
