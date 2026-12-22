"""Audio Mixer: layers as input channels, the kinds routed to layers, groups as buses (#435)

The kind strips (Soundboard, Entrance sounds, TTS, Overlay) go away. Every Stage layer gets a strip (input gain, solo,
icon and the group it feeds; its volume and mute were there already), and groups get a table.

So that nothing sounds different afterwards, every kind strip with settings other than the defaults becomes a layer
strip (the master keeps its settings):

- A kind routed to a layer that no other kind is routed to: its strip's settings move onto that layer. The layer's
  volume came before the kind's input gain and limiter, so it's folded into the layer's input gain, and the kind's fader
  becomes the layer's fader.
- Otherwise (no route, or a layer that other kinds share): a new layer named like the kind, with its icon, gets the
  settings, and the kind is routed to it. Without a route it goes on top, visible; else right above the shared layer,
  with that layer's visibility and mute (and its volume folded into the input gain, as above).

Kinds whose strip was at the defaults keep their route (or go straight to the master, as before). The downgrade drops
the new columns and the group table, but doesn't bring the kind strips back.

Revision ID: b8f2c4d6e013
Revises: a3d5f7e9b120
Create Date: 2026-12-22 15:00:00.000000

"""

import math
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b8f2c4d6e013"
down_revision: str | Sequence[str] | None = "a3d5f7e9b120"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# (kind, name of its layer, icon), in the order the mixer showed the kind strips.
_KINDS = (
    ("soundboard", "Soundboard", "pads"),
    ("entrance_sound", "Entrance sounds", "entrance"),
    ("tts", "TTS", "speaking-head"),
    ("overlay", "Overlay", "layers"),
)
_DEFAULT_LIMITER = {
    "is_bypassed": True,
    "ceiling_db": -1.0,
    "output_gain_db": 0.0,
    "release_ms": 100.0,
    "lookahead_ms": 5.0,
}
_MIN_INPUT_GAIN_DB = -24.0
_MAX_INPUT_GAIN_DB = 24.0


def _is_default_strip(strip: "sa.Row[Any] | None") -> bool:
    return strip is None or (
        strip.input_gain_db == 0.0 and strip.volume == 1.0 and not strip.is_muted and not strip.is_soloed
    )


def _is_default_limiter(limiter: "sa.Row[Any] | None") -> bool:
    return limiter is None or all(
        (bool(getattr(limiter, field)) if field == "is_bypassed" else getattr(limiter, field)) == default
        for field, default in _DEFAULT_LIMITER.items()
    )


def _unique_name(connection: sa.Connection, name: str) -> str:
    taken = {row[0].casefold() for row in connection.execute(sa.text("SELECT name FROM stagelayer"))}
    candidate = name
    number = 2
    while candidate.casefold() in taken:
        candidate = f"{name} {number}"
        number += 1
    return candidate


def _strip_values(strip: "sa.Row[Any] | None", layer: "sa.Row[Any] | None") -> dict[str, Any]:
    """The kind strip's settings on a layer strip: the layer's volume (before the kind's input gain and limiter)
    folded into the input gain, the kind's fader as the fader."""
    input_gain_db = 0.0 if strip is None else float(strip.input_gain_db)
    volume = 1.0 if strip is None else float(strip.volume)
    is_muted = False if strip is None else bool(strip.is_muted)
    is_soloed = False if strip is None else bool(strip.is_soloed)
    if layer is not None:
        is_muted = is_muted or bool(layer.is_muted)
        if layer.volume <= 0.0:
            volume = 0.0
        elif layer.volume != 1.0:
            input_gain_db += 20.0 * math.log10(layer.volume)
    return {
        "input_gain_db": min(_MAX_INPUT_GAIN_DB, max(_MIN_INPUT_GAIN_DB, input_gain_db)),
        "volume": volume,
        "is_muted": is_muted,
        "is_soloed": is_soloed,
    }


def _move_kind_strip(connection: sa.Connection, kind: str, label: str, icon: str) -> None:
    strip = connection.execute(
        sa.text("SELECT * FROM mixerchannelsetting WHERE channel = :kind"), {"kind": kind}
    ).fetchone()
    limiter = connection.execute(
        sa.text("SELECT * FROM limitersetting WHERE channel = :kind"), {"kind": kind}
    ).fetchone()
    connection.execute(sa.text("DELETE FROM mixerchannelsetting WHERE channel = :kind"), {"kind": kind})
    connection.execute(sa.text("DELETE FROM limitersetting WHERE channel = :kind"), {"kind": kind})
    if _is_default_strip(strip) and _is_default_limiter(limiter):
        return

    route = connection.execute(
        sa.text("SELECT layer_id FROM stagesoundroute WHERE sound_kind = :kind"), {"kind": kind}
    ).fetchone()
    layer = (
        None
        if route is None
        else connection.execute(sa.text("SELECT * FROM stagelayer WHERE id = :id"), {"id": route.layer_id}).fetchone()
    )
    shared = layer is not None and (
        connection.execute(
            sa.text("SELECT COUNT(*) FROM stagesoundroute WHERE layer_id = :id"), {"id": layer.id}
        ).scalar_one()
        > 1
    )
    values = _strip_values(strip, layer)

    if layer is not None and not shared:
        layer_id = layer.id
        connection.execute(
            sa.text(
                """UPDATE stagelayer SET input_gain_db = :input_gain_db, volume = :volume, is_muted = :is_muted,
                is_soloed = :is_soloed, icon = :icon WHERE id = :id"""
            ),
            {**values, "icon": icon, "id": layer_id},
        )
    else:
        if layer is None:
            position = connection.execute(
                sa.text("SELECT COALESCE(MAX(position), -1) + 1 FROM stagelayer")
            ).scalar_one()
            is_visible, plays_while_hidden = True, False
        else:
            position = layer.position + 1
            connection.execute(
                sa.text("UPDATE stagelayer SET position = position + 1 WHERE position >= :position"),
                {"position": position},
            )
            is_visible, plays_while_hidden = bool(layer.is_visible), bool(layer.plays_while_hidden)
        layer_id = connection.execute(
            sa.text(
                """INSERT INTO stagelayer
                (name, position, is_visible, volume, is_muted, plays_while_hidden, input_gain_db, is_soloed, icon)
                VALUES (:name, :position, :is_visible, :volume, :is_muted, :plays_while_hidden, :input_gain_db,
                :is_soloed, :icon)"""
            ),
            {
                **values,
                "name": _unique_name(connection, label),
                "position": position,
                "is_visible": is_visible,
                "plays_while_hidden": plays_while_hidden,
                "icon": icon,
            },
        ).lastrowid
        connection.execute(sa.text("DELETE FROM stagesoundroute WHERE sound_kind = :kind"), {"kind": kind})
        connection.execute(
            sa.text("INSERT INTO stagesoundroute (sound_kind, layer_id) VALUES (:kind, :layer_id)"),
            {"kind": kind, "layer_id": layer_id},
        )

    if limiter is not None:
        connection.execute(
            sa.text(
                """INSERT INTO limitersetting
                (channel, is_bypassed, ceiling_db, output_gain_db, release_ms, lookahead_ms)
                VALUES (:channel, :is_bypassed, :ceiling_db, :output_gain_db, :release_ms, :lookahead_ms)"""
            ),
            {
                "channel": f"layer-{layer_id}",
                "is_bypassed": limiter.is_bypassed,
                "ceiling_db": limiter.ceiling_db,
                "output_gain_db": limiter.output_gain_db,
                "release_ms": limiter.release_ms,
                "lookahead_ms": limiter.lookahead_ms,
            },
        )


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "mixergroup",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("icon", sa.String(), nullable=False),
        sa.Column("input_gain_db", sa.Float(), nullable=False),
        sa.Column("volume", sa.Float(), nullable=False),
        sa.Column("is_muted", sa.Boolean(), nullable=False),
        sa.Column("is_soloed", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
    )
    with op.batch_alter_table("stagelayer", schema=None) as batch_op:
        batch_op.add_column(sa.Column("input_gain_db", sa.Float(), nullable=False, server_default=sa.text("0")))
        batch_op.add_column(sa.Column("is_soloed", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch_op.add_column(sa.Column("icon", sa.String(), nullable=False, server_default=sa.text("'layers'")))
        batch_op.add_column(sa.Column("group_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_stagelayer_group_id_mixergroup", "mixergroup", ["group_id"], ["id"], ondelete="SET NULL"
        )

    connection = op.get_bind()
    for kind, label, icon in _KINDS:
        _move_kind_strip(connection, kind, label, icon)


def downgrade() -> None:
    """Downgrade schema."""
    connection = op.get_bind()
    connection.execute(sa.text("DELETE FROM limitersetting WHERE channel LIKE 'group-%'"))
    with op.batch_alter_table("stagelayer", schema=None) as batch_op:
        batch_op.drop_constraint("fk_stagelayer_group_id_mixergroup", type_="foreignkey")
        batch_op.drop_column("group_id")
        batch_op.drop_column("icon")
        batch_op.drop_column("is_soloed")
        batch_op.drop_column("input_gain_db")
    op.drop_table("mixergroup")
