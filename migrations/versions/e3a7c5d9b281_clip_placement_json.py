"""Store the placement of soundboard and entrance videos as one JSON column, with rotation, crop and ranges (#457)

The four box columns of #432 (`placement_x`, `placement_y`, `placement_width`, `placement_height`) become one nullable
text column `placement` with the JSON of `chatbot2k.types.clip_placement.ClipPlacement`. Existing boxes are copied
over; the downgrade copies the box back (rotation, crop and ranges are lost).

Revision ID: e3a7c5d9b281
Revises: c71e4b9a2d05
Create Date: 2026-12-23 18:00:00.000000

"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e3a7c5d9b281"
down_revision: str | Sequence[str] | None = "c71e4b9a2d05"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# (table, primary key)
_TABLES = (("soundboardcommand", "name"), ("entrancesound", "twitch_user_id"))
_COLUMNS = ("placement_x", "placement_y", "placement_width", "placement_height")


def upgrade() -> None:
    """Upgrade schema."""
    connection = op.get_bind()
    for table, key in _TABLES:
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.add_column(sa.Column("placement", sa.Text(), nullable=True))
        rows = connection.execute(
            sa.text(f"SELECT {key}, {', '.join(_COLUMNS)} FROM {table}")  # noqa: S608 # Constant names.
        ).fetchall()
        for row_key, x, y, width, height in rows:
            if x is None or y is None or width is None or height is None:
                continue
            connection.execute(
                sa.text(f"UPDATE {table} SET placement = :placement WHERE {key} = :key"),  # noqa: S608
                {"placement": json.dumps({"x": x, "y": y, "width": width, "height": height}), "key": row_key},
            )
        with op.batch_alter_table(table, schema=None) as batch_op:
            for column in reversed(_COLUMNS):
                batch_op.drop_column(column)


def downgrade() -> None:
    """Downgrade schema."""
    connection = op.get_bind()
    for table, key in _TABLES:
        with op.batch_alter_table(table, schema=None) as batch_op:
            for column in _COLUMNS:
                batch_op.add_column(sa.Column(column, sa.Integer(), nullable=True))
        rows = connection.execute(
            sa.text(f"SELECT {key}, placement FROM {table} WHERE placement IS NOT NULL")  # noqa: S608
        ).fetchall()
        for row_key, stored in rows:
            try:
                box = json.loads(stored)
                values = {column: int(box[column.removeprefix("placement_")]) for column in _COLUMNS}
            except (ValueError, KeyError, TypeError):
                continue
            connection.execute(
                sa.text(
                    f"UPDATE {table} SET placement_x = :placement_x, placement_y = :placement_y, "  # noqa: S608
                    + f"placement_width = :placement_width, placement_height = :placement_height WHERE {key} = :key"
                ),
                {**values, "key": row_key},
            )
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.drop_column("placement")
