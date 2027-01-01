"""Store how long an asset plays (#683): `stageasset.length_ms` (a sound's or video's length, one loop of a GIF) and
`stageasset.length_measured`. Existing assets start unmeasured; the bot measures them once at startup
(`chatbot2k.stage.asset_lengths.measure_unmeasured_assets`).

Revision ID: e1a9c3f7b5d2
Revises: d8f2b6e0a4c7
Create Date: 2027-01-01 23:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e1a9c3f7b5d2"
down_revision: str | Sequence[str] | None = "d8f2b6e0a4c7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("stageasset") as batch_op:
        batch_op.add_column(sa.Column("length_ms", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("length_measured", sa.Boolean(), nullable=False, server_default=sa.text("0")))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("stageasset") as batch_op:
        batch_op.drop_column("length_measured")
        batch_op.drop_column("length_ms")
