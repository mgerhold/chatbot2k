"""Delete the alerts made with the alert editor, with their generated scripts and templates (#683): the alert document
changes to the new timing model (schema version 2: start rules, repeat counts, audio items, the hold "until the last
timed item ends"). Decided on #683 (2027-01-01): there is only one draft, which is rebuilt by hand, so nothing is
converted.

Revision ID: f2b4d6a8c0e1
Revises: e1a9c3f7b5d2
Create Date: 2027-01-02 10:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f2b4d6a8c0e1"
down_revision: str | Sequence[str] | None = "e1a9c3f7b5d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_GENERATED_SCRIPTS = "SELECT name FROM script WHERE managed_by_alert_id IS NOT NULL"


def upgrade() -> None:
    """Upgrade schema."""
    # SQLite doesn't enforce the foreign keys here, so the rows that belong to the scripts go first.
    for table in ("scriptstore", "userstorevalue", "scripttrigger"):
        op.execute(f"DELETE FROM {table} WHERE script_name IN ({_GENERATED_SCRIPTS})")  # noqa: S608
    op.execute("UPDATE stage_alert SET script_name = NULL")
    op.execute("DELETE FROM script WHERE managed_by_alert_id IS NOT NULL")
    op.execute("DELETE FROM stage_template WHERE managed_by_alert_id IS NOT NULL")
    op.execute("DELETE FROM stage_alert_revision")
    op.execute("DELETE FROM stage_alert")


def downgrade() -> None:
    """Downgrade schema: the deleted alerts can't come back."""
