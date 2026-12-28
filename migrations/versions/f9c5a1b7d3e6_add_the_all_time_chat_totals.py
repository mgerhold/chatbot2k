"""Add the all-time chat totals (#593): per viewer, the chat messages of all streams and the number of streams they
chatted in (deleted 12 months after the viewer's last message). Additive: nothing existing changes.

Revision ID: f9c5a1b7d3e6
Revises: e8b4f0a6c2d5
Create Date: 2026-12-28 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f9c5a1b7d3e6"
down_revision: str | Sequence[str] | None = "e8b4f0a6c2d5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "chattertotal",
        sa.Column("platform", sa.String(), nullable=False),
        sa.Column("user_id", sa.String(), nullable=False),
        sa.Column("user_login", sa.String(), nullable=False),
        sa.Column("user_display_name", sa.String(), nullable=False),
        sa.Column("message_count", sa.Integer(), nullable=False),
        sa.Column("stream_count", sa.Integer(), nullable=False),
        sa.Column("first_message_at", sa.DateTime(), nullable=False),
        sa.Column("last_message_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("platform", "user_id"),
    )
    op.create_index(op.f("ix_chattertotal_last_message_at"), "chattertotal", ["last_message_at"], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f("ix_chattertotal_last_message_at"), table_name="chattertotal")
    op.drop_table("chattertotal")
