"""Mark the scripts an alert's code generation wrote (#609, #349): `script.managed_by_alert_id`. Such a script is
read-only in the editors; publishing the alert writes it. Additive: every existing script stays as it was (`NULL`).

Revision ID: b4f8d2a6c0e3
Revises: a3e7c1f5b9d2
Create Date: 2026-12-28 20:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b4f8d2a6c0e3"
down_revision: str | Sequence[str] | None = "a3e7c1f5b9d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("script") as batch_op:
        batch_op.add_column(sa.Column("managed_by_alert_id", sa.String(), nullable=True))
        batch_op.create_foreign_key(
            "fk_script_managed_by_alert_id_stage_alert",
            "stage_alert",
            ["managed_by_alert_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    """Downgrade schema (generated scripts stay as ordinary scripts)."""
    with op.batch_alter_table("script") as batch_op:
        batch_op.drop_constraint("fk_script_managed_by_alert_id_stage_alert", type_="foreignkey")
        batch_op.drop_column("managed_by_alert_id")
