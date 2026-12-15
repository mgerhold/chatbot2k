"""Add tables for Discord logins and linked accounts

Revision ID: dee09c592730
Revises: d73c2273194f
Create Date: 2026-12-15 23:10:26.283958

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "dee09c592730"
down_revision: str | Sequence[str] | None = "d73c2273194f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "accountlink",
        sa.Column("twitch_user_id", sa.String(), nullable=False),
        sa.Column("twitch_login", sa.String(), nullable=False),
        sa.Column("twitch_display_name", sa.String(), nullable=False),
        sa.Column("discord_user_id", sa.String(), nullable=False),
        sa.Column("discord_username", sa.String(), nullable=False),
        sa.Column("discord_display_name", sa.String(), nullable=False),
        sa.Column("linked_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("twitch_user_id", name=op.f("pk_accountlink")),
    )
    op.create_index(op.f("ix_accountlink_discord_user_id"), "accountlink", ["discord_user_id"], unique=True)
    op.create_table(
        "discordlogin",
        sa.Column("discord_user_id", sa.String(), nullable=False),
        sa.Column("username", sa.String(), nullable=False),
        sa.Column("display_name", sa.String(), nullable=False),
        sa.Column("logged_in_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("discord_user_id", name=op.f("pk_discordlogin")),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("discordlogin")
    op.drop_index(op.f("ix_accountlink_discord_user_id"), table_name="accountlink")
    op.drop_table("accountlink")
