"""Runs of other scripts (spec §5.8): `scripts.<name>(…)`, `spawn scripts.<name>(…)` and `scripts.call(name)`.

Only new-language scripts with the trigger "called by scripts" can be called (`callable_script`); a script that is
switched off or doesn't compile can't. The call starts a **separate run** of the script with `run_v3_script()`, as
if triggered: in the script's own lane with its run mode (not in test runs, which start at once), with its own
budgets, one call level deeper than the caller, in the caller's run tree (its caller, platform, origin, effects with the
chat message limit, signals). The run checks the called script's own permission setting against the user who started
the run tree (`run.caller()`; trees started by events or rewards count as permitted) and the bounds of computed
arguments.

The caller gets a `RunResult`: `Finished`; `Failed(error)` (the run failed, or the script can't be called);
`Dropped(reason)` (its lane dropped it, or it was cancelled when the lane was cleared); `Rejected(reason)` (the run
tree's user may not run it, or an argument is out of bounds). A spawned call doesn't wait; anything but `Finished` is
logged.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING
from typing import Final

from chatbot2k.app_state import AppState
from chatbot2k.lanes import lane_ticket
from chatbot2k.script_switch import switched_off_message
from chatbot2k.script_versions import compiled_v3_script
from chatbot2k.script_versions import disabled_message
from chatbot2k.script_versions import is_new_language
from chatbot2k.script_versions import v3_trigger_kinds
from chatbot2k.scripting.builtins.host import Origin
from chatbot2k.scripting.catalogue.records import BUILTIN_ENUMS
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.checker.declarations import CalledParameter
from chatbot2k.scripting.checker.declarations import ScriptInterface
from chatbot2k.scripting.checker.types import ListType
from chatbot2k.scripting.checker.types import OptionType
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.spawn import JournalKind
from chatbot2k.scripting.runtime.values import EnumValue
from chatbot2k.scripting.runtime.values import variant_value

if TYPE_CHECKING:
    from chatbot2k.scripting.arguments import CommandSignature
    from chatbot2k.scripting.runtime.bot_host import BotHost
    from chatbot2k.scripting.runtime.runs import V3RunResult
    from chatbot2k.scripting.runtime.runs import V3Script

logger: Final = logging.getLogger(__name__)

_RUN_RESULT: Final = BUILTIN_ENUMS["RunResult"]
FINISHED: Final = variant_value(_RUN_RESULT, "Finished")


def failed(error: str) -> EnumValue:
    return variant_value(_RUN_RESULT, "Failed", (error,))


def dropped(reason: str) -> EnumValue:
    return variant_value(_RUN_RESULT, "Dropped", (reason,))


def rejected(reason: str) -> EnumValue:
    return variant_value(_RUN_RESULT, "Rejected", (reason,))


def script_interface(signature: CommandSignature) -> ScriptInterface:
    """What callers see of a script's `main` (`scripts.<name>(…)`): its command parameters as typed values."""
    parameters: Final[list[CalledParameter]] = []
    for argument in signature.arguments:
        type_ = ListType(argument.type) if argument.rest else argument.type
        bounds = (
            None if argument.bounds is None else (argument.bounds.low, argument.bounds.high, argument.bounds.inclusive)
        )
        parameters.append(
            CalledParameter(name=argument.name, type=OptionType(type_) if argument.optional else type_, bounds=bounds)
        )
    return ScriptInterface(parameters=tuple(parameters))


def callable_script(app_state: AppState, name: str) -> V3Script | str:
    """The compiled script `name` if other scripts can call it; otherwise why not."""
    script: Final = app_state.database.get_script(name)
    if script is None:
        return f"There is no script '{name}'."
    if not is_new_language(script):
        return f"The script '{name}' is written in the old scripting language, so new-language scripts can't call it."
    kinds: Final = v3_trigger_kinds(app_state.database.get_script_triggers(name))
    if TriggerKind.CALLED not in kinds:
        return f"The script '{name}' doesn't have the trigger “called by scripts”."
    if script.is_switched_off:
        return switched_off_message(name)
    if script.compile_error is not None:
        return disabled_message(name, script.compile_error)
    compiled: Final = compiled_v3_script(app_state, script, kinds)
    if isinstance(compiled, str):
        return disabled_message(name, compiled)
    return compiled


def _result_of(result: V3RunResult) -> EnumValue:
    if result.dropped is not None:
        return dropped(result.error or result.dropped.value)
    if result.refused is not None:
        return rejected(result.refused)
    if result.error is not None:
        return failed(result.error)
    return FINISHED


async def _run(
    app_state: AppState, host: BotHost, run: Run, name: str, arguments: tuple[object, ...], *, spawned: bool
) -> EnumValue:
    # Imported here: `runs` imports the host, which imports this module where it's used.
    from chatbot2k.scripting.runtime.runs import CalledStart  # noqa: PLC0415
    from chatbot2k.scripting.runtime.runs import ChatTargets  # noqa: PLC0415
    from chatbot2k.scripting.runtime.runs import run_v3_script  # noqa: PLC0415

    tree: Final = host.tree
    what: Final = f"`{'spawn ' if spawned else ''}scripts.{name}(…)`"
    tree.record(JournalKind.CALLED, what, host.script_name)
    script: Final = callable_script(app_state, name)
    if isinstance(script, str):
        return _journaled(host, what, failed(script), spawned=spawned)
    effects: Final = tree.run_effects()
    test: Final = tree.origin in (Origin.TEST_PREVIEW, Origin.TEST_ON_STREAM)
    caller: Final = tree.caller
    result: Final = await run_v3_script(
        app_state,
        script,
        CalledStart(script=host.script_name, caller=caller, platform=tree.platform, arguments=arguments),
        targets=ChatTargets(send=effects.send_chat_message),
        effects=effects,
        origin=tree.origin,
        lane=None
        if test
        else lane_ticket(
            app_state.lanes,
            app_state.database,
            name,
            trigger=f"Called by “{host.script_name}”",
            user=None if caller is None else str(caller[4]),
        ),
        tree=tree,
        parent=host,
        depth=0 if spawned else run.depth + 1,
        generation=run.generation + 1 if spawned else run.generation,
    )
    return _journaled(host, what, _result_of(result), spawned=spawned)


def _journaled(host: BotHost, what: str, result: EnumValue, *, spawned: bool) -> EnumValue:
    """A waited-for call's result goes into the journal (a spawned one's only if it failed, `spawn_script`)."""
    if not spawned:
        reason: Final = f"({result[0]})" if result else ""
        host.tree.record(
            JournalKind.CALL_RESULT, f"{what} returns `RunResult::{result.variant.name}`{reason}", host.script_name
        )
    return result


def _needs_arguments(script: V3Script) -> bool:
    return any(not argument.optional for argument in script.signature.arguments)


async def call_script(
    app_state: AppState, host: BotHost, run: Run, name: str, arguments: tuple[object, ...], *, computed: bool
) -> EnumValue:
    """`scripts.<name>(…)`, or `scripts.call(name)` (`computed`: only scripts without command arguments)."""
    if computed:
        script = callable_script(app_state, name)
        if isinstance(script, str):
            return failed(script)
        if _needs_arguments(script):
            return failed(f"The script '{name}' takes arguments, so `scripts.call` can't run it.")
    return await _run(app_state, host, run, name, arguments, spawned=False)


def spawn_script(app_state: AppState, host: BotHost, run: Run, name: str, arguments: tuple[object, ...]) -> None:
    """`spawn scripts.<name>(…)`: starts the call without waiting; anything but `Finished` is only logged."""

    async def spawned() -> None:
        try:
            result = await _run(app_state, host, run, name, arguments, spawned=True)
        except Exception as unexpected:  # A bug of the engine or the bot, not of the script.
            logger.exception(f"A spawned run of the script {name!r} failed.")
            host.tree.spawn_failed(name, str(unexpected))
            return
        if result is not FINISHED:
            reason = result[0] if result else result.variant.name
            host.tree.spawn_failed(name, f"{result.variant.name}: {reason}")

    host.tree.spawned.start(spawned())
