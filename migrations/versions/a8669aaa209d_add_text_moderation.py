"""Add text moderation: terms, checks of the viewer's text per reward, moderator reviews of redemptions, and the
translation of the chat message that asks a moderator

Revision ID: a8669aaa209d
Revises: 616be7f0211c
Create Date: 2026-12-20 16:26:42.434349

"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a8669aaa209d"
down_revision: str | Sequence[str] | None = "616be7f0211c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TRANSLATIONS: Final = {
    "REWARD_REDEMPTION_HELD": "@{broadcaster} A “{reward}” redemption by {user} is waiting for a moderator: {url}",
}


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "moderationterm",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("term", sa.String(), nullable=False),
        sa.Column("match", sa.String(), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("language", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_moderationterm")),
        sa.UniqueConstraint("term", name=op.f("uq_moderationterm_term")),
    )
    op.add_column("rewardredemption", sa.Column("review_text", sa.String(), nullable=True))
    op.add_column("rewardredemption", sa.Column("review_reason", sa.String(), nullable=True))
    op.add_column("rewardredemption", sa.Column("review_deadline", sa.DateTime(), nullable=True))
    op.add_column("rewardredemption", sa.Column("review_decision", sa.String(), nullable=True))
    op.add_column(
        "rewardredemption",
        sa.Column("is_review_by_script", sa.Boolean(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column("rewardscript", sa.Column("max_input_length", sa.Integer(), nullable=True))
    op.add_column("rewardscript", sa.Column("check_terms", sa.Boolean(), server_default=sa.text("1"), nullable=False))
    op.add_column("rewardscript", sa.Column("remove_links", sa.Boolean(), server_default=sa.text("1"), nullable=False))
    op.add_column("rewardscript", sa.Column("remove_noise", sa.Boolean(), server_default=sa.text("1"), nullable=False))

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
    with op.batch_alter_table("rewardscript") as batch_op:
        batch_op.drop_column("remove_noise")
        batch_op.drop_column("remove_links")
        batch_op.drop_column("check_terms")
        batch_op.drop_column("max_input_length")
    with op.batch_alter_table("rewardredemption") as batch_op:
        batch_op.drop_column("is_review_by_script")
        batch_op.drop_column("review_decision")
        batch_op.drop_column("review_deadline")
        batch_op.drop_column("review_reason")
        batch_op.drop_column("review_text")
    op.drop_table("moderationterm")
