"""Add a table for the runs of event scripts (#340): what each script printed for a Twitch event of the event log, or
why it failed

Revision ID: b8d3f6a1e2c7
Revises: e5b1c7a2d849
Create Date: 2026-12-21 20:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b8d3f6a1e2c7"
down_revision: str | Sequence[str] | None = "e5b1c7a2d849"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "twitcheventscriptrun",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("message_id", sa.String(), nullable=False),
        sa.Column("script_name", sa.String(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("output", sa.String(), nullable=True),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("error_line", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["twitcheventrecord.message_id"],
            name=op.f("fk_twitcheventscriptrun_message_id_twitcheventrecord"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_twitcheventscriptrun")),
    )
    op.create_index(op.f("ix_twitcheventscriptrun_message_id"), "twitcheventscriptrun", ["message_id"], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f("ix_twitcheventscriptrun_message_id"), table_name="twitcheventscriptrun")
    op.drop_table("twitcheventscriptrun")
