"""Library scripts (#331): scripts without triggers that only declare `IMPORT`, `TYPE`, `STORE` and `FUNCTION`. Other
scripts import them (`IMPORT alerts;`) and call their functions (`alerts.show_card(text)`).

The parser reads the interface of an imported library (its functions and types) from the library's saved AST; a run
loads a library's functions when it first calls one of them and keeps that version until it ends."""

from collections.abc import Callable
from collections.abc import Iterable
from typing import TYPE_CHECKING
from typing import Final
from typing import Optional

from pydantic import ValidationError

from chatbot2k.scripting_engine.types.execution_context import ExecutionContext
from chatbot2k.scripting_engine.types.execution_context import ScriptModule
from chatbot2k.scripting_engine.types.execution_error import ExecutionError

if TYPE_CHECKING:
    from chatbot2k.database.engine import Database
    from chatbot2k.database.tables import Script as ScriptRow
    from chatbot2k.scripting_engine.types.ast import Script

# Finds the library script with a name (its compiled AST), or `None` if there is no such library.
type LibraryResolver = Callable[[str], "Optional[Script]"]


def library_ast(row: "ScriptRow") -> "Optional[Script]":
    """The compiled AST of a script that is a library, or `None` if it isn't one (or doesn't compile)."""
    from chatbot2k.scripting_engine.types.ast import Script

    if row.compile_error is not None:
        return None
    try:
        script: Final = Script.model_validate_json(row.script_json)
    except ValidationError:
        return None
    return script if script.is_library else None


def database_library_resolver(database: "Database", overrides: Optional[dict[str, "Script"]] = None) -> LibraryResolver:
    """Finds the libraries in the database. `overrides` replace saved libraries (e.g. a library that is about to be
    saved, to compile its importers against it)."""

    def resolve(name: str) -> "Optional[Script]":
        if overrides is not None and name in overrides:
            return overrides[name]
        row: Final = database.get_script(name)
        return None if row is None else library_ast(row)

    return resolve


async def load_library(name: str, context: ExecutionContext) -> ScriptModule:
    """The library's functions, as the run first loaded them."""
    cache: Final = context.environment.libraries
    module = cache.get(name)
    if module is None:
        row: Final = context.app_state.database.get_script(name)
        script: Final = None if row is None else library_ast(row)
        if script is None:
            raise ExecutionError(f"The library '{name}' doesn't exist (anymore).")
        module = script.module
        cache[name] = module
    return module


def importers(name: str, scripts: Iterable["ScriptRow"]) -> list[str]:
    """The scripts that import the library `name`, directly or through other libraries, by name."""
    from chatbot2k.scripting_engine.types.ast import Script

    imports: Final[dict[str, set[str]]] = {}
    for row in scripts:
        try:
            script = Script.model_validate_json(row.script_json)
        except ValidationError:
            continue
        imports[row.name] = {library.name for library in script.imports}
    found: Final[set[str]] = set()
    pending: Final = [name]
    while pending:
        library = pending.pop()
        for script_name, imported in imports.items():
            if library in imported and script_name not in found and script_name != name:
                found.add(script_name)
                pending.append(script_name)
    return sorted(found)
