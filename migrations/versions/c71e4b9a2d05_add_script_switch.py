"""Scripts can be switched off (#431): `script.is_switched_off`, and `rewardtrigger.is_paused_while_off` for the
rewards the bot paused on Twitch because their script was switched off

Revision ID: c71e4b9a2d05
Revises: a3f9d2c7e418
Create Date: 2026-12-23 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c71e4b9a2d05"
down_revision: str | Sequence[str] | None = "a3f9d2c7e418"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("script", schema=None) as batch_op:
        batch_op.add_column(sa.Column("is_switched_off", sa.Boolean(), server_default=sa.text("0"), nullable=False))
    with op.batch_alter_table("rewardtrigger", schema=None) as batch_op:
        batch_op.add_column(sa.Column("is_paused_while_off", sa.Boolean(), server_default=sa.text("0"), nullable=False))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("rewardtrigger", schema=None) as batch_op:
        batch_op.drop_column("is_paused_while_off")
    with op.batch_alter_table("script", schema=None) as batch_op:
        batch_op.drop_column("is_switched_off")
