"""Add tables for reward scripts

Revision ID: 7b2e4d9a1c05
Revises: 3c1f8a2b9d47
Create Date: 2026-12-20 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "7b2e4d9a1c05"
down_revision: str | Sequence[str] | None = "3c1f8a2b9d47"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "rewardscript",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("cost", sa.Integer(), nullable=False),
        sa.Column("prompt", sa.String(), nullable=False),
        sa.Column("background_color", sa.String(), nullable=False),
        sa.Column("is_user_input_required", sa.Boolean(), nullable=False),
        sa.Column("global_cooldown_seconds", sa.Integer(), nullable=True),
        sa.Column("max_per_stream", sa.Integer(), nullable=True),
        sa.Column("max_per_user_per_stream", sa.Integer(), nullable=True),
        sa.Column("is_enabled", sa.Boolean(), nullable=False),
        sa.Column("is_paused", sa.Boolean(), nullable=False),
        sa.Column("source_code", sa.String(), nullable=False),
        sa.Column("script_json", sa.String(), nullable=False),
        sa.Column("twitch_reward_id", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_rewardscript")),
    )
    op.create_table(
        "rewardscriptstore",
        sa.Column("reward_script_id", sa.String(), nullable=False),
        sa.Column("store_name", sa.String(), nullable=False),
        sa.Column("store_json", sa.String(), nullable=False),
        sa.Column("value_json", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(
            ["reward_script_id"],
            ["rewardscript.id"],
            name=op.f("fk_rewardscriptstore_reward_script_id_rewardscript"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("reward_script_id", "store_name", name=op.f("pk_rewardscriptstore")),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("rewardscriptstore")
    op.drop_table("rewardscript")
