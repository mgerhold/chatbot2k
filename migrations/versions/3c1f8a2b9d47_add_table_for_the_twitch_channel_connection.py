"""Add table for the Twitch channel connection

Revision ID: 3c1f8a2b9d47
Revises: dee09c592730
Create Date: 2026-12-16 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "3c1f8a2b9d47"
down_revision: str | Sequence[str] | None = "dee09c592730"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "twitchchannelconnection",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("twitch_user_id", sa.String(), nullable=False),
        sa.Column("twitch_login", sa.String(), nullable=False),
        sa.Column("access_token", sa.String(), nullable=False),
        sa.Column("refresh_token", sa.String(), nullable=False),
        sa.Column("scopes", sa.String(), nullable=False),
        sa.Column("connected_at", sa.DateTime(), nullable=False),
        sa.Column("last_validated_at", sa.DateTime(), nullable=False),
        sa.Column("last_refreshed_at", sa.DateTime(), nullable=True),
        sa.Column("error", sa.String(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_twitchchannelconnection")),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("twitchchannelconnection")
