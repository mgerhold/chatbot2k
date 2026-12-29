"""Drop what only the old scripting language used (#531, v3 PR 25): `script.script_json` (its compiled AST) and
`scriptstore.store_json` (its store definition). The new language keeps no compiled form in the database, and a store's
type is in `scriptstore.value_json`.

The downgrade adds both columns back, empty. The switch-over's downgrade (`c7e1a5d9b3f2`) then restores the old scripts;
the old engine compiled scripts with an empty `script_json` again at startup.

Revision ID: d8f2b6e0a4c7
Revises: c7e1a5d9b3f2
Create Date: 2026-12-29 22:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d8f2b6e0a4c7"
down_revision: str | Sequence[str] | None = "c7e1a5d9b3f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("scriptstore") as batch_op:
        batch_op.drop_column("store_json")
    with op.batch_alter_table("script") as batch_op:
        batch_op.drop_column("script_json")


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("script") as batch_op:
        batch_op.add_column(sa.Column("script_json", sa.String(), nullable=False, server_default=""))
    with op.batch_alter_table("scriptstore") as batch_op:
        batch_op.add_column(sa.Column("store_json", sa.String(), nullable=False, server_default=""))
