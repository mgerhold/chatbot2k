"""Add the TTS switch (#304): which rewards the bot paused while TTS is off, and the answers to the `!tts` command

Revision ID: c3f1d2a9b7e4
Revises: a8669aaa209d
Create Date: 2026-12-20 21:10:00.000000

"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c3f1d2a9b7e4"
down_revision: str | Sequence[str] | None = "a8669aaa209d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TRANSLATIONS: Final = {
    "TTS_SKIPPED": "Skipped the text that was being read out.",
    "TTS_NOTHING_TO_SKIP": "No text is being read out right now.",
    "TTS_DISABLED": "TTS is off: the TTS rewards are paused, and texts that were waiting are refunded.",
    "TTS_ENABLED": "TTS is on again.",
    "TTS_REWARDS_NOT_UPDATED": "Twitch didn't update these rewards: {rewards} ({error})",
}


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "rewardscript", sa.Column("is_paused_for_tts", sa.Boolean(), server_default=sa.text("0"), nullable=False)
    )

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
        batch_op.drop_column("is_paused_for_tts")
