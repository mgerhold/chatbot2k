"""Mixer effect chains (#398): each strip has a free list of effects instead of one limiter

Every saved limiter becomes the only entry of its strip's chain (ID 1), with its settings. Strips without a saved
limiter have no row and get the default chain (one bypassed limiter), as before. The downgrade keeps the first limiter
of each chain and drops the other effects.

Revision ID: f2c7a9d4b816
Revises: b8e2f4a6c1d3
Create Date: 2026-12-27 20:00:00.000000

"""

import json
from collections.abc import Sequence
from typing import Any
from typing import cast

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f2c7a9d4b816"
down_revision: str | Sequence[str] | None = "b8e2f4a6c1d3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "mixereffectchain",
        sa.Column("channel", sa.String(), nullable=False),
        sa.Column("effects_json", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("channel"),
    )
    connection = op.get_bind()
    limiters = connection.execute(
        sa.text("SELECT channel, is_bypassed, ceiling_db, output_gain_db, release_ms, lookahead_ms FROM limitersetting")
    ).fetchall()
    for channel, is_bypassed, ceiling_db, output_gain_db, release_ms, lookahead_ms in limiters:
        effects = [
            {
                "id": 1,
                "is_bypassed": bool(is_bypassed),
                "type": "limiter",
                "ceiling_db": ceiling_db,
                "output_gain_db": output_gain_db,
                "release_ms": release_ms,
                "lookahead_ms": lookahead_ms,
            }
        ]
        connection.execute(
            sa.text("INSERT INTO mixereffectchain (channel, effects_json) VALUES (:channel, :effects)"),
            {"channel": channel, "effects": json.dumps(effects)},
        )
    op.drop_table("limitersetting")


def downgrade() -> None:
    """Downgrade schema."""
    op.create_table(
        "limitersetting",
        sa.Column("channel", sa.String(), nullable=False),
        sa.Column("ceiling_db", sa.Float(), nullable=False),
        sa.Column("release_ms", sa.Float(), nullable=False),
        sa.Column("lookahead_ms", sa.Float(), nullable=False),
        sa.Column("is_bypassed", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("output_gain_db", sa.Float(), nullable=False, server_default="0"),
        sa.PrimaryKeyConstraint("channel"),
    )
    connection = op.get_bind()
    chains = connection.execute(sa.text("SELECT channel, effects_json FROM mixereffectchain")).fetchall()
    for channel, effects_json in chains:
        try:
            effects: object = json.loads(effects_json)
        except ValueError:
            continue
        limiter: dict[str, Any] | None = None
        for effect in effects if isinstance(effects, list) else []:  # pyright: ignore[reportUnknownVariableType]
            if isinstance(effect, dict) and effect.get("type") == "limiter":  # pyright: ignore[reportUnknownMemberType]
                limiter = cast(dict[str, Any], effect)
                break
        if limiter is None:
            # (Without a row, the old version has a bypassed limiter, like a strip without one.)
            continue
        connection.execute(
            sa.text(
                """INSERT INTO limitersetting
                (channel, ceiling_db, release_ms, lookahead_ms, is_bypassed, output_gain_db)
                VALUES (:channel, :ceiling_db, :release_ms, :lookahead_ms, :is_bypassed, :output_gain_db)"""
            ),
            {
                "channel": channel,
                "ceiling_db": limiter.get("ceiling_db", -1.0),
                "release_ms": limiter.get("release_ms", 100.0),
                "lookahead_ms": limiter.get("lookahead_ms", 5.0),
                "is_bypassed": bool(limiter.get("is_bypassed", True)),
                "output_gain_db": limiter.get("output_gain_db", 0.0),
            },
        )
    op.drop_table("mixereffectchain")
