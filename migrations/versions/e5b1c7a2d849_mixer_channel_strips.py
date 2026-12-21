"""Mixer channel strips (#392): input gain and solo per channel; the limiter gets a bypass and an output gain

The limiter's input gain moves to the channel's input gain (only where the limiter was on: off, it didn't change the
sound; the master has no input gain, so its limiter input gain is dropped). `is_enabled` becomes `is_bypassed`.

Revision ID: e5b1c7a2d849
Revises: c3f8a1d6e924
Create Date: 2026-12-21 18:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e5b1c7a2d849"
down_revision: str | Sequence[str] | None = "c3f8a1d6e924"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("mixerchannelsetting") as batch_op:
        batch_op.add_column(sa.Column("input_gain_db", sa.Float(), nullable=False, server_default="0"))
        batch_op.add_column(sa.Column("is_soloed", sa.Boolean(), nullable=False, server_default=sa.false()))

    connection = op.get_bind()
    moved = connection.execute(
        sa.text(
            """SELECT channel, input_gain_db FROM limitersetting
            WHERE is_enabled AND input_gain_db != 0 AND channel != 'master'"""
        )
    ).fetchall()
    for channel, input_gain_db in moved:
        connection.execute(
            sa.text("INSERT OR IGNORE INTO mixerchannelsetting (channel, volume, is_muted) VALUES (:channel, 1.0, 0)"),
            {"channel": channel},
        )
        connection.execute(
            sa.text("UPDATE mixerchannelsetting SET input_gain_db = :gain WHERE channel = :channel"),
            {"channel": channel, "gain": input_gain_db},
        )

    with op.batch_alter_table("limitersetting") as batch_op:
        batch_op.add_column(sa.Column("is_bypassed", sa.Boolean(), nullable=False, server_default=sa.true()))
        batch_op.add_column(sa.Column("output_gain_db", sa.Float(), nullable=False, server_default="0"))
    connection.execute(sa.text("UPDATE limitersetting SET is_bypassed = NOT is_enabled"))
    with op.batch_alter_table("limitersetting") as batch_op:
        batch_op.drop_column("is_enabled")
        batch_op.drop_column("input_gain_db")


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("limitersetting") as batch_op:
        batch_op.add_column(sa.Column("is_enabled", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch_op.add_column(sa.Column("input_gain_db", sa.Float(), nullable=False, server_default="0"))
    connection = op.get_bind()
    connection.execute(sa.text("UPDATE limitersetting SET is_enabled = NOT is_bypassed"))
    # The old limiter input gain was 0–12 dB, and only worked while the limiter was on.
    connection.execute(
        sa.text(
            """UPDATE limitersetting SET input_gain_db = MIN(12, MAX(0, (SELECT input_gain_db FROM mixerchannelsetting
            WHERE mixerchannelsetting.channel = limitersetting.channel)))
            WHERE is_enabled AND channel IN (SELECT channel FROM mixerchannelsetting)"""
        )
    )
    with op.batch_alter_table("limitersetting") as batch_op:
        batch_op.drop_column("is_bypassed")
        batch_op.drop_column("output_gain_db")

    # The old fader stopped at 0 dB.
    connection.execute(sa.text("UPDATE mixerchannelsetting SET volume = MIN(volume, 1.0)"))
    with op.batch_alter_table("mixerchannelsetting") as batch_op:
        batch_op.drop_column("input_gain_db")
        batch_op.drop_column("is_soloed")
