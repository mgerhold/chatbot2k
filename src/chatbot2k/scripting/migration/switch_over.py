"""The switch-over to the new language (spec §9.1 step 3, PR 24): what the Alembic migration `c7e1a5d9b3f2` does to the
old scripts of a database. The dry run (`dry_run`) reads the scripts the same way (`read_scripts`), so its report shows
what the migration will do.

For every old-language script (language version 2):

- the converter's source, or the override file `<overrides>/<new name>.v3` if there is one (the directory of the
  environment variable `SCRIPT_MIGRATION_OVERRIDES`, like the dry run's `--overrides`); if the old code couldn't be
  converted (it doesn't parse, or it came from a URL that was never fetched for the Commands page), the old code as a
  comment, so the script doesn't compile;
- the old source stays in `script.legacy_source`, the old name in `script.legacy_name` and the old store rows in
  `script.legacy_stores` (JSON), for reference and the downgrade; the review notes go into `script.migration_notes`
  (JSON, a list of texts) until the script is saved once (§9.1 step 4);
- `PERMISSION` becomes the permission setting (#505 R9): `viewer` no restriction, `moderator` the Moderators role by
  its ID (broadcaster-only if that role is gone), `broadcaster` the broadcaster;
- the stores get their new names, types and values (§9.3; a value that doesn't fit starts with the initial value, and
  its note keeps the old value);
- a name with `-` (or anything else that isn't snake_case) is renamed (§9.4), with its triggers, stores and event
  script runs; other scripts call it by its new name;
- the trigger "called by scripts" is added where the converter adds it (scripts that others call, scripts without
  triggers);
- language version 3; a script whose result doesn't compile is disabled with the errors (`script.compile_error`), so
  the migration never fails because of one script. At startup, the bot compiles every script again with its libraries
  and the other scripts (`chatbot2k.script_versions.recompile_v3_scripts`), which enables the ones that compile then.

`switch_back` undoes it for the downgrade: the old names, sources, triggers and store rows come back, and the old engine
compiles the scripts again at startup. What changed after the upgrade (code saved in the new language, store values
written since) is lost for these scripts.
"""

import json
import os
from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final
from typing import Optional
from typing import cast
from typing import final
from uuid import uuid4

from chatbot2k.scripting.migration.model import Conversion
from chatbot2k.scripting.migration.model import Json
from chatbot2k.scripting.migration.model import LegacyScript
from chatbot2k.scripting.migration.model import LegacyStore
from chatbot2k.scripting.migration.model import LegacyTrigger
from chatbot2k.scripting.migration.model import ReviewNote
from chatbot2k.scripting.migration.model import StoreConversion
from chatbot2k.scripting.migration.types import element_of

OLD_LANGUAGE_VERSION: Final = 2
NEW_LANGUAGE_VERSION: Final = 3
OVERRIDES_ENV_VARIABLE: Final = "SCRIPT_MIGRATION_OVERRIDES"
OVERRIDE_SUFFIX: Final = ".v3"
# The key of the Moderators role (`chatbot2k.roles.audiences.BuiltinRole.MODERATORS`), and the permission settings as
# `chatbot2k.roles.audiences.audience_text` writes them.
_MODERATORS_ROLE_KEY: Final = "Moderators"
_NO_RESTRICTION: Final = "none"
_BROADCASTER_ONLY: Final = "broadcaster"
_CALLED_TRIGGER: Final = "called"
_TEMPORARY_PREFIX: Final = "switch-over:"
_INSERT_STORE: Final = """INSERT OR REPLACE INTO scriptstore (script_name, store_name, store_json, value_json)
    VALUES (?, ?, ?, ?)"""

# Runs a query with `?` parameters and returns the rows (`sqlite3` and SQLAlchemy connections alike).
type Query = Callable[[str, Sequence[object]], list[tuple[object, ...]]]


def _is_url(source: str) -> bool:
    return source.strip().startswith(("http://", "https://"))


def _columns(query: Query, table: str) -> set[str]:
    return {cast(str, row[1]) for row in query(f"PRAGMA table_info({table})", ())}


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class StoredScripts:
    """The old scripts of a database (`legacy`) and the names of its new-language scripts (`taken`)."""

    legacy: list[LegacyScript]
    taken: list[str]
    # The old `source_code` of the scripts whose code came from a URL, by name (`legacy` has the fetched code then).
    urls: dict[str, str]


def read_scripts(query: Query) -> StoredScripts:
    """The old-language scripts with their triggers and stores, by name. A script whose code is a URL gets the code
    the Commands page fetched from there, if it's cached (the migration doesn't fetch it); otherwise its source stays
    the URL, which doesn't convert."""
    columns: Final = _columns(query, "script")
    lanes: Final = "run_mode, lane" if "run_mode" in columns else "'parallel', NULL"
    version: Final = "language_version" if "language_version" in columns else str(OLD_LANGUAGE_VERSION)
    rows: Final = query(f"SELECT name, source_code, {lanes}, {version} FROM script ORDER BY name", ())  # noqa: S608
    has_cache: Final = bool(_columns(query, "cachedsourcecode"))  # Not in every copy of a database the dry run reads.
    cached: Final = (
        dict(cast(list[tuple[str, str]], query("SELECT url, source_code FROM cachedsourcecode", ())))
        if has_cache
        else {}
    )
    legacy: Final[list[LegacyScript]] = []
    taken: Final[list[str]] = []
    urls: Final[dict[str, str]] = {}
    for name, source, run_mode, lane, language_version in cast(list[tuple[str, str, str, Optional[str], int]], rows):
        if language_version != OLD_LANGUAGE_VERSION:
            taken.append(name)
            continue
        if _is_url(source) and source.strip() in cached:
            urls[name] = source
            source = cached[source.strip()]  # noqa: PLW2901
        triggers = query("SELECT kind, argument FROM scripttrigger WHERE script_name = ? ORDER BY id", (name,))
        stores = query(
            "SELECT store_name, value_json FROM scriptstore WHERE script_name = ? ORDER BY store_name", (name,)
        )
        legacy.append(
            LegacyScript(
                name=name,
                source=source,
                triggers=tuple(
                    LegacyTrigger(kind, argument) for kind, argument in cast(list[tuple[str, Optional[str]]], triggers)
                ),
                run_mode=run_mode or "parallel",
                lane=lane,
                stores=tuple(
                    LegacyStore(name=store, value_json=value) for store, value in cast(list[tuple[str, str]], stores)
                ),
            )
        )
    return StoredScripts(legacy=legacy, taken=taken, urls=urls)


def overrides_directory() -> Optional[Path]:
    """The directory of the override files (`SCRIPT_MIGRATION_OVERRIDES`), if it's set."""
    value: Final = os.getenv(OVERRIDES_ENV_VARIABLE, "").strip()
    return Path(value) if value else None


def override_path(overrides: Path, conversion: Conversion) -> Path:
    return overrides / f"{conversion.new_name}{OVERRIDE_SUFFIX}"


def read_override(overrides: Optional[Path], conversion: Conversion) -> Optional[str]:
    """The override file of the converted script, if there is one."""
    if overrides is None:
        return None
    path: Final = override_path(overrides, conversion)
    return path.read_text(encoding="utf-8") if path.is_file() else None


def not_converted_source(legacy: LegacyScript, reason: str) -> str:
    """What a script that couldn't be converted gets: the old code as a comment (it doesn't compile)."""
    lines: Final = [
        "// This script couldn't be converted to the new scripting language: rewrite it.",
        *(f"// {line}" for line in reason.splitlines()),
        "// The old code:",
        *(f"// {line}".rstrip() for line in legacy.source.splitlines()),
    ]
    return "\n".join(lines) + "\n"


def note_texts(notes: Iterable[ReviewNote]) -> list[str]:
    return [note.message if note.line is None else f"Line {note.line}: {note.message}" for note in notes]


# --- Store values ---


def _type_json(type_text: str) -> Json:
    """The new type of a converted store as `chatbot2k.scripting.stores.type_json` writes it (the converter's store
    types are `Int`, `Float`, `String`, `Bool` and lists of them)."""
    element: Final = element_of(type_text)
    if element is not None:
        return {"List": _type_json(element)}
    if type_text in {"Int", "Float", "String", "Bool"}:
        return type_text
    raise ValueError(f"not a store type of the converter: {type_text}")


def store_row(store: StoreConversion) -> Optional[str]:
    """The `value_json` of the new store row (`chatbot2k.scripting.stores`: `{"type": …, "value": …}`); `None` if the
    store starts with its initial value (no row)."""
    if store.new_value is None:
        return None
    return _compact({"type": _type_json(store.type_text), "value": store.new_value})


def _compact(data: Json) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


# --- Writing ---


def _permission(old: str, moderators_role_id: Optional[int]) -> str:
    match old:
        case "viewer":
            return _NO_RESTRICTION
        case "moderator":
            return _BROADCASTER_ONLY if moderators_role_id is None else f"role:{moderators_role_id}"
        case _:
            return _BROADCASTER_ONLY


def _rename(query: Query, old: str, new: str) -> None:
    """Renames a script with what refers to it by name (foreign keys may be on or off)."""
    columns: Final = [column for column in _column_order(query, "script") if column != "name"]
    listed: Final = ", ".join(columns)
    query(f"INSERT INTO script (name, {listed}) SELECT ?, {listed} FROM script WHERE name = ?", (new, old))  # noqa: S608
    for table in ("scripttrigger", "scriptstore", "userstorevalue", "twitcheventscriptrun"):
        query(f"UPDATE {table} SET script_name = ? WHERE script_name = ?", (new, old))  # noqa: S608
    query("UPDATE stage_alert SET script_name = ? WHERE script_name = ?", (new, old))
    query("DELETE FROM script WHERE name = ?", (old,))


def _store_rows(query: Query, script_name: str) -> list[list[object]]:
    """The script's store rows: (store name, `store_json`, `value_json`)."""
    return [
        list(row)
        for row in query(
            "SELECT store_name, store_json, value_json FROM scriptstore WHERE script_name = ? ORDER BY store_name",
            (script_name,),
        )
    ]


def _column_order(query: Query, table: str) -> list[str]:
    return [cast(str, row[1]) for row in query(f"PRAGMA table_info({table})", ())]


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class SwitchedScript:
    """What the migration did to one script (for its log and the tests)."""

    old_name: str
    new_name: str
    override: bool
    compile_error: Optional[str]


def switch_over(query: Query, overrides: Optional[Path]) -> list[SwitchedScript]:
    """Converts every old-language script of the database (see the module's description)."""
    # Imported here: the converter and the checker import much of the new engine.
    from chatbot2k.script_versions import diagnostics_message  # noqa: PLC0415
    from chatbot2k.scripting.migration.converter import convert_scripts  # noqa: PLC0415
    from chatbot2k.scripting.migration.dry_run import compile_converted  # noqa: PLC0415
    from chatbot2k.scripting.stores import type_json  # noqa: PLC0415

    stored: Final = read_scripts(query)
    if not stored.legacy:
        return []
    by_name: Final = {script.name: script for script in stored.legacy}
    role: Final = query("SELECT id FROM role WHERE key = ?", (_MODERATORS_ROLE_KEY,))
    moderators_role_id: Final = cast(int, role[0][0]) if role else None
    conversions: Final = convert_scripts(stored.legacy, stored.taken)
    legacy_stores: Final = {conversion.old_name: _store_rows(query, conversion.old_name) for conversion in conversions}
    # Renamed in two steps: a new name may be the old name of another script (`a-b` → `a_b`, `a_b` → `a_b_2`).
    renamed: Final = [conversion for conversion in conversions if conversion.new_name != conversion.old_name]
    for conversion in renamed:
        _rename(query, conversion.old_name, f"{_TEMPORARY_PREFIX}{conversion.old_name}")
    for conversion in renamed:
        _rename(query, f"{_TEMPORARY_PREFIX}{conversion.old_name}", conversion.new_name)
    switched: Final[list[SwitchedScript]] = []
    for conversion in conversions:
        legacy = by_name[conversion.old_name]
        override = read_override(overrides, conversion)
        notes = note_texts(conversion.notes)
        if override is not None:
            source = override
            notes.insert(0, "The migration took the override file instead of the converted code.")
        elif conversion.source:
            source = conversion.source
        else:
            reason = conversion.error or "The converter wrote no code."
            if _is_url(legacy.source):
                reason = "Its code comes from a URL, which the migration doesn't fetch."
            source = not_converted_source(legacy, reason)
            notes.insert(0, reason)
        compiled = compile_converted(conversion, source)
        compile_error = diagnostics_message(compiled) if isinstance(compiled, tuple) else None
        # The store types of the code that is saved (an override may declare other stores than the converter).
        store_types = (
            None
            if isinstance(compiled, tuple)
            else {
                name: type_json(type_, per_user=name in compiled.compiled.per_user_stores)
                for name, type_ in compiled.compiled.store_types.items()
            }
        )
        old_name, new_name = conversion.old_name, conversion.new_name
        # The old rows are in `legacy_stores`; stores that aren't converted start with their initial values.
        query("DELETE FROM scriptstore WHERE script_name = ?", (new_name,))
        for store in conversion.stores:
            value = store_row(store)
            fits = store_types is None or store_types.get(store.new_name) == _type_json(store.type_text)
            if value is not None and fits:
                query(
                    _INSERT_STORE,
                    (new_name, store.new_name, _compact(_type_json(store.type_text)), value),
                )
            elif store.old_value is not None:
                if not fits:
                    notes.append(
                        f"The store `{store.new_name}` doesn't have the type `{store.type_text}` in the code: it "
                        + "starts with its initial value."
                    )
                notes.append(f"The old value of the store `{store.new_name}` was {json.dumps(store.old_value)}.")
        if _CALLED_TRIGGER in {kind.value for kind in conversion.settings.kinds}:
            existing = query(
                "SELECT id FROM scripttrigger WHERE script_name = ? AND kind = ?", (new_name, _CALLED_TRIGGER)
            )
            if not existing:
                query(
                    "INSERT INTO scripttrigger (id, script_name, kind, argument) VALUES (?, ?, ?, NULL)",
                    (uuid4().hex, new_name, _CALLED_TRIGGER),
                )
        query(
            """UPDATE script SET source_code = ?, legacy_source = ?, legacy_name = ?, legacy_stores = ?,
            migration_notes = ?, language_version = ?, script_json = '', permission = ?, compile_error = ?,
            blocks_layout = NULL WHERE name = ?""",
            (
                source,
                stored.urls.get(old_name, legacy.source),
                old_name,
                json.dumps(legacy_stores[old_name], ensure_ascii=False),
                json.dumps(notes, ensure_ascii=False),
                NEW_LANGUAGE_VERSION,
                _permission(conversion.settings.permission, moderators_role_id),
                compile_error,
                new_name,
            ),
        )
        switched.append(
            SwitchedScript(
                old_name=old_name, new_name=new_name, override=override is not None, compile_error=compile_error
            )
        )
    return switched


def switch_back(query: Query) -> list[str]:
    """Undoes `switch_over` for the downgrade (see the module's description); returns the old names of the scripts it
    changed."""
    rows: Final = cast(
        list[tuple[str, str, str, Optional[str]]],
        query(
            """SELECT name, legacy_name, legacy_source, legacy_stores FROM script
            WHERE legacy_source IS NOT NULL ORDER BY name""",
            (),
        ),
    )
    for name, _, legacy_source, stores in rows:
        query("DELETE FROM scriptstore WHERE script_name = ?", (name,))
        query("DELETE FROM userstorevalue WHERE script_name = ?", (name,))
        for store_name, store_json, value_json in cast(list[tuple[str, str, str]], json.loads(stores or "[]")):
            query(
                "INSERT INTO scriptstore (script_name, store_name, store_json, value_json) VALUES (?, ?, ?, ?)",
                (name, store_name, store_json, value_json),
            )
        # Only new-language scripts have the trigger "called by scripts": the migration added it.
        query("DELETE FROM scripttrigger WHERE script_name = ? AND kind = ?", (name, _CALLED_TRIGGER))
        query(
            """UPDATE script SET source_code = ?, language_version = ?, script_json = '', permission = 'viewer',
            may_control_obs = 0, compile_error = NULL, blocks_layout = NULL WHERE name = ?""",
            (legacy_source, OLD_LANGUAGE_VERSION, name),
        )
    renamed: Final = [(name, old_name) for name, old_name, _, _ in rows if old_name != name]
    for name, _ in renamed:
        _rename(query, name, f"{_TEMPORARY_PREFIX}{name}")
    for name, old_name in renamed:
        _rename(query, f"{_TEMPORARY_PREFIX}{name}", old_name)
    return [old_name for _, old_name, _, _ in rows]
