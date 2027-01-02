"""Store a hash of each asset's file (#700): `stageasset.sha256`, compared on every upload so that the same file isn't
stored twice. Existing assets start without one; the bot hashes them once at startup
(`chatbot2k.stage.asset_hashes.hash_unhashed_assets`).

Revision ID: a7d3e9f1c5b2
Revises: f2b4d6a8c0e1
Create Date: 2027-01-02 14:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a7d3e9f1c5b2"
down_revision: str | Sequence[str] | None = "f2b4d6a8c0e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("stageasset") as batch_op:
        batch_op.add_column(sa.Column("sha256", sa.String(), nullable=True))
        batch_op.create_index("ix_stageasset_sha256", ["sha256"], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("stageasset") as batch_op:
        batch_op.drop_index("ix_stageasset_sha256")
        batch_op.drop_column("sha256")
