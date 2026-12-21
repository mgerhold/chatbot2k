"""Language versions of saved scripts (language v2, #327): the source code of a script is the truth, its saved AST
(`Script.script_json`) only a cache. Every AST carries the language version of the parser that wrote it
(`chatbot2k.scripting_engine.types.ast.Script.language_version`). At startup, every script whose AST is older than the
current version is compiled again from its source code, with the kinds of its triggers, and the new AST is saved.

A script that no longer compiles is disabled (`chatbot2k.database.tables.Script.compile_error`): its triggers don't
fire, other scripts can't call it, and the admin area shows the error. Saving it with code that compiles enables it
again. Its stores keep their values.

Two kinds of scripts keep their saved AST instead, as long as it is still valid, since compiling them again could
fail for reasons unrelated to the language: scripts whose source code is a URL (the bot doesn't fetch code at
startup), and scripts without triggers (only other scripts call them; the checks depend on the kinds of triggers).
"""

import json
import logging
from dataclasses import dataclass
from dataclasses import field
from typing import Final
from typing import cast
from typing import final

from pydantic import ValidationError

from chatbot2k.app_state import AppState
from chatbot2k.database.tables import Script
from chatbot2k.scripting_engine.compiler import CompileError
from chatbot2k.scripting_engine.compiler import carry_over_store_values
from chatbot2k.scripting_engine.compiler import compile_script
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.scripting_engine.types.ast import CURRENT_LANGUAGE_VERSION
from chatbot2k.scripting_engine.types.ast import Script as ScriptAst

logger: Final = logging.getLogger(__name__)


def saved_language_version(script_json: str) -> int:
    """The language version of a saved AST, without validating the AST (an outdated AST may not be valid anymore). ASTs
    from before the version existed are version 1; unreadable ones count as 0."""
    try:
        data: Final[object] = json.loads(script_json)
    except ValueError:
        return 0
    if not isinstance(data, dict):
        return 0
    version: Final[object] = cast(dict[str, object], data).get("language_version", 1)
    return version if isinstance(version, int) else 0


def is_outdated(script: Script) -> bool:
    return saved_language_version(script.script_json) < CURRENT_LANGUAGE_VERSION


def disabled_message(script_name: str, compile_error: str) -> str:
    """Why a disabled script doesn't run, e.g. for the event log or a refund."""
    return f"The script '{script_name}' is disabled because it doesn't compile anymore: {compile_error}"


@final
@dataclass
class RecompileSummary:
    """What `recompile_outdated_scripts()` did, by script name."""

    recompiled: list[str] = field(default_factory=list[str])
    kept: list[str] = field(default_factory=list[str])
    disabled: list[str] = field(default_factory=list[str])


def _is_url(source_code: str) -> bool:
    return source_code.strip().startswith(("http://", "https://"))


def _is_valid_ast(script_json: str) -> bool:
    try:
        ScriptAst.model_validate_json(script_json)
    except ValidationError:
        return False
    return True


async def recompile_outdated_scripts(app_state: AppState) -> RecompileSummary:
    """Compiles every script with an outdated AST again from its source code (see the module's documentation)."""
    database: Final = app_state.database
    summary: Final = RecompileSummary()
    for script in database.get_scripts():
        if not is_outdated(script):
            continue
        kinds = frozenset(TriggerKind(trigger.kind) for trigger in database.get_script_triggers(script.name))
        compiled = (
            None
            if _is_url(script.source_code)
            else await compile_script(script.name, script.source_code, kinds, app_state)
        )
        if compiled is not None and not isinstance(compiled, CompileError):
            database.save_recompiled_script(
                script.name,
                script_json=compiled.script_json,
                stores=carry_over_store_values(database.get_script_stores(script.name), compiled),
            )
            summary.recompiled.append(script.name)
            continue
        if (_is_url(script.source_code) or not kinds) and _is_valid_ast(script.script_json):
            summary.kept.append(script.name)
            continue
        error = (
            str(compiled)
            if compiled is not None
            else "Its code comes from a URL and its saved form is outdated. Save it again to fetch the code."
        )
        database.disable_script(script.name, compile_error=error)
        summary.disabled.append(script.name)
        logger.warning(disabled_message(script.name, error))
    if summary.recompiled or summary.disabled:
        logger.info(
            f"Compiled {len(summary.recompiled)} script(s) again for language version {CURRENT_LANGUAGE_VERSION}; "
            + f"{len(summary.disabled)} script(s) don't compile anymore and are disabled."
        )
    return summary
