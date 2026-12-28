"""Scripts get their language version and the settings of new-language scripts (#522)

`script.language_version`: 2 for the current language (every existing script), 3 for the new one (#491). The new
language's settings: `script.permission` (who may run it from chat and call it, a string so that a role fits later,
#505) and `script.may_control_obs`. Old-language scripts keep their permission in the code and ignore both.

Revision ID: b5e1c7a3d9f2
Revises: a7d3e5f9c214
Create Date: 2026-12-27 23:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b5e1c7a3d9f2"
down_revision: str | Sequence[str] | None = "a7d3e5f9c214"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("script", schema=None) as batch_op:
        batch_op.add_column(sa.Column("language_version", sa.Integer(), server_default=sa.text("2"), nullable=False))
        batch_op.add_column(sa.Column("permission", sa.String(), server_default=sa.text("'viewer'"), nullable=False))
        batch_op.add_column(sa.Column("may_control_obs", sa.Boolean(), server_default=sa.text("0"), nullable=False))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("script", schema=None) as batch_op:
        batch_op.drop_column("may_control_obs")
        batch_op.drop_column("permission")
        batch_op.drop_column("language_version")
