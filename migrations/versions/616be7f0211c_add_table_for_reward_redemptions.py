"""Add table for reward redemptions, and the translation of the refund message

Revision ID: 616be7f0211c
Revises: 7b2e4d9a1c05
Create Date: 2026-12-20 12:28:52.200797

"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "616be7f0211c"
down_revision: str | Sequence[str] | None = "7b2e4d9a1c05"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TRANSLATIONS: Final = {
    "REWARD_REDEMPTION_REFUNDED": "@{user} Your “{reward}” redemption was refunded: {reason}",
}


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "rewardredemption",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("twitch_reward_id", sa.String(), nullable=False),
        sa.Column("reward_script_id", sa.String(), nullable=True),
        sa.Column("reward_title", sa.String(), nullable=False),
        sa.Column("cost", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.String(), nullable=False),
        sa.Column("user_login", sa.String(), nullable=False),
        sa.Column("user_display_name", sa.String(), nullable=False),
        sa.Column("user_input", sa.String(), nullable=False),
        sa.Column("redeemed_at", sa.DateTime(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("reason", sa.String(), nullable=True),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_rewardredemption")),
    )
    op.create_index(op.f("ix_rewardredemption_redeemed_at"), "rewardredemption", ["redeemed_at"], unique=False)
    op.create_index(op.f("ix_rewardredemption_user_id"), "rewardredemption", ["user_id"], unique=False)

    # Only insert translations that don't exist yet.
    connection = op.get_bind()
    translation_table = sa.table("translation", sa.column("key", sa.String()), sa.column("value", sa.String()))
    for key, value in _TRANSLATIONS.items():
        result = connection.execute(sa.text("SELECT COUNT(*) FROM translation WHERE key = :key"), {"key": key})
        if result.scalar() == 0:
            op.execute(translation_table.insert().values(key=key, value=value))


def downgrade() -> None:
    """Downgrade schema."""
    connection = op.get_bind()
    for key in _TRANSLATIONS:
        connection.execute(sa.text("DELETE FROM translation WHERE key = :key"), {"key": key})
    op.drop_index(op.f("ix_rewardredemption_user_id"), table_name="rewardredemption")
    op.drop_index(op.f("ix_rewardredemption_redeemed_at"), table_name="rewardredemption")
    op.drop_table("rewardredemption")
