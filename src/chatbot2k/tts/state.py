"""Whether TTS is on, and which rewards read texts out (see `chatbot2k.tts_switch`)."""

from collections.abc import Callable
from typing import TYPE_CHECKING
from typing import Final
from typing import Optional

from chatbot2k.database.engine import Database
from chatbot2k.database.tables import RewardScript
from chatbot2k.scripting_engine.analysis import reads_text_out
from chatbot2k.scripting_engine.types.ast import Script
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind

if TYPE_CHECKING:
    from chatbot2k.scripting import ast


def is_tts_enabled(database: Database) -> bool:
    """Whether TTS is on (`!tts on` / `!tts off`). On unless it was turned off."""
    return database.retrieve_configuration_setting(ConfigurationSettingKind.TTS_ENABLED) != "false"


def is_tts_reward(reward_script: RewardScript, database: Database) -> bool:
    """Whether the reward script reads texts out (calls 'tts_say', or `tts.say` in the new language, also through the
    functions of the libraries it imports), so its reward is paused while TTS is off."""
    if reward_script.language_version >= 3:  # noqa: PLR2004 (`chatbot2k.script_versions.is_new_language`)
        return reads_text_out_v3(reward_script.source_code, library_source(database))
    return reads_text_out(Script.model_validate_json(reward_script.script_json))


def library_source(database: Database) -> Callable[[str], Optional[str]]:
    """The source of a saved library (a new-language script without triggers) by name; `None` if there is none."""

    def lookup(name: str) -> Optional[str]:
        script = database.get_script(name)
        if script is None or script.language_version < 3 or database.get_script_triggers(name):  # noqa: PLR2004
            return None
        return script.source_code

    return lookup


def reads_text_out_v3(source_code: str, libraries: Optional[Callable[[str], Optional[str]]] = None) -> bool:
    """Whether a new-language script (#491) calls `tts.say`: in its own functions, or through a function of a library
    it imports (`libraries` gives a library's source by name; directly or through the libraries that one imports).
    Like `reads_text_out`, this only looks at the code: `tts` is a reserved namespace, so every `tts.say(…)` is the
    built-in. Calls of library functions are recognized by name (`lib.f(…)`, and `x.f(…)` for UFCS on a library's
    type), so a method with the same name as a reading library function counts too."""
    # Imported here: the new engine imports much of the bot, which imports this module.
    from chatbot2k.scripting.parser import parse  # noqa: PLC0415

    lookup: Final[Callable[[str], Optional[str]]] = libraries or _no_library
    readers: Final[dict[str, frozenset[str]]] = {}

    def library_readers(name: str, path: frozenset[str]) -> frozenset[str]:
        """The functions of the library `name` that read texts out (none for an unknown library or a cycle)."""
        if name in readers:
            return readers[name]
        source: Final = lookup(name)
        if source is None or name in path:
            return frozenset()
        found: Final = _reading_functions(parse(source).script, lambda library: library_readers(library, path | {name}))
        readers[name] = found
        return found

    return bool(_reading_functions(parse(source_code).script, lambda library: library_readers(library, frozenset())))


def _no_library(_name: str) -> Optional[str]:
    return None


def _reading_functions(script: "ast.Script", library_readers: Callable[[str], frozenset[str]]) -> frozenset[str]:
    """The names of the script's functions that call `tts.say`, directly, through its other functions, or through the
    reading functions of its imports (`library_readers` by library name)."""
    from chatbot2k.scripting import ast  # noqa: PLC0415 (see `reads_text_out_v3`)
    from chatbot2k.scripting.checker.walk import descendants  # noqa: PLC0415

    imports: Final = {
        (item.alias or item.library).text: library_readers(item.library.text)
        for item in script.items
        if isinstance(item, ast.ImportDeclaration)
    }
    from_libraries: Final = frozenset[str]().union(*imports.values())
    functions: Final = {item.name.text: item for item in script.items if isinstance(item, ast.FunctionDeclaration)}
    reading: Final[set[str]] = set()
    calls: Final[dict[str, set[str]]] = {}
    for name, function in functions.items():
        calls[name] = set()
        for node in descendants(function):
            if not isinstance(node, ast.Call):
                continue
            callee = node.callee
            if isinstance(callee, ast.NameReference) and callee.name.text in functions:
                calls[name].add(callee.name.text)
            elif isinstance(callee, ast.FieldAccess):
                field = callee.field.text
                target = callee.target
                owner = target.name.text if isinstance(target, ast.NameReference) else None
                if (owner == "tts" and field == "say") or (owner in imports and field in imports[owner]):
                    reading.add(name)
                elif owner not in imports and owner != "tts":
                    if field in from_libraries:  # UFCS on a library's type.
                        reading.add(name)
                    elif field in functions:  # UFCS on the script's own function.
                        calls[name].add(field)
    changed = True
    while changed:
        changed = False
        for name, called in calls.items():
            if name not in reading and called & reading:
                reading.add(name)
                changed = True
    return frozenset(reading)
