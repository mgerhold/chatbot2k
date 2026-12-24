"""Library scripts (#331), as the Scripts page adds, edits and deletes them: scripts without triggers that only declare
`IMPORT`, `TYPE`, `STORE` and `FUNCTION`, for other scripts to import (`IMPORT alerts;`). They never run by themselves,
can't be run from chat and are never shown publicly.

Saving a library compiles every script that imports it (directly or through other libraries) again against the new
version; if one of them would break, nothing is saved and the problems name the scripts (decided in #327). Afterwards
the importers are saved with their new compiled form. A library that other scripts import can't be deleted.

The name of a library is used in code, so it is an identifier; it can't be changed afterwards (the stores are keyed by
it, and other scripts import it by it).
"""

import re
from dataclasses import dataclass
from typing import Final
from typing import final

from chatbot2k.app_state import AppState
from chatbot2k.database.tables import Script
from chatbot2k.script_versions import is_saved_library
from chatbot2k.scripting_engine.compiler import CompiledScript
from chatbot2k.scripting_engine.compiler import CompileError
from chatbot2k.scripting_engine.compiler import carry_over_store_values
from chatbot2k.scripting_engine.compiler import compile_script
from chatbot2k.scripting_engine.libraries import database_library_resolver
from chatbot2k.scripting_engine.libraries import importers
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.scripting_engine.types.ast import Script as ScriptAst

# The longest name the editor accepts.
MAX_NAME_LENGTH: Final = 50
# An identifier (the name is used in code), lowercase like the names of other scripts.
_NAME: Final = re.compile(r"[a-z][a-z0-9_]*")

# A starting point for new libraries.
NEW_LIBRARY_SOURCE: Final = """FUNCTION greeting(name: string) ~> string {
    RETURN 'Hello, ' + name + '!';
}"""


@final
@dataclass(frozen=True)
class LibraryForm:
    """The editor's fields, as entered."""

    name: str = ""
    source_code: str = ""

    @classmethod
    def of(cls, script: Script) -> "LibraryForm":
        return cls(name=script.name, source_code=script.source_code)


@final
class LibraryError(Exception):
    """Saving or deleting failed. `errors` maps a field name ("name", "source" or "delete") to the message shown next
    to it."""

    def __init__(self, errors: dict[str, str]) -> None:
        super().__init__(" ".join(errors.values()))
        self.errors: Final = errors


def is_library(script: Script) -> bool:
    return is_saved_library(script)


def library_scripts(app_state: AppState) -> list[Script]:
    """The library scripts, by name."""
    return [script for script in app_state.database.get_scripts() if is_library(script)]


def _validate_name(app_state: AppState, text: str) -> str | dict[str, str]:
    name: Final = text.strip()
    if not name:
        return {"name": "Enter a name."}
    if len(name) > MAX_NAME_LENGTH:
        return {"name": f"Use at most {MAX_NAME_LENGTH} characters."}
    if not _NAME.fullmatch(name):
        return {"name": "Use lowercase letters, digits and _, starting with a letter (scripts import it by its name)."}
    if app_state.database.get_script(name) is not None:
        return {"name": "A script with this name already exists."}
    return name


async def create(app_state: AppState, form: LibraryForm) -> str:
    """Saves a new library. Returns its name. Raises `LibraryError`."""
    name: Final = _validate_name(app_state, form.name)
    errors: Final = dict(name) if isinstance(name, dict) else {}
    compiled: Final = await compile_script(
        name if isinstance(name, str) else "new", form.source_code, (), app_state, is_library=True
    )
    if isinstance(compiled, CompileError):
        errors["source"] = "\n".join(compiled.messages)
    if errors or not isinstance(name, str) or isinstance(compiled, CompileError):
        raise LibraryError(errors)
    app_state.database.add_library_script(
        name=name, source_code=form.source_code, script_json=compiled.script_json, stores=compiled.stores
    )
    return name


async def update(app_state: AppState, script_name: str, form: LibraryForm) -> None:
    """Saves the library's code (stores keep their values if their type stays the same), and the scripts that import
    it, compiled again against it. Raises `LibraryError` (nothing is saved) and `KeyError`."""
    database: Final = app_state.database
    script: Final = database.get_script(script_name)
    if script is None or not is_library(script):
        raise KeyError(script_name)
    compiled: Final = await compile_script(script_name, form.source_code, (), app_state, is_library=True)
    if isinstance(compiled, CompileError):
        raise LibraryError({"source": "\n".join(compiled.messages)})
    recompiled: Final = await _compile_importers(app_state, compiled.script)
    broken: Final = [f"{name}: {result}" for name, result in recompiled.items() if isinstance(result, CompileError)]
    if broken:
        raise LibraryError(
            {
                "source": "Not saved: these scripts import the library and wouldn't compile anymore. Change them "
                + "first, or keep the library compatible.\n"
                + "\n".join(broken)
            }
        )
    database.update_script(
        name=script_name,
        source_code=form.source_code,
        script_json=compiled.script_json,
        stores=carry_over_store_values(database.get_script_stores(script_name), compiled),
        is_code_public=False,
    )
    for name, result in recompiled.items():
        if isinstance(result, CompiledScript):
            database.save_recompiled_script(
                name,
                script_json=result.script_json,
                stores=carry_over_store_values(database.get_script_stores(name), result),
            )


async def _compile_importers(app_state: AppState, library: ScriptAst) -> dict[str, CompiledScript | CompileError]:
    """The scripts that import the library (directly or through other libraries), compiled against its new version, by
    name. Scripts whose code comes from a URL keep their compiled form (the bot doesn't fetch code here)."""
    database: Final = app_state.database
    resolver: Final = database_library_resolver(database, overrides={library.name: library})
    results: Final[dict[str, CompiledScript | CompileError]] = {}
    for name in importers(library.name, database.get_scripts()):
        row = database.get_script(name)
        if row is None or row.source_code.strip().startswith(("http://", "https://")):
            continue
        kinds = frozenset(TriggerKind(trigger.kind) for trigger in database.get_script_triggers(name))
        results[name] = await compile_script(
            name, row.source_code, kinds, app_state, is_library=is_library(row), libraries=resolver
        )
    return results


def delete(app_state: AppState, script_name: str) -> None:
    """Deletes the library with its stores. Raises `LibraryError` if other scripts import it, and `KeyError`."""
    script: Final = app_state.database.get_script(script_name)
    if script is None or not is_library(script):
        raise KeyError(script_name)
    users: Final = importers(script_name, app_state.database.get_scripts())
    if users:
        raise LibraryError(
            {
                "delete": f"Not deleted: these scripts import '{script_name}': {', '.join(users)}. Remove the imports "
                + "first."
            }
        )
    app_state.database.remove_script(script_name)
