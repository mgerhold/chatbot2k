"""Add the table for the values of per-user stores of new-language scripts (#521)

One row per user and store (`store points: per User Int = 0;`, #491). Additive: nothing existing changes.

Revision ID: a7d3e5f9c214
Revises: f2c7a9d4b816
Create Date: 2026-12-27 22:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a7d3e5f9c214"
down_revision: str | Sequence[str] | None = "f2c7a9d4b816"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "userstorevalue",
        sa.Column("script_name", sa.String(), nullable=False),
        sa.Column("store_name", sa.String(), nullable=False),
        sa.Column("platform", sa.String(), nullable=False),
        sa.Column("user_id", sa.String(), nullable=False),
        sa.Column("login", sa.String(), nullable=False),
        sa.Column("display_name", sa.String(), nullable=False),
        sa.Column("value_json", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(["script_name"], ["script.name"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("script_name", "store_name", "platform", "user_id"),
    )
    op.create_index("ix_userstorevalue_platform_user_id", "userstorevalue", ["platform", "user_id"], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_userstorevalue_platform_user_id", table_name="userstorevalue")
    op.drop_table("userstorevalue")
