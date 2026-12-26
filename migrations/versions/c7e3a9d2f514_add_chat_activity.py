"""Add the chat activity (#366): the Twitch streams with their number of chat messages (anonymous, kept for good), and
the messages per viewer and stream (kept for 30 days)

Revision ID: c7e3a9d2f514
Revises: f2a6c8e1d4b9
Create Date: 2026-12-26 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c7e3a9d2f514"
down_revision: str | Sequence[str] | None = "f2a6c8e1d4b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "twitchstream",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("twitch_stream_id", sa.String(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("ended_at", sa.DateTime(), nullable=True),
        sa.Column("message_count", sa.Integer(), nullable=False),
        sa.Column("last_message_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("twitch_stream_id"),
    )
    op.create_index(op.f("ix_twitchstream_started_at"), "twitchstream", ["started_at"], unique=False)
    op.create_table(
        "twitchchattercount",
        sa.Column("stream_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.String(), nullable=False),
        sa.Column("user_login", sa.String(), nullable=False),
        sa.Column("user_display_name", sa.String(), nullable=False),
        sa.Column("message_count", sa.Integer(), nullable=False),
        sa.Column("last_message_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["stream_id"], ["twitchstream.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("stream_id", "user_id"),
    )
    op.create_index(op.f("ix_twitchchattercount_user_id"), "twitchchattercount", ["user_id"], unique=False)
    op.create_index(
        op.f("ix_twitchchattercount_last_message_at"), "twitchchattercount", ["last_message_at"], unique=False
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f("ix_twitchchattercount_last_message_at"), table_name="twitchchattercount")
    op.drop_index(op.f("ix_twitchchattercount_user_id"), table_name="twitchchattercount")
    op.drop_table("twitchchattercount")
    op.drop_index(op.f("ix_twitchstream_started_at"), table_name="twitchstream")
    op.drop_table("twitchstream")
