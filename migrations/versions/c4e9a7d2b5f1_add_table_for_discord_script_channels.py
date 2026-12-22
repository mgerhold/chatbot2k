"""Add a table for the Discord channels that scripts post to with 'discord_send' (#367), by name

Revision ID: c4e9a7d2b5f1
Revises: c4e9a7d2b815
Create Date: 2026-12-21 22:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c4e9a7d2b5f1"
down_revision: str | Sequence[str] | None = "c4e9a7d2b815"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "discordscriptchannel",
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("discord_channel_id", sa.BigInteger(), nullable=False),
        sa.Column("discord_channel_name", sa.String(), nullable=False),
        sa.Column("allow_pings", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.PrimaryKeyConstraint("name", name=op.f("pk_discordscriptchannel")),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("discordscriptchannel")
