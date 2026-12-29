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
import re
import unicodedata
from collections.abc import Iterable
from collections.abc import Mapping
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
from chatbot2k.roles.audiences import BROADCASTER_ONLY
from chatbot2k.roles.audiences import NO_RESTRICTION
from chatbot2k.roles.audiences import Audience
from chatbot2k.roles.audiences import BuiltinRole
from chatbot2k.roles.audiences import audience_text
from chatbot2k.roles.audiences import parse_audience
from chatbot2k.roles.audiences import role_audience
from chatbot2k.scripting import LANGUAGE_VERSION
from chatbot2k.scripting.catalogue.triggers import TriggerKind as V3TriggerKind
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.lexer import RESERVED_KEYWORDS
from chatbot2k.scripting_engine.compiler import CompileError
from chatbot2k.scripting_engine.compiler import carry_over_store_values
from chatbot2k.scripting_engine.compiler import compile_script
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.scripting_engine.types.ast import CURRENT_LANGUAGE_VERSION
from chatbot2k.scripting_engine.types.ast import Script as ScriptAst

if TYPE_CHECKING:
    # The new engine is imported where it's used: it imports much of the bot, which imports this module.
    from chatbot2k.scripting.checker.declarations import ScriptInterface
    from chatbot2k.scripting.compiled_scripts import CompiledEntry
    from chatbot2k.scripting.compiled_scripts import ScriptSettings
    from chatbot2k.scripting.compiler.program import CompiledScript
    from chatbot2k.scripting.libraries import Library
    from chatbot2k.scripting.libraries import LibrarySession
    from chatbot2k.scripting.libraries import Lookup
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


def can_run(script: Script | RewardScript) -> bool:
    """Whether the Scripts page and the editor offer the script's Run button (spec §5.3, `chatbot2k.script_run_button`):
    a new-language script that compiles, with the developer flag."""
    return is_scripting_v3_enabled() and is_new_language(script) and script.compile_error is None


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


def managed_by_alert_message(script_name: str) -> str:
    """Why a script that an alert generated (`Script.managed_by_alert_id`, #349) can't be saved or deleted here."""
    return (
        f"The script '{script_name}' is generated by an alert, so it's read-only: change the alert in the alert "
        + "editor, or convert the alert into a script there."
    )


def refuse_if_managed_by_alert(script: Optional[Script]) -> None:
    """Refuses changes to a script that an alert generated (only publishing the alert changes it). Raises
    `V3SaveError`."""
    if script is not None and script.managed_by_alert_id is not None:
        raise V3SaveError(managed_by_alert_message(script.name))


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
            case TriggerKind.CALLED:
                kinds.add(V3TriggerKind.CALLED)
    return tuple(sorted(kinds, key=list(V3TriggerKind).index))


def diagnostics_message(diagnostics: Sequence[Diagnostic]) -> str:
    """The diagnostics of a script as one text, one per line, with their positions."""
    return "\n".join(
        f"Line {diagnostic.line}, column {diagnostic.column}: {diagnostic.message}" for diagnostic in diagnostics
    )


def other_v3_trigger_kinds(
    app_state: AppState, script_name: Optional[str], edited: TriggerKind, *, called: Optional[bool] = None
) -> tuple[V3TriggerKind, ...]:
    """The new language's trigger kinds of the script's saved triggers that an editor doesn't set: all but those of the
    `edited` kind (the chat command, reward or Twitch event editor sets the triggers of its kind). None for a script
    that isn't saved yet (`script_name` `None`). `called`: the editor's "Called by scripts" setting (`None`: as
    saved)."""
    saved: Final = (
        ()
        if script_name is None
        else v3_trigger_kinds(
            trigger for trigger in app_state.database.get_script_triggers(script_name) if trigger.kind != edited
        )
    )
    if called is None:
        return saved
    return (*(kind for kind in saved if kind is not V3TriggerKind.CALLED), *((V3TriggerKind.CALLED,) if called else ()))


def is_called_by_scripts(app_state: AppState, script_name: Optional[str]) -> bool:
    """Whether the saved script has the trigger "called by scripts" (§5.8)."""
    return script_name is not None and any(
        trigger.kind == TriggerKind.CALLED for trigger in app_state.database.get_script_triggers(script_name)
    )


def save_called_trigger(app_state: AppState, script_name: str, called: Optional[bool]) -> None:
    """After a new-language script was saved: its trigger "called by scripts" as the editor set it (`None`: as
    saved)."""
    if called is not None:
        app_state.database.set_called_trigger(script_name, called=called)


def permission_choices(app_state: AppState) -> list[tuple[str, str]]:
    """The choices of a new-language script's permission setting (spec §5.9, #505 R9): (stored value, label). The
    setting holds an audience (`chatbot2k.roles.audiences.audience_text`): no restriction, one of the roles (the
    broadcaster passes them too) or the broadcaster only. The editors' permission field is fed by this list."""
    choices: Final[list[tuple[str, str]]] = [(audience_text(NO_RESTRICTION), "Everyone (no restriction)")]
    choices.extend(
        (audience_text(role_audience(role_id)), f"{name} (and the broadcaster)")
        for role_id, name in app_state.roles.role_choices()
    )
    choices.append((audience_text(BROADCASTER_ONLY), "Only the broadcaster"))
    return choices


def permission_value(app_state: AppState, stored: Optional[str]) -> str:
    """The choice of `permission_choices` that a stored permission setting is (`None`: a new script, no restriction).
    Settings saved before R9 hold a level ("viewer", "moderator", "broadcaster")."""
    return audience_text(NO_RESTRICTION if stored is None else _saved_audience(app_state, stored))


def _saved_audience(app_state: AppState, stored: str) -> Audience:
    """A saved permission setting's audience (`RoleService.setting_audience`; the roles aren't needed for no
    restriction and the broadcaster)."""
    found: Final = parse_audience(stored)
    if found is not None and found.role_id is None:
        return found
    return NO_RESTRICTION if stored == "viewer" else app_state.roles.setting_audience(stored)


def managed_names(app_state: AppState) -> dict[str, frozenset[str]]:
    """The names that exist for each name type of the new language (spec §4.2: `Asset`, `Clip`, `Template`, `Layer`),
    for checking name literals when a script is saved and in the editor's live check. Not at startup: a missing name
    is only a warning at runtime (§7.5), so deleting an asset doesn't disable the scripts that use it."""
    from chatbot2k.stage.layers import load_stage_layers  # noqa: PLC0415 (see `TYPE_CHECKING` above)
    from chatbot2k.stage.templates import template_names  # noqa: PLC0415

    database: Final = app_state.database
    return {
        "Asset": frozenset(asset.name for asset in database.get_stage_assets()),
        "Clip": frozenset(command.name for command in database.get_soundboard_commands()),
        "Template": frozenset(template_names(database)),
        "Layer": frozenset(layer.name for layer in load_stage_layers(database).layers),
    }


def _settings(
    app_state: AppState, kinds: Iterable[V3TriggerKind], *, permission: str, may_control_obs: bool
) -> ScriptSettings:
    """The settings of a saved script (its permission setting as `RoleService.setting_audience` reads it: one that
    doesn't make sense admits only the broadcaster)."""
    from chatbot2k.scripting.compiled_scripts import ScriptSettings  # noqa: PLC0415 (see `TYPE_CHECKING` above)

    audience: Final = _saved_audience(app_state, permission)
    return ScriptSettings.of(kinds, permission=audience, may_control_obs=may_control_obs)


def permission_audience(app_state: AppState, permission: str) -> Audience | str:
    """The audience of a permission setting as an editor sent it (a value of `permission_choices`, or an old level);
    why it can't be saved if it isn't one or its role doesn't exist."""
    audience: Final = parse_audience(permission)
    if audience is None:
        if permission not in ("viewer", "moderator"):
            return f"The permission setting '{permission}' is unknown."
        return _saved_audience(app_state, permission)
    if audience.role_id is not None and app_state.roles.role_name(audience.role_id) is None:
        return "The role of the permission setting doesn't exist anymore. Choose another one."
    return audience


def library_lookup(app_state: AppState) -> Lookup:
    """The libraries for imports (§5.5): the saved new-language scripts without triggers."""
    from chatbot2k.scripting.libraries import ImportRefused  # noqa: PLC0415 (see `TYPE_CHECKING` above)

    database: Final = app_state.database

    def lookup(name: str) -> str | ImportRefused | None:
        script = database.get_script(name)
        if script is None:
            return None
        if not is_new_language(script):
            return ImportRefused(f"`{name}` is written in the old scripting language, so it can't be imported")
        if database.get_script_triggers(name):
            return ImportRefused(
                f"`{name}` has triggers, so it isn't a library: only scripts without triggers can be imported"
            )
        return script.source_code

    return lookup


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
    settings: Final = _settings(
        app_state, found_kinds, permission=script.permission, may_control_obs=script.may_control_obs
    )
    compiled: Final = app_state.v3_scripts.get(script.name, script.source_code, settings, library_lookup(app_state))
    return compiled if isinstance(compiled, V3Script) else diagnostics_message(compiled)


# --- Calls between scripts (§5.8) ---

type Interfaces = dict[str, Optional[ScriptInterface]]


def callable_v3_scripts(app_state: AppState) -> Interfaces:
    """What callers see of the saved new-language scripts with the trigger "called by scripts" (§5.8), by name, for
    checking `scripts.<name>(…)` calls when saving; `None` for one that doesn't compile (calls of it aren't checked
    then: the run checks the arguments)."""
    from chatbot2k.scripting.runtime.runs import V3Script  # noqa: PLC0415 (see `TYPE_CHECKING` above)
    from chatbot2k.scripting.runtime.scripts_calls import script_interface  # noqa: PLC0415

    database: Final = app_state.database
    triggers: Final[dict[str, list[ScriptTrigger]]] = {}
    for trigger in database.get_script_triggers():
        triggers.setdefault(trigger.script_name, []).append(trigger)
    found: Final[Interfaces] = {}
    for script in database.get_scripts():
        kinds = v3_trigger_kinds(triggers.get(script.name, []))
        if not is_new_language(script) or V3TriggerKind.CALLED not in kinds:
            continue
        compiled = compiled_v3_script(app_state, script, kinds)
        found[script.name] = script_interface(compiled.signature) if isinstance(compiled, V3Script) else None
    return found


def _calls_of(name: str) -> re.Pattern[str]:
    return re.compile(rf"\bscripts\s*\.\s*{re.escape(name)}\b")


_SCRIPT_NAME: Final = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*")


def script_name_problem(name: str) -> Optional[str]:
    """Why `name` can't be a new new-language script's name (`scripts.<name>(…)`, §5.8); `None` if it can."""
    if not _SCRIPT_NAME.fullmatch(name):
        return (
            "A script name is snake_case: lowercase letters, digits and single underscores, starting with a letter "
            + "(e.g. give_points)."
        )
    if name == "call":
        return "The name call is taken: scripts.call(name) runs a script by a computed name."
    if name in RESERVED_KEYWORDS:
        return f"The name {name} is a keyword of the scripting language."
    return None


def suggested_script_name(text: str) -> str:
    """A snake_case script name for a command or reward name (the editor suggests it), e.g. `Give Points!` →
    `give_points`."""
    ascii_text: Final = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()  # `Ü` → `U`.
    words: Final = re.findall(r"[a-z0-9]+", ascii_text.lower())
    name = "_".join(words) or "script"
    if name[0].isdigit():
        name = f"script_{name}"
    return name if script_name_problem(name) is None else f"{name}_script"


def callers_of(app_state: AppState, name: str) -> list[str]:
    """The saved new-language scripts whose code calls the script `name` (`scripts.<name>(…)`), by name."""
    calls: Final = _calls_of(name)
    return [
        script.name
        for script in app_state.database.get_scripts()
        if script.name != name and is_new_language(script) and calls.search(script.source_code)
    ]


def _with_own(interfaces: Interfaces, name: str) -> Interfaces:
    """The interfaces as `name`'s code sees them: a script calling itself isn't checked."""
    return {**interfaces, name: None} if name in interfaces else interfaces


def _broken_callers(app_state: AppState, name: str, before: Interfaces, after: Interfaces) -> list[BrokenImporter]:
    """The scripts with triggers that call `name`, compile with the interfaces `before` and wouldn't anymore with
    `after` (the script's new signature, or without it when it loses the trigger "called by scripts")."""
    from chatbot2k.scripting.compiled_scripts import compile_entry  # noqa: PLC0415 (see `TYPE_CHECKING` above)
    from chatbot2k.scripting.runtime.runs import V3Script  # noqa: PLC0415

    database: Final = app_state.database
    broken: Final[list[BrokenImporter]] = []
    for caller in callers_of(app_state, name):
        script = database.get_script(caller)
        kinds = v3_trigger_kinds(database.get_script_triggers(caller))
        if script is None or not kinds:  # Libraries' calls are checked when they run.
            continue
        settings = _settings(app_state, kinds, permission=script.permission, may_control_obs=script.may_control_obs)
        session = app_state.v3_scripts.session(library_lookup(app_state))
        now = compile_entry(caller, script.source_code, settings, session=session, scripts=_with_own(before, caller))
        if not isinstance(now.compiled, V3Script):  # Already broken: not because of this script.
            continue
        then = compile_entry(caller, script.source_code, settings, session=session, scripts=_with_own(after, caller))
        if not isinstance(then.compiled, V3Script):
            broken.append(BrokenImporter(name=caller, diagnostics=then.compiled))
    return broken


def _refuse_broken_callers(broken: Sequence[BrokenImporter]) -> None:
    if broken:
        one: Final = len(broken) == 1
        lines = [f"Saving would break {'this script, which calls' if one else 'these scripts, which call'} it:"]
        lines += [f"{item.name}: {diagnostics_message(item.diagnostics)}" for item in broken]
        raise V3SaveError("\n".join(lines), broken_callers=broken)


def refuse_if_called(app_state: AppState, name: str) -> None:
    """Before a script loses its trigger "called by scripts" with its last other trigger (it's deleted): refused if a
    script calls it (§5.8). Raises `V3SaveError`."""
    callers: Final = [caller for caller in callers_of(app_state, name) if app_state.database.get_script(caller)]
    if callers:
        raise V3SaveError(
            f"The script '{name}' can't be deleted: {', '.join(callers)} "
            + f"{'calls' if len(callers) == 1 else 'call'} it."
        )


def remove_v3_triggers(app_state: AppState, name: str, kind: TriggerKind) -> bool:
    """Removes the script's triggers of `kind` (and the script, if it has no others). A new-language script that would
    only keep the trigger "called by scripts" loses it too, so it's deleted (no editor shows such a script yet); that
    is refused if a script calls it, and so is removing the triggers of a script an alert generated (#349). Returns
    whether it had triggers of `kind`. Raises `V3SaveError`."""
    database: Final = app_state.database
    script: Final = database.get_script(name)
    refuse_if_managed_by_alert(script)
    remaining: Final = {trigger.kind for trigger in database.get_script_triggers(name) if trigger.kind != kind}
    orphaned: Final = script is not None and is_new_language(script) and remaining == {TriggerKind.CALLED}
    if orphaned:
        refuse_if_called(app_state, name)
    removed: Final = database.remove_triggers(name, kind)
    if removed and orphaned:
        database.remove_triggers(name, TriggerKind.CALLED)
    return removed


async def recompile_v3_scripts(app_state: AppState) -> RecompileSummary:
    """At startup, with the developer flag: compiles every new-language script from its source (and caches it), the
    libraries first. One that doesn't compile anymore is disabled, one that was disabled and compiles again is
    enabled."""
    from chatbot2k.scripting.libraries import BrokenLibrary  # noqa: PLC0415 (see `TYPE_CHECKING` above)

    summary: Final = RecompileSummary()
    if not is_scripting_v3_enabled():
        return summary
    database: Final = app_state.database

    def update(script: Script, compile_error: Optional[str]) -> None:
        if compile_error is not None:
            if script.compile_error != compile_error:
                database.disable_script(script.name, compile_error=compile_error)
                logger.warning(disabled_message(script.name, compile_error))
            summary.disabled.append(script.name)
            return
        if script.compile_error is not None:
            database.enable_script(script.name)
        summary.recompiled.append(script.name)

    scripts: Final = [script for script in database.get_scripts() if is_new_language(script)]
    with_kinds: Final = [(script, v3_trigger_kinds(database.get_script_triggers(script.name))) for script in scripts]
    session: Final = app_state.v3_scripts.session(library_lookup(app_state))
    for script, kinds in with_kinds:
        if not kinds:
            library = session.library(script.name)
            update(script, diagnostics_message(library.diagnostics) if isinstance(library, BrokenLibrary) else None)
    session.commit()
    for script, kinds in with_kinds:
        if kinds:
            compiled = compiled_v3_script(app_state, script, kinds)
            update(script, compiled if isinstance(compiled, str) else None)
    if summary.disabled:
        logger.info(f"{len(summary.disabled)} new-language script(s) don't compile and are disabled.")
    return summary


@final
@dataclass(frozen=True, kw_only=True)
class BrokenImporter:
    """A script that imports a library (directly or not) and wouldn't compile with the library's new version."""

    name: str
    diagnostics: tuple[Diagnostic, ...]


@final
class V3SaveError(Exception):
    """A new-language script can't be saved; the message says why (e.g. its diagnostics, one per line). For the editor:
    the script's `diagnostics`, and the importers (§5.5) and callers (§5.8) that saving it would break."""

    def __init__(
        self,
        message: str,
        *,
        diagnostics: Sequence[Diagnostic] = (),
        broken_importers: Sequence[BrokenImporter] = (),
        broken_callers: Sequence[BrokenImporter] = (),
    ) -> None:
        super().__init__(message)
        self.diagnostics: Final = tuple(diagnostics)
        self.broken_importers: Final = tuple(broken_importers)
        self.broken_callers: Final = tuple(broken_callers)  # Scripts that call it (`scripts.<name>`, §5.8).


@final
@dataclass(frozen=True, kw_only=True)
class CheckedV3Script:
    """A new-language script that `check_v3_script` found fine, ready for `store_v3_script`: the script (or library)
    and its importers, compiled against it."""

    name: str
    source_code: str
    settings: ScriptSettings
    compiled: V3Script | Library
    entry: Optional[CompiledEntry]  # For a script with triggers: its cache entry.
    session: LibrarySession  # The libraries compiled against the new code.
    importers: tuple[CompiledEntry | Library, ...] = ()  # Compiled against it, with their names.
    importer_names: tuple[str, ...] = ()


def check_v3_script(
    app_state: AppState,
    name: str,
    source_code: str,
    kinds: Iterable[V3TriggerKind],
    *,
    permission: Optional[str] = None,
    may_control_obs: Optional[bool] = None,
    library: bool = False,
    alert: Optional[str] = None,
    extra_names: Optional[Mapping[str, Iterable[str]]] = None,
) -> CheckedV3Script:
    """Checks a new-language script's code and settings for the trigger kinds it will have, before it is saved (and in
    the editor's live check), with the names that exist (`managed_names`, plus `extra_names`: names that will exist
    when it's saved); with `library`, it's a library (no trigger kinds). Settings that are `None` stay as saved; for a
    script that isn't saved yet (no row with the name), they are the defaults (no restriction, no OBS). Saving an
    existing row (with any language version) makes it a new-language script. A script an alert generated is
    read-only: only that alert's publishing (`alert`, its ID) may save it (#349). Every script that imports it
    (directly or not) is compiled against the new code; if one that compiles now wouldn't anymore, saving is refused
    with the list (§5.5). Raises `V3SaveError`."""
    from chatbot2k.scripting.compiled_scripts import ScriptSettings  # noqa: PLC0415
    from chatbot2k.scripting.compiled_scripts import compile_entry  # noqa: PLC0415 (see `TYPE_CHECKING` above)
    from chatbot2k.scripting.libraries import BrokenLibrary  # noqa: PLC0415
    from chatbot2k.scripting.libraries import ImportRefused  # noqa: PLC0415
    from chatbot2k.scripting.runtime.runs import V3Script  # noqa: PLC0415
    from chatbot2k.scripting.runtime.scripts_calls import script_interface  # noqa: PLC0415

    if not is_scripting_v3_enabled():
        raise V3SaveError(FLAG_NEEDED)
    script: Final = app_state.database.get_script(name)
    if script is None or script.managed_by_alert_id != alert:
        refuse_if_managed_by_alert(script)
    audience: Final = (
        permission_audience(app_state, permission)
        if permission is not None
        else _saved_audience(app_state, script.permission)
        if script is not None
        else NO_RESTRICTION
    )
    if isinstance(audience, str):
        raise V3SaveError(audience)
    may_control_obs_: Final = (
        may_control_obs if may_control_obs is not None else script is not None and script.may_control_obs
    )
    settings: Final = ScriptSettings.of(kinds, permission=audience, may_control_obs=may_control_obs_)
    if library and settings.kinds:
        raise V3SaveError("A library can't have triggers.")
    if not library and not settings.kinds:
        raise V3SaveError("The script needs a trigger.")
    saved: Final = library_lookup(app_state)
    refusal: Final = ImportRefused(
        f"`{name}` has triggers, so it isn't a library: only scripts without triggers can be imported"
    )

    def lookup(library: str) -> str | ImportRefused | None:
        if library != name:
            return saved(library)
        return refusal if settings.kinds else source_code

    session: Final = app_state.v3_scripts.session(lookup)
    entry: Optional[CompiledEntry] = None
    compiled: V3Script | Library
    if settings.kinds:
        before = callable_v3_scripts(app_state)
        callable_ = V3TriggerKind.CALLED in settings.kinds
        others = {other: interface for other, interface in before.items() if other != name}
        names = managed_names(app_state)
        if extra_names is not None:
            names = {kind: names.get(kind, frozenset()) | frozenset(extra_names.get(kind, ())) for kind in names}
        entry = compile_entry(
            name,
            source_code,
            settings,
            managed_names=names,
            session=session,
            scripts={**others, name: None} if callable_ else others,
        )
        if not isinstance(entry.compiled, V3Script):
            raise V3SaveError(diagnostics_message(entry.compiled), diagnostics=entry.compiled)
        compiled = entry.compiled
        if name in before or callable_:  # §5.8: a changed signature or a removed trigger mustn't break callers.
            after = {**others, name: script_interface(compiled.signature)} if callable_ else others
            _refuse_broken_callers(_broken_callers(app_state, name, before, after))
    else:
        checked = session.check_library(name, source_code)
        if isinstance(checked, BrokenLibrary):
            raise V3SaveError(diagnostics_message(checked.diagnostics), diagnostics=checked.diagnostics)
        compiled = checked
    names, importers = _compile_importers(app_state, name, session)
    return CheckedV3Script(
        name=name,
        source_code=source_code,
        settings=settings,
        compiled=compiled,
        entry=entry,
        session=session,
        importers=importers,
        importer_names=names,
    )


def _import_graph(app_state: AppState) -> dict[str, tuple[str, ...]]:
    """The libraries each saved new-language script imports, by script name."""
    from chatbot2k.scripting.libraries import imported_names  # noqa: PLC0415 (see `TYPE_CHECKING` above)
    from chatbot2k.scripting.parser import parse  # noqa: PLC0415

    return {
        script.name: imported_names(parse(script.source_code).script)
        for script in app_state.database.get_scripts()
        if is_new_language(script)
    }


def scripts_using_role(app_state: AppState, key: str) -> list[str]:
    """The saved new-language scripts (libraries included) that use the role with this key, by name: their code
    mentions it (`Role::<key>`), or their permission setting holds it (R9). Renaming the key of a role or deleting a
    role is refused while any uses it (#505, N6). Read from the saved sources and settings, like the imports (also of
    scripts that are disabled because they don't compile)."""
    from chatbot2k.scripting.parser import parse  # noqa: PLC0415 (see `TYPE_CHECKING` above)
    from chatbot2k.scripting.rules import mentioned_roles  # noqa: PLC0415

    database: Final = app_state.database
    role_id: Final = next((role.id for role in database.get_roles() if role.key == key), None)
    # A setting saved before R9 as "moderator" holds the Moderators role (`RoleService.level_audience`).
    held: Final = {audience_text(role_audience(role_id))} if role_id is not None else set[str]()
    if key == BuiltinRole.MODERATORS.value:
        held.add("moderator")

    def uses(script: Script) -> bool:
        if script.permission in held:
            return True
        return key in mentioned_roles(parse(script.source_code).script)

    return sorted(
        script.name for script in app_state.database.get_scripts() if is_new_language(script) and uses(script)
    )


def importers_of(app_state: AppState, name: str, *, transitive: bool = False) -> list[str]:
    """The saved scripts that import the library `name` (with `transitive`, also through other libraries), by name."""
    graph: Final = _import_graph(app_state)
    found: Final[set[str]] = set()
    todo: Final = [name]
    while todo:
        library = todo.pop()
        for importer, imports in graph.items():
            if library in imports and importer not in found and importer != name:
                found.add(importer)
                if transitive:
                    todo.append(importer)
    return sorted(found)


def _compile_importers(
    app_state: AppState, name: str, session: LibrarySession
) -> tuple[tuple[str, ...], tuple[CompiledEntry | Library, ...]]:
    """Compiles every script that imports `name` (directly or not) in `session` (which has the new code). Raises
    `V3SaveError` with those that compile now but wouldn't anymore."""
    from chatbot2k.scripting.compiled_scripts import compile_entry  # noqa: PLC0415 (see `TYPE_CHECKING` above)
    from chatbot2k.scripting.libraries import BrokenLibrary  # noqa: PLC0415
    from chatbot2k.scripting.libraries import Library  # noqa: PLC0415
    from chatbot2k.scripting.runtime.runs import V3Script  # noqa: PLC0415

    database: Final = app_state.database
    current: Final = app_state.v3_scripts.session(library_lookup(app_state))
    names: Final[list[str]] = []
    compiled: Final[list[CompiledEntry | Library]] = []
    broken: Final[list[BrokenImporter]] = []
    for importer in importers_of(app_state, name, transitive=True):
        script = database.get_script(importer)
        if script is None:
            continue
        kinds = v3_trigger_kinds(database.get_script_triggers(importer))
        if not kinds:
            before = current.library(importer)
            after = session.library(importer)
            if isinstance(after, Library):
                names.append(importer)
                compiled.append(after)
            elif isinstance(before, Library) and isinstance(after, BrokenLibrary):
                broken.append(BrokenImporter(name=importer, diagnostics=after.diagnostics))
            continue
        settings = _settings(app_state, kinds, permission=script.permission, may_control_obs=script.may_control_obs)
        entry = compile_entry(importer, script.source_code, settings, session=session)
        if isinstance(entry.compiled, V3Script):
            names.append(importer)
            compiled.append(entry)
        elif isinstance(compiled_v3_script(app_state, script, kinds), V3Script):
            broken.append(BrokenImporter(name=importer, diagnostics=entry.compiled))
    if broken:
        lines = [f"Saving would break {'this script' if len(broken) == 1 else 'these scripts'}, which import it:"]
        lines += [f"{item.name}: {diagnostics_message(item.diagnostics)}" for item in broken]
        raise V3SaveError("\n".join(lines), broken_importers=broken)
    return tuple(names), tuple(compiled)


def store_v3_script(app_state: AppState, checked: CheckedV3Script, *, is_code_public: Optional[bool] = None) -> None:
    """Saves a checked new-language script (the caller saves its triggers): its code and settings, as language
    version 3, enabled; its stores keep their values unless their type changed (`save_stores`); its compiled form is
    cached, and so are those of its importers, which were compiled against it (their stores are saved again too:
    a store's type may hold the library's types). The source is saved as typed (spec §2.2: saving never reformats).
    Raises `KeyError`."""
    from chatbot2k.scripting.compiled_scripts import CompiledEntry  # noqa: PLC0415 (see `TYPE_CHECKING` above)
    from chatbot2k.scripting.stores import save_stores  # noqa: PLC0415

    database: Final = app_state.database
    name: Final = checked.name
    database.save_v3_script(
        name,
        source_code=checked.source_code,
        permission=audience_text(checked.settings.permission),
        may_control_obs=checked.settings.may_control_obs,
        is_code_public=is_code_public,
    )
    checked.session.commit()
    save_stores(app_state.live_stores, database, _compiled_script(checked.compiled))
    if checked.entry is not None:
        app_state.v3_scripts.put(name, checked.entry)
        app_state.v3_scripts.libraries.forget(name)  # It may have been a library before.
    else:
        app_state.v3_scripts.forget_entry(name)  # It may have been a script with triggers before.
    for importer, compiled in zip(checked.importer_names, checked.importers, strict=True):
        if isinstance(compiled, CompiledEntry):
            app_state.v3_scripts.put(importer, compiled)
        save_stores(app_state.live_stores, database, _compiled_script(compiled))


def _compiled_script(compiled: V3Script | Library | CompiledEntry) -> CompiledScript:
    """The compiled form of a script, a library or a cache entry (of a script that compiled)."""
    from chatbot2k.scripting.compiled_scripts import CompiledEntry  # noqa: PLC0415 (see `TYPE_CHECKING` above)

    found: Final = compiled.compiled if isinstance(compiled, CompiledEntry) else compiled
    if isinstance(found, tuple):
        raise TypeError("a script with errors has no compiled form")
    return found.compiled


def save_v3_script(  # noqa: PLR0913
    app_state: AppState,
    name: str,
    source_code: str,
    kinds: Iterable[V3TriggerKind],
    *,
    permission: Optional[str] = None,
    may_control_obs: Optional[bool] = None,
    is_code_public: Optional[bool] = None,
    library: bool = False,
) -> V3Script | Library:
    """`check_v3_script`, then `store_v3_script` (the script's row must exist). Raises `V3SaveError` and `KeyError`."""
    checked: Final = check_v3_script(
        app_state, name, source_code, kinds, permission=permission, may_control_obs=may_control_obs, library=library
    )
    store_v3_script(app_state, checked, is_code_public=is_code_public)
    return checked.compiled


def delete_v3_library(app_state: AppState, name: str) -> None:
    """Deletes a new-language library, unless scripts import it: then deleting is refused with their names (§5.5).
    Raises `V3SaveError`."""
    importers: Final = importers_of(app_state, name)
    if importers:
        raise V3SaveError(
            f"The library '{name}' can't be deleted: {', '.join(importers)} "
            + f"{'imports' if len(importers) == 1 else 'import'} it."
        )
    script: Final = app_state.database.get_script(name)
    app_state.database.remove_script(name)
    forget_deleted_script(app_state, script)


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
