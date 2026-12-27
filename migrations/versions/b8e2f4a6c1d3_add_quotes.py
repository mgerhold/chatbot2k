"""Add quotes (#282): anyone in chat can be quoted, and moderators approve the quotes

Revision ID: b8e2f4a6c1d3
Revises: e4b8c2d6f0a1
Create Date: 2026-12-27 18:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b8e2f4a6c1d3"
down_revision: str | Sequence[str] | None = "e4b8c2d6f0a1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "quote",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("chat_platform", sa.String(), nullable=False),
        sa.Column("quoted_platform", sa.String(), nullable=False),
        sa.Column("quoted_user_id", sa.String(), nullable=True),
        sa.Column("quoted_login", sa.String(), nullable=False),
        sa.Column("quoted_display_name", sa.String(), nullable=False),
        sa.Column("creator_platform", sa.String(), nullable=True),
        sa.Column("creator_user_id", sa.String(), nullable=True),
        sa.Column("creator_login", sa.String(), nullable=True),
        sa.Column("creator_display_name", sa.String(), nullable=True),
        sa.Column("original_text", sa.String(), nullable=False),
        sa.Column("edited_text", sa.String(), nullable=True),
        sa.Column("message_id", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("stream_offset_seconds", sa.Integer(), nullable=True),
        sa.Column("stream_title", sa.String(), nullable=True),
        sa.Column("stream_game", sa.String(), nullable=True),
        sa.Column("stream_tags", sa.String(), nullable=True),
        sa.Column("decided_by", sa.String(), nullable=True),
        sa.Column("decided_at", sa.DateTime(), nullable=True),
        sa.Column("is_hidden_while_banned", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_quote")),
        # IDs of deleted quotes are never used again.
        sqlite_autoincrement=True,
    )
    with op.batch_alter_table("quote", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_quote_status"), ["status"], unique=False)
        batch_op.create_index(batch_op.f("ix_quote_quoted_user_id"), ["quoted_user_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_quote_creator_user_id"), ["creator_user_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_quote_message_id"), ["message_id"], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("quote", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_quote_message_id"))
        batch_op.drop_index(batch_op.f("ix_quote_creator_user_id"))
        batch_op.drop_index(batch_op.f("ix_quote_quoted_user_id"))
        batch_op.drop_index(batch_op.f("ix_quote_status"))
    op.drop_table("quote")
