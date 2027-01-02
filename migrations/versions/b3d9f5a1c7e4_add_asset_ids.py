"""Give each asset a fixed ID (#704) and refer to assets by ID everywhere.

- `stageasset`: the new column `id` (`as_` and six hex digits; the bundled assets' names `sparkle`, `chime` and `pop`
  get the known IDs `as_sparkle`, `as_chime` and `as_pop`) becomes the primary key; `name` stays unique. The table is
  rebuilt for that (SQLite can't change a primary key).
- `stage_alert.draft_json` and `published_json`, `stage_alert_revision.document_json` (the published revisions and the
  one each draft is at) and `stage_template.data`: asset names become IDs (`asset` of images, GIFs, videos, sounds and
  sound cues, `font` of texts).
- `stage_alert_revision`: the other revisions (the undo and redo history that was never published) are deleted, not
  converted (decided in #704); a kept revision whose parent is gone has no parent from now on.
- `script.source_code` (scripts of the new language): string literals where an `Asset` is expected that name an asset
  become its ID, with the name as a comment (`sound.play("as_3f9a2c" /* chime */)`). `script.legacy_source` stays.

A reference to a name no asset has stays as it is, and everything that couldn't be converted is logged once (script
and alert names, line numbers and asset names; no code). See `chatbot2k.stage.asset_id_migration`.

The downgrade turns the IDs back into names (in scripts: literals that are IDs of existing assets, dropping the
comment after them) and rebuilds the table with the name as the primary key. The deleted undo/redo history can't come
back.

Revision ID: b3d9f5a1c7e4
Revises: a7d3e9f1c5b2
Create Date: 2027-01-02 20:00:00.000000

"""

import json
import logging
import secrets
from collections.abc import Callable
from collections.abc import Sequence
from typing import Any
from typing import Final
from typing import Optional
from typing import cast

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b3d9f5a1c7e4"
down_revision: str | Sequence[str] | None = "a7d3e9f1c5b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger: Final = logging.getLogger(f"alembic.runtime.migration.{revision}")

# The bundled assets' known IDs (`chatbot2k.stage.assets.BUNDLED_ASSETS`, copied: this must not change), by name.
_BUNDLED_IDS: Final = {"sparkle": "as_sparkle", "chime": "as_chime", "pop": "as_pop"}
_COLUMNS: Final = "kind, filename, size_bytes, description, uploaded_at, length_ms, length_measured, sha256"


def _query(sql: str, parameters: Sequence[object] = ()) -> list[tuple[object, ...]]:
    result: Final = op.get_bind().exec_driver_sql(sql, tuple(parameters))
    return [tuple(row) for row in result.fetchall()] if result.returns_rows else []


def _new_id(taken: set[str]) -> str:
    while True:
        candidate = f"as_{secrets.token_hex(3)}"
        if candidate not in taken and candidate not in _BUNDLED_IDS.values():
            taken.add(candidate)
            return candidate


def _rebuild_table(*, id_primary_key: bool) -> None:
    """Creates `stageasset_new` with `id` (or `name`) as the primary key."""
    key: Final = "id" if id_primary_key else "name"
    columns: Final[list[sa.Column[Any]]] = []
    if id_primary_key:
        columns.append(sa.Column("id", sa.String(), nullable=False))
    columns.extend(
        [
            sa.Column("name", sa.String(), nullable=False),
            sa.Column("kind", sa.String(), nullable=False),
            sa.Column("filename", sa.String(), nullable=False),
            sa.Column("size_bytes", sa.Integer(), nullable=False),
            sa.Column("description", sa.String(), nullable=False),
            sa.Column("uploaded_at", sa.DateTime(), nullable=False),
            sa.Column("length_ms", sa.Integer(), nullable=True),
            sa.Column("length_measured", sa.Boolean(), nullable=False, server_default=sa.text("0")),
            sa.Column("sha256", sa.String(), nullable=True),
        ]
    )
    constraints: list[sa.Constraint] = [sa.PrimaryKeyConstraint(key, name="pk_stageasset")]
    if id_primary_key:
        constraints.append(sa.UniqueConstraint("name", name="uq_stageasset_name"))
    op.create_table("stageasset_new", *columns, *constraints)


def _replace_table() -> None:
    op.drop_index("ix_stageasset_sha256", table_name="stageasset")
    op.drop_table("stageasset")
    op.rename_table("stageasset_new", "stageasset")
    op.create_index("ix_stageasset_sha256", "stageasset", ["sha256"], unique=False)


def _convert_json_column(
    table: str,
    column: str,
    key_columns: Sequence[str],
    convert: Callable[[str], Optional[str]],
    what: Callable[[tuple[object, ...]], str],
) -> None:
    """Converts the asset references in the JSON of `table.column`; logs the ones that couldn't be converted."""
    from chatbot2k.stage.asset_id_migration import convert_references  # noqa: PLC0415 (imports much of the bot)

    keys: Final = ", ".join(key_columns)
    where: Final = " AND ".join(f"{key} = ?" for key in key_columns)
    for row in _query(f"SELECT {keys}, {column} FROM {table} WHERE {column} IS NOT NULL"):  # noqa: S608
        key, text = row[:-1], cast(str, row[-1])
        unknown: list[str] = []
        converted = convert_references(json.loads(text), convert, unknown)
        _query(f"UPDATE {table} SET {column} = ? WHERE {where}", (json.dumps(converted), *key))  # noqa: S608
        for reference in dict.fromkeys(unknown):
            logger.warning(f"{what(key)}: no asset is '{reference}', so the reference stays as it is.")


def _convert_documents(convert: Callable[[str], Optional[str]]) -> None:
    alerts: Final = {cast(str, row[0]): cast(str, row[1]) for row in _query("SELECT id, name FROM stage_alert")}

    def alert(key: tuple[object, ...]) -> str:
        return f"Alert '{alerts.get(cast(str, key[0]), key[0])}'"

    _convert_json_column("stage_alert", "draft_json", ("id",), convert, lambda key: f"{alert(key)} (draft)")
    _convert_json_column("stage_alert", "published_json", ("id",), convert, lambda key: f"{alert(key)} (published)")
    _convert_json_column(
        "stage_alert_revision",
        "document_json",
        ("alert_id", "revision"),
        convert,
        lambda key: f"{alert(key)} (revision {key[1]})",
    )
    _convert_json_column("stage_template", "data", ("name",), convert, lambda key: f"Template '{key[0]}'")


# The revisions that are neither published nor the one their alert's draft is at.
_UNKEPT: Final = (
    "is_published = 0 AND NOT EXISTS (SELECT 1 FROM stage_alert WHERE stage_alert.id = stage_alert_revision.alert_id "  # noqa: S608
    + "AND stage_alert.draft_revision = stage_alert_revision.revision)"
)


# Kept revisions whose parent is gone get no parent.
_UNPARENT: Final = (
    "UPDATE stage_alert_revision SET parent_revision = NULL WHERE parent_revision IS NOT NULL AND NOT EXISTS "  # noqa: S608
    + "(SELECT 1 FROM stage_alert_revision AS parent WHERE parent.alert_id = stage_alert_revision.alert_id "
    + "AND parent.revision = stage_alert_revision.parent_revision)"
)


def _drop_unpublished_history() -> None:
    """Deletes the revisions that are neither published nor the one a draft is at; a kept revision whose parent is
    gone has none from then on."""
    deleted: Final = _query(f"SELECT COUNT(*) FROM stage_alert_revision WHERE {_UNKEPT}")[0][0]  # noqa: S608
    _query(f"DELETE FROM stage_alert_revision WHERE {_UNKEPT}")  # noqa: S608
    _query(_UNPARENT)
    if cast(int, deleted):
        logger.info(f"Deleted {deleted} unpublished undo/redo revision(s) of alerts.")


def _rewrite_scripts(ids_by_name: dict[str, str]) -> None:
    from chatbot2k.stage.asset_id_migration import rewrite_script  # noqa: PLC0415 (imports much of the bot)

    for name, source in _query("SELECT name, source_code FROM script WHERE language_version = 3"):
        result = rewrite_script(cast(str, source), ids_by_name)
        if result.source != source:
            _query("UPDATE script SET source_code = ? WHERE name = ?", (result.source, name))
            logger.info(f"Script {name}: {len(result.rewritten)} asset name(s) replaced by IDs.")
        for problem in result.problems:
            logger.warning(f"Script {name}: {problem}.")


def upgrade() -> None:
    """Upgrade schema."""
    names: Final = [cast(str, row[0]) for row in _query("SELECT name FROM stageasset ORDER BY name")]
    taken: Final[set[str]] = set()
    ids_by_name: Final = {name: _BUNDLED_IDS.get(name) or _new_id(taken) for name in names}
    _rebuild_table(id_primary_key=True)
    for name, asset_id in ids_by_name.items():
        _query(
            f"INSERT INTO stageasset_new (id, name, {_COLUMNS}) SELECT ?, name, {_COLUMNS} FROM stageasset "  # noqa: S608
            + "WHERE name = ?",
            (asset_id, name),
        )
    _replace_table()

    _drop_unpublished_history()
    _convert_documents(lambda name: ids_by_name.get(name.strip().lower()))
    if ids_by_name and _query("SELECT COUNT(*) FROM script WHERE language_version = 3")[0][0]:
        _rewrite_scripts(ids_by_name)


def downgrade() -> None:
    """Downgrade schema."""
    names_by_id: Final = {
        cast(str, row[0]): cast(str, row[1]) for row in _query("SELECT id, name FROM stageasset ORDER BY name")
    }
    _convert_documents(names_by_id.get)
    if names_by_id:
        from chatbot2k.stage.asset_id_migration import restore_script  # noqa: PLC0415 (imports much of the bot)

        for name, source in _query("SELECT name, source_code FROM script WHERE language_version = 3"):
            restored = restore_script(cast(str, source), names_by_id)
            if restored != source:
                _query("UPDATE script SET source_code = ? WHERE name = ?", (restored, name))

    _rebuild_table(id_primary_key=False)
    _query(f"INSERT INTO stageasset_new (name, {_COLUMNS}) SELECT name, {_COLUMNS} FROM stageasset")  # noqa: S608
    _replace_table()
