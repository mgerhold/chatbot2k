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

**New-language scripts** (#491, `Script.language_version` 3; the current language is version 2, whose ASTs carry a
version of their own) keep no compiled form in the database: the source, the settings and the language version are
the truth. Their compiled form is rebuilt from the source and cached in memory (`AppState.v3_scripts`,
`chatbot2k.scripting.compiled_scripts`): when they are saved (`save_v3_script`), at startup (`recompile_v3_scripts`,
which disables the ones that don't compile anymore, as above, and enables the ones that compile again) and whenever
the cache entry no longer fits. Until the switch-over, they are reachable only with the developer flag
`CHATBOT2K_SCRIPTING_V3` (`chatbot2k.config.is_scripting_v3_enabled`): without it, their triggers don't fire, they can't
be saved, and nothing else about them changes.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field
from typing import TYPE_CHECKING
from typing import Final
from typing import Optional
from typing import cast
from typing import final

from pydantic import ValidationError

from chatbot2k.app_state import AppState
from chatbot2k.config import is_scripting_v3_enabled
from chatbot2k.database.tables import RewardScript
from chatbot2k.database.tables import Script
from chatbot2k.database.tables import ScriptTrigger
from chatbot2k.scripting import LANGUAGE_VERSION
from chatbot2k.scripting.catalogue.triggers import TriggerKind as V3TriggerKind
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting_engine.compiler import CompileError
from chatbot2k.scripting_engine.compiler import carry_over_store_values
from chatbot2k.scripting_engine.compiler import compile_script
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.scripting_engine.types.ast import CURRENT_LANGUAGE_VERSION
from chatbot2k.scripting_engine.types.ast import Script as ScriptAst

if TYPE_CHECKING:
    # The new engine is imported where it's used: it imports much of the bot, which imports this module.
    from chatbot2k.scripting.compiled_scripts import ScriptSettings
    from chatbot2k.scripting.runtime.runs import V3Script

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


def is_new_language(script: Script | RewardScript) -> bool:
    """Whether the script is written in the new language (#491), see the module's documentation."""
    return script.language_version >= LANGUAGE_VERSION


def is_outdated(script: Script) -> bool:
    return not is_new_language(script) and saved_language_version(script.script_json) < CURRENT_LANGUAGE_VERSION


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
        if not is_outdated(script):  # Also new-language scripts (`recompile_v3_scripts`).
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


# --- New-language scripts ---

# Why a new-language script doesn't run or can't be saved without the developer flag.
FLAG_NEEDED: Final = (
    "This script is written in the new scripting language, which needs the developer flag CHATBOT2K_SCRIPTING_V3."
)


def v3_trigger_kinds(triggers: Iterable[ScriptTrigger]) -> tuple[V3TriggerKind, ...]:
    """The new language's trigger kinds of the script's triggers (a Twitch event trigger has its event's kind)."""
    kinds: Final[set[V3TriggerKind]] = set()
    for trigger in triggers:
        match TriggerKind(trigger.kind):
            case TriggerKind.COMMAND:
                kinds.add(V3TriggerKind.COMMAND)
            case TriggerKind.REWARD:
                kinds.add(V3TriggerKind.REWARD)
            case TriggerKind.EVENT:
                if trigger.argument in V3TriggerKind:
                    kinds.add(V3TriggerKind(trigger.argument))
    return tuple(sorted(kinds, key=list(V3TriggerKind).index))


def diagnostics_message(diagnostics: Sequence[Diagnostic]) -> str:
    """The diagnostics of a script as one text, one per line, with their positions."""
    return "\n".join(
        f"Line {diagnostic.line}, column {diagnostic.column}: {diagnostic.message}" for diagnostic in diagnostics
    )


def _settings(kinds: Iterable[V3TriggerKind], *, permission: str, may_control_obs: bool) -> ScriptSettings | str:
    from chatbot2k.scripting.compiled_scripts import ScriptSettings  # noqa: PLC0415 (see `TYPE_CHECKING` above)
    from chatbot2k.scripting.runtime.runs import Permission  # noqa: PLC0415

    try:
        permission_: Final = Permission(permission)
    except ValueError:
        return f"The permission setting '{permission}' is unknown."
    return ScriptSettings.of(kinds, permission=permission_, may_control_obs=may_control_obs)


def compiled_v3_script(
    app_state: AppState, script: Script, kinds: Optional[Iterable[V3TriggerKind]] = None
) -> V3Script | str:
    """The compiled form of a saved new-language script (from the cache if it fits), or why it doesn't compile.
    `kinds`: the kinds of its triggers (`None`: as saved)."""
    from chatbot2k.scripting.runtime.runs import V3Script  # noqa: PLC0415 (see `TYPE_CHECKING` above)

    found_kinds: Final = (
        v3_trigger_kinds(app_state.database.get_script_triggers(script.name)) if kinds is None else tuple(kinds)
    )
    if not found_kinds:
        return "The script has no triggers."
    settings: Final = _settings(found_kinds, permission=script.permission, may_control_obs=script.may_control_obs)
    if isinstance(settings, str):
        return settings
    compiled: Final = app_state.v3_scripts.get(script.name, script.source_code, settings)
    return compiled if isinstance(compiled, V3Script) else diagnostics_message(compiled)


async def recompile_v3_scripts(app_state: AppState) -> RecompileSummary:
    """At startup, with the developer flag: compiles every new-language script with triggers from its source (and
    caches it). One that doesn't compile anymore is disabled, one that was disabled and compiles again is enabled."""
    summary: Final = RecompileSummary()
    if not is_scripting_v3_enabled():
        return summary
    database: Final = app_state.database
    for script in database.get_scripts():
        if not is_new_language(script):
            continue
        kinds = v3_trigger_kinds(database.get_script_triggers(script.name))
        if not kinds:
            summary.kept.append(script.name)  # Libraries come with PR 17.
            continue
        compiled = compiled_v3_script(app_state, script, kinds)
        if isinstance(compiled, str):
            if script.compile_error != compiled:
                database.disable_script(script.name, compile_error=compiled)
                logger.warning(disabled_message(script.name, compiled))
            summary.disabled.append(script.name)
            continue
        if script.compile_error is not None:
            database.enable_script(script.name)
        summary.recompiled.append(script.name)
    if summary.disabled:
        logger.info(f"{len(summary.disabled)} new-language script(s) don't compile and are disabled.")
    return summary


@final
class V3SaveError(Exception):
    """A new-language script can't be saved; the message says why (e.g. its diagnostics, one per line)."""


@final
@dataclass(frozen=True, kw_only=True)
class CheckedV3Script:
    """A new-language script that `check_v3_script` found fine, ready for `store_v3_script`."""

    source_code: str
    settings: ScriptSettings
    compiled: V3Script


def check_v3_script(
    app_state: AppState,
    name: str,
    source_code: str,
    kinds: Iterable[V3TriggerKind],
    *,
    permission: Optional[str] = None,
    may_control_obs: Optional[bool] = None,
) -> CheckedV3Script:
    """Checks a new-language script's code and settings (`None`: as saved) for the trigger kinds it will have, before
    it is saved. The script's row must exist (with any language version: saving makes it a new-language script).
    Raises `V3SaveError` and `KeyError`."""
    from chatbot2k.scripting.compiled_scripts import compile_v3  # noqa: PLC0415 (see `TYPE_CHECKING` above)
    from chatbot2k.scripting.runtime.runs import V3Script  # noqa: PLC0415

    script: Final = app_state.database.get_script(name)
    if script is None:
        raise KeyError(name)
    if not is_scripting_v3_enabled():
        raise V3SaveError(FLAG_NEEDED)
    permission_: Final = script.permission if permission is None else permission
    may_control_obs_: Final = script.may_control_obs if may_control_obs is None else may_control_obs
    settings: Final = _settings(kinds, permission=permission_, may_control_obs=may_control_obs_)
    if isinstance(settings, str):
        raise V3SaveError(settings)
    if not settings.kinds:
        raise V3SaveError("The script needs a trigger.")
    compiled: Final = compile_v3(name, source_code, settings)
    if not isinstance(compiled, V3Script):
        raise V3SaveError(diagnostics_message(compiled))
    return CheckedV3Script(source_code=source_code, settings=settings, compiled=compiled)


def store_v3_script(app_state: AppState, checked: CheckedV3Script, *, is_code_public: Optional[bool] = None) -> None:
    """Saves a checked new-language script (the caller saves its triggers): its code and settings, as language
    version 3, enabled; its stores keep their values unless their type changed (`save_stores`); its compiled form is
    cached. The source is saved as typed (spec §2.2: saving never reformats). Raises `KeyError`."""
    from chatbot2k.scripting.compiled_scripts import cache_key  # noqa: PLC0415 (see `TYPE_CHECKING` above)
    from chatbot2k.scripting.stores import save_stores  # noqa: PLC0415

    database: Final = app_state.database
    name: Final = checked.compiled.name
    database.save_v3_script(
        name,
        source_code=checked.source_code,
        permission=checked.settings.permission.value,
        may_control_obs=checked.settings.may_control_obs,
        is_code_public=is_code_public,
    )
    save_stores(app_state.live_stores, database, checked.compiled.compiled)
    app_state.v3_scripts.put(name, cache_key(checked.source_code, checked.settings), checked.compiled)


def save_v3_script(  # noqa: PLR0913
    app_state: AppState,
    name: str,
    source_code: str,
    kinds: Iterable[V3TriggerKind],
    *,
    permission: Optional[str] = None,
    may_control_obs: Optional[bool] = None,
    is_code_public: Optional[bool] = None,
) -> V3Script:
    """`check_v3_script`, then `store_v3_script`. Raises `V3SaveError` and `KeyError`."""
    checked: Final = check_v3_script(
        app_state, name, source_code, kinds, permission=permission, may_control_obs=may_control_obs
    )
    store_v3_script(app_state, checked, is_code_public=is_code_public)
    return checked.compiled


def forget_deleted_script(app_state: AppState, script: Optional[Script | RewardScript]) -> None:
    """After a script may have been deleted (e.g. with its last trigger; `script` as it was before): if it was a
    new-language script and is gone, its live stores and its compiled form are forgotten too (its rows went with
    it)."""
    if script is None or not is_new_language(script):
        return
    name: Final = script.script_name if isinstance(script, RewardScript) else script.name
    if app_state.database.get_script(name) is None:
        app_state.live_stores.forget_script(name)
        app_state.v3_scripts.forget(name)
