"""Add the event log (#339): the Twitch events of the channel (kept for 30 days), and their anonymous daily statistics
(kept for good)

Revision ID: a4d7e2c9f310
Revises: 5d2c8e1f7a93
Create Date: 2026-12-21 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a4d7e2c9f310"
down_revision: str | Sequence[str] | None = "5d2c8e1f7a93"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "twitcheventrecord",
        sa.Column("message_id", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(), nullable=False),
        sa.Column("user_id", sa.String(), nullable=True),
        sa.Column("user_login", sa.String(), nullable=True),
        sa.Column("user_display_name", sa.String(), nullable=True),
        sa.Column("tier", sa.Integer(), nullable=True),
        sa.Column("months", sa.Integer(), nullable=True),
        sa.Column("gift_total", sa.Integer(), nullable=True),
        sa.Column("bits", sa.Integer(), nullable=True),
        sa.Column("viewers", sa.Integer(), nullable=True),
        sa.Column("level", sa.Integer(), nullable=True),
        sa.Column("user_message", sa.String(), nullable=True),
        sa.Column("raw_payload", sa.String(), nullable=False),
        sa.Column("outcome", sa.String(), nullable=True),
        sa.PrimaryKeyConstraint("message_id"),
    )
    op.create_index(op.f("ix_twitcheventrecord_kind"), "twitcheventrecord", ["kind"], unique=False)
    op.create_index(op.f("ix_twitcheventrecord_occurred_at"), "twitcheventrecord", ["occurred_at"], unique=False)
    op.create_index(op.f("ix_twitcheventrecord_user_id"), "twitcheventrecord", ["user_id"], unique=False)
    op.create_table(
        "twitcheventdailystatistic",
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("count", sa.Integer(), nullable=False),
        sa.Column("bits", sa.Integer(), nullable=False),
        sa.Column("gift_subs", sa.Integer(), nullable=False),
        sa.Column("raid_viewers", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("day", "kind"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("twitcheventdailystatistic")
    op.drop_index(op.f("ix_twitcheventrecord_user_id"), table_name="twitcheventrecord")
    op.drop_index(op.f("ix_twitcheventrecord_occurred_at"), table_name="twitcheventrecord")
    op.drop_index(op.f("ix_twitcheventrecord_kind"), table_name="twitcheventrecord")
    op.drop_table("twitcheventrecord")
