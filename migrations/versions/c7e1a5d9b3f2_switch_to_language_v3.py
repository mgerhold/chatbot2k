"""Switch every script to the new scripting language (#530, spec §9.1 step 3): converts the old-language scripts with
the migration converter (or takes their override files from `SCRIPT_MIGRATION_OVERRIDES`), keeps their old source,
name and store rows (`script.legacy_source`, `legacy_name`, `legacy_stores`), and stores the review notes
(`script.migration_notes`) until a script is saved once. See `chatbot2k.scripting.migration.switch_over`.

A script whose result doesn't compile is disabled with the errors, so the migration doesn't fail because of one
script. The downgrade brings the old scripts back (what changed in them since is lost) and drops the columns.

Revision ID: c7e1a5d9b3f2
Revises: b4f8d2a6c0e3
Create Date: 2026-12-29 18:00:00.000000

"""

import logging
from collections.abc import Sequence
from typing import Final
from typing import cast

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c7e1a5d9b3f2"
down_revision: str | Sequence[str] | None = "b4f8d2a6c0e3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger: Final = logging.getLogger(f"alembic.runtime.migration.{revision}")
_COLUMNS: Final = ("legacy_source", "legacy_name", "legacy_stores", "migration_notes")


def _query(sql: str, parameters: Sequence[object]) -> list[tuple[object, ...]]:
    result: Final = op.get_bind().exec_driver_sql(sql, tuple(parameters))
    return [tuple(row) for row in result.fetchall()] if result.returns_rows else []


def _has_old_scripts() -> bool:
    rows: Final = _query("SELECT COUNT(*) FROM script WHERE language_version = 2", ())
    return cast(int, rows[0][0]) > 0


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("script") as batch_op:
        batch_op.add_column(sa.Column("legacy_source", sa.String(), nullable=True))
        batch_op.add_column(sa.Column("legacy_name", sa.String(), nullable=True))
        batch_op.add_column(sa.Column("legacy_stores", sa.String(), nullable=True))
        batch_op.add_column(sa.Column("migration_notes", sa.String(), nullable=True))
    if not _has_old_scripts():
        return  # A new database: the converter isn't needed (nor imported).
    # Imported here: the converter imports much of the bot.
    from chatbot2k.scripting.migration.switch_over import overrides_directory  # noqa: PLC0415
    from chatbot2k.scripting.migration.switch_over import switch_over  # noqa: PLC0415

    for script in switch_over(_query, overrides_directory()):
        renamed = f" (renamed from {script.old_name})" if script.new_name != script.old_name else ""
        state = "disabled, it doesn't compile" if script.compile_error is not None else "compiles"
        source = "override file" if script.override else "converted"
        logger.info(f"Script {script.new_name}{renamed}: {source}, {state}.")


def downgrade() -> None:
    """Downgrade schema."""
    rows: Final = _query("SELECT COUNT(*) FROM script WHERE legacy_source IS NOT NULL", ())
    if cast(int, rows[0][0]) > 0:
        from chatbot2k.scripting.migration.switch_over import switch_back  # noqa: PLC0415

        switch_back(_query)
    with op.batch_alter_table("script") as batch_op:
        for column in reversed(_COLUMNS):
            batch_op.drop_column(column)
