"""Add a table for the Stage's assets (#348) and seed it with the three assets that came with the bot (sparkle, chime,
pop), as if they had been uploaded; add the warnings of event script runs (missing assets)

Revision ID: f2a6c8e1d4b9
Revises: f4c1d8a7b302
Create Date: 2026-12-24 21:00:00.000000

"""

import shutil
from collections.abc import Sequence
from datetime import UTC
from datetime import datetime

import sqlalchemy as sa
from alembic import op

from chatbot2k import constants

# revision identifiers, used by Alembic.
revision: str = "f2a6c8e1d4b9"
down_revision: str | Sequence[str] | None = "f4c1d8a7b302"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Name, kind, file (in `static/stage/`), description. A copy of `chatbot2k.stage.assets.BUNDLED_ASSETS` as it was
# when this migration was written, so that later changes there don't change what this migration does.
_BUNDLED_ASSETS = (
    ("sparkle", "gif", "sparkle.gif", "A small animated sparkle"),
    ("chime", "sound", "chime.wav", "A bright two-note chime"),
    ("pop", "sound", "pop.wav", "A short pop"),
)


def upgrade() -> None:
    """Upgrade schema."""
    stage_asset = op.create_table(
        "stageasset",
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("filename", sa.String(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("description", sa.String(), nullable=False),
        sa.Column("uploaded_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("name", name=op.f("pk_stageasset")),
    )
    with op.batch_alter_table("twitcheventscriptrun", schema=None) as batch_op:
        batch_op.add_column(sa.Column("warnings", sa.String(), nullable=True))

    # The bundled assets, copied once into the asset storage (next to the soundboard files). After this, they're
    # ordinary assets: the broadcaster can rename, replace and delete them.
    source_directory = constants.BUNDLED_STAGE_ASSETS_DIRECTORY
    target_directory = constants.STAGE_ASSETS_DIRECTORY
    rows: list[dict[str, object]] = []
    now = datetime.now(UTC)
    for name, kind, filename, description in _BUNDLED_ASSETS:
        source = source_directory / filename
        if not source.is_file():
            continue
        target_directory.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target_directory / filename)
        rows.append(
            {
                "name": name,
                "kind": kind,
                "filename": filename,
                "size_bytes": source.stat().st_size,
                "description": description,
                "uploaded_at": now,
            }
        )
    if rows:
        op.bulk_insert(stage_asset, rows)


def downgrade() -> None:
    """Downgrade schema. The files of the assets stay where they are."""
    with op.batch_alter_table("twitcheventscriptrun", schema=None) as batch_op:
        batch_op.drop_column("warnings")
    op.drop_table("stageasset")
