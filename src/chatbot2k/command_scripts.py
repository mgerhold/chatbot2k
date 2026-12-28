"""Scripts with a chat command trigger, as the Scripts page adds, edits, tests and deletes them (#337). They can also be
added from chat (`!command add-script`), which compiles them the same way (`compile_command_script`).

A script added here is named after its command, like one added from chat. The command can't be changed afterwards:
the script's stores are keyed by its name.

A new-language script (#491) is checked and saved with `chatbot2k.script_versions` (only with the developer flag),
with its permission and "may control OBS" settings from the editor. It has a snake_case script name of its own (other
scripts call it by it, `scripts.<name>(…)`, §5.8), made from the command unless one is entered, and the setting
"Called by scripts".
"""

import asyncio
import re
from collections.abc import Callable
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final
from typing import Optional
from typing import final
from uuid import uuid4

import requests

from chatbot2k.app_state import AppState
from chatbot2k.command_handlers.command_management_command import triggers_overlap
from chatbot2k.command_handlers.loader import make_script_caller
from chatbot2k.command_handlers.script_command_handler import script_timeout_seconds
from chatbot2k.database.engine import ScriptStoreData
from chatbot2k.database.tables import Script
from chatbot2k.fake_redeems import FAKE_REDEEM_MAX_WAITING_SECONDS
from chatbot2k.fake_redeems import ON_STREAM_DETAIL
from chatbot2k.fake_redeems import EntryKind
from chatbot2k.fake_redeems import RecordingEffects
from chatbot2k.fake_redeems import StartingStores
from chatbot2k.fake_redeems import StoreChange
from chatbot2k.fake_redeems import TimelineEntry
from chatbot2k.fake_redeems import Tone
from chatbot2k.fake_redeems import effect_entry
from chatbot2k.fake_redeems import live_effect_entry
from chatbot2k.fake_redeems import store_label
from chatbot2k.lanes import RunMode
from chatbot2k.lanes import RunSettings
from chatbot2k.lanes import validate_run_settings
from chatbot2k.moderation.reviews import ReviewDecision
from chatbot2k.script_runs.budget import ExecutionBudget
from chatbot2k.script_runs.effects import Effects
from chatbot2k.script_runs.preview_effects import PreviewEffects
from chatbot2k.script_runs.runs import ScriptTimeoutError
from chatbot2k.script_runs.stores import PreviewPersistentStore
from chatbot2k.script_versions import CheckedV3Script
from chatbot2k.script_versions import V3SaveError
from chatbot2k.script_versions import check_v3_script
from chatbot2k.script_versions import forget_deleted_script
from chatbot2k.script_versions import is_new_language
from chatbot2k.script_versions import other_v3_trigger_kinds
from chatbot2k.script_versions import remove_v3_triggers
from chatbot2k.script_versions import save_called_trigger
from chatbot2k.script_versions import save_v3_script
from chatbot2k.script_versions import script_name_problem
from chatbot2k.script_versions import store_v3_script
from chatbot2k.script_versions import suggested_script_name
from chatbot2k.scripting.catalogue.triggers import TriggerKind as V3TriggerKind
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting_engine.compiler import CompiledScript
from chatbot2k.scripting_engine.compiler import CompileError
from chatbot2k.scripting_engine.compiler import carry_over_store_values
from chatbot2k.scripting_engine.compiler import compile_script
from chatbot2k.scripting_engine.environment import ExecutionEnvironment
from chatbot2k.scripting_engine.runner import run_script
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.scripting_engine.types.ast import ScriptPermission
from chatbot2k.tts.player import TtsRequestInfo
from chatbot2k.types.chat_command import split_command_line
from chatbot2k.utils.regular_expressions import parse_regular_expression

# The longest command name (or pattern) the editor accepts.
MAX_COMMAND_LENGTH: Final = 100
# How long a test run may wait for its effects in total.
_TEST_MAX_WAITING_SECONDS: Final = 30
_WHITESPACE: Final = re.compile(r"\s")


@final
@dataclass(frozen=True)
class CommandScriptForm:
    """The editor's fields, as entered."""

    command: str = ""
    source_code: str = ""
    is_code_public: bool = True
    # How the script's runs wait for each other (#342, see `chatbot2k.lanes`).
    run_mode: str = RunMode.PARALLEL.value
    lane: str = ""
    # The new language (#491, only with the developer flag): a new script written in it, and the script's settings
    # (`None`: as saved).
    new_language: bool = False
    permission: Optional[str] = None
    may_control_obs: Optional[bool] = None
    called: Optional[bool] = None  # "Called by scripts" (`scripts.<name>(…)`, §5.8).
    # A new new-language script's name (snake_case, §5.8); empty: made from the command (`suggested_script_name`).
    script_name: str = ""

    @classmethod
    def of(cls, script: Script, command: str) -> "CommandScriptForm":
        return cls(
            command=command,
            source_code=script.source_code,
            is_code_public=script.is_code_public,
            run_mode=script.run_mode,
            lane=script.lane or "",
            new_language=is_new_language(script),
            permission=script.permission,
            may_control_obs=script.may_control_obs,
        )


@final
class CommandScriptError(Exception):
    """Saving failed. `errors` maps a field name ("command" or "source") to the message shown next to it.
    `diagnostics`: the errors of a new-language script with their positions (the editor lists them)."""

    def __init__(self, errors: dict[str, str], diagnostics: Sequence[Diagnostic] = ()) -> None:
        super().__init__(" ".join(errors.values()))
        self.errors: Final = errors
        self.diagnostics: Final = tuple(diagnostics)


def default_is_code_public(permission: ScriptPermission) -> bool:
    """The default of the "show code publicly" setting: public for viewer scripts, hidden otherwise."""
    return permission == ScriptPermission.VIEWER


async def compile_command_script(
    app_state: AppState,
    name: str,
    source_code: str,
    triggers: frozenset[TriggerKind] = frozenset({TriggerKind.COMMAND}),
) -> CompiledScript | CompileError:
    """Compiles the script; if that fails and the source looks like a URL, compiles the code fetched from there
    (scripts can be kept e.g. on a paste site)."""
    compiled: Final = await compile_script(name, source_code, triggers, app_state)
    if not isinstance(compiled, CompileError) or not source_code.strip().startswith(("http://", "https://")):
        return compiled
    try:
        response: Final = await asyncio.to_thread(requests.get, source_code.strip(), timeout=10)
        response.raise_for_status()
    except Exception as e:
        return CompileError(compiled.kind, [f"Failed to fetch script from URL: {e}"])
    return await compile_script(name, response.text, triggers, app_state)


def command_of(app_state: AppState, script_name: str) -> Optional[str]:
    """The (first) chat command of the script, or `None` if it has none."""
    return next(
        (
            trigger.argument
            for trigger in app_state.database.get_script_triggers(script_name)
            if trigger.kind == TriggerKind.COMMAND and trigger.argument is not None
        ),
        None,
    )


def _trigger_kinds(app_state: AppState, script_name: str) -> frozenset[TriggerKind]:
    """The kinds of the script's triggers (a script edited here has a chat command trigger)."""
    return frozenset(
        {TriggerKind.COMMAND}
        | {TriggerKind(trigger.kind) for trigger in app_state.database.get_script_triggers(script_name)}
    )


def _validate_new_command(app_state: AppState, text: str) -> str | dict[str, str]:
    command: Final = text.strip().removeprefix("!")
    if not command:
        return {"command": "Enter a command."}
    if _WHITESPACE.search(command):
        return {"command": "A command can't contain spaces."}
    if len(command) > MAX_COMMAND_LENGTH:
        return {"command": f"Use at most {MAX_COMMAND_LENGTH} characters."}
    try:
        pattern: Final = parse_regular_expression(command)
    except Exception:
        return {"command": "This isn't a valid command name or pattern."}
    if any(triggers_overlap(pattern, handler.regular_expression) for handler in app_state.command_handlers):
        return {"command": "A command with this name already exists."}
    if app_state.database.get_script(command) is not None:
        return {"command": "A script with this name already exists."}
    return command


async def create(app_state: AppState, form: CommandScriptForm) -> str:
    """Saves a new script with the chat command as its trigger, and loads the commands again. Returns the script's
    name: the command, or the snake_case name of a new-language script. Raises `CommandScriptError`."""
    command: Final = _validate_new_command(app_state, form.command)
    errors: Final = {} if isinstance(command, str) else dict(command)
    run_settings: Final = validate_run_settings(form.run_mode, form.lane)
    if not isinstance(run_settings, RunSettings):
        errors.update(run_settings)
    if form.new_language:
        return _create_v3(app_state, form, command, run_settings, errors)
    compiled: Final = await compile_command_script(
        app_state, command if isinstance(command, str) else "new", form.source_code
    )
    if isinstance(compiled, CompileError):
        errors["source"] = "\n".join(compiled.messages)
    if (
        errors
        or not isinstance(command, str)
        or not isinstance(run_settings, RunSettings)
        or isinstance(compiled, CompileError)
    ):
        raise CommandScriptError(errors)
    app_state.database.add_script(
        command=command,
        source_code=form.source_code,
        script_json=compiled.script_json,
        stores=compiled.stores,
        is_code_public=form.is_code_public,
    )
    app_state.database.set_script_run_settings(command, run_mode=run_settings.mode.value, lane=run_settings.lane)
    app_state.reload_command_handlers()
    return command


def _create_v3(
    app_state: AppState,
    form: CommandScriptForm,
    command: str | dict[str, str],
    run_settings: RunSettings | dict[str, str],
    errors: dict[str, str],
) -> str:
    """`create` for a new-language script (#491): named with its snake_case script name (§5.8), checked with
    `check_v3_script`, then saved as language version 3."""
    name: Final = form.script_name.strip() or (suggested_script_name(command) if isinstance(command, str) else "")
    name_problem: Final = script_name_problem(name) if name else None
    if name_problem is not None:
        errors["script_name"] = name_problem
    elif name and app_state.database.get_script(name) is not None:
        errors["script_name"] = "A script with this name already exists."
    diagnostics: tuple[Diagnostic, ...] = ()
    checked: Optional[CheckedV3Script] = None
    kinds: Final = (V3TriggerKind.COMMAND, *((V3TriggerKind.CALLED,) if form.called else ()))
    try:
        checked = check_v3_script(
            app_state,
            name or "new",
            form.source_code,
            kinds,
            permission=form.permission,
            may_control_obs=form.may_control_obs,
        )
    except V3SaveError as e:
        errors["source"] = str(e)
        diagnostics = e.diagnostics
    if errors or not isinstance(command, str) or not isinstance(run_settings, RunSettings) or checked is None:
        raise CommandScriptError(errors, diagnostics)
    app_state.database.add_script(
        command=command,
        source_code=form.source_code,
        script_json="",
        stores=[],
        is_code_public=form.is_code_public,
        name=name,
    )
    store_v3_script(app_state, checked, is_code_public=form.is_code_public)
    save_called_trigger(app_state, name, form.called)
    app_state.database.set_script_run_settings(name, run_mode=run_settings.mode.value, lane=run_settings.lane)
    app_state.reload_command_handlers()
    return name


async def update(app_state: AppState, script_name: str, form: CommandScriptForm) -> None:
    """Saves the script's code and settings (stores keep their values if their type stays the same), and loads the
    commands again. Raises `CommandScriptError` and `KeyError`."""
    script: Final = app_state.database.get_script(script_name)
    if script is None:
        raise KeyError(script_name)
    run_settings: Final = validate_run_settings(form.run_mode, form.lane)
    errors: Final = {} if isinstance(run_settings, RunSettings) else dict(run_settings)
    if is_new_language(script):
        if not isinstance(run_settings, RunSettings):
            raise CommandScriptError(errors)
        kinds: Final = (
            V3TriggerKind.COMMAND,
            *other_v3_trigger_kinds(app_state, script_name, TriggerKind.COMMAND, called=form.called),
        )
        try:
            save_v3_script(
                app_state,
                script_name,
                form.source_code,
                kinds,
                permission=form.permission,
                may_control_obs=form.may_control_obs,
                is_code_public=form.is_code_public,
            )
        except V3SaveError as e:
            raise CommandScriptError({"source": str(e)}, e.diagnostics) from e
        save_called_trigger(app_state, script_name, form.called)
        app_state.database.set_script_run_settings(
            script_name, run_mode=run_settings.mode.value, lane=run_settings.lane
        )
        app_state.reload_command_handlers()
        return
    compiled: Final = await compile_command_script(
        app_state, script_name, form.source_code, _trigger_kinds(app_state, script_name)
    )
    if isinstance(compiled, CompileError):
        errors["source"] = "\n".join(compiled.messages)
    if errors or not isinstance(run_settings, RunSettings) or isinstance(compiled, CompileError):
        raise CommandScriptError(errors)
    app_state.database.update_script(
        name=script_name,
        source_code=form.source_code,
        script_json=compiled.script_json,
        stores=carry_over_store_values(app_state.database.get_script_stores(script_name), compiled),
        is_code_public=form.is_code_public,
    )
    app_state.database.set_script_run_settings(script_name, run_mode=run_settings.mode.value, lane=run_settings.lane)
    app_state.reload_command_handlers()


def delete(app_state: AppState, script_name: str) -> None:
    """Deletes the script's chat command triggers, and the script with its stores unless it has other triggers.
    Raises `KeyError`."""
    script: Final = app_state.database.get_script(script_name)
    try:
        removed = remove_v3_triggers(app_state, script_name, TriggerKind.COMMAND)
    except V3SaveError as e:  # Other scripts call it (§5.8).
        raise CommandScriptError({"source": str(e)}) from e
    if not removed:
        raise KeyError(script_name)
    forget_deleted_script(app_state, script)
    app_state.reload_command_handlers()


def split_arguments(text: str) -> list[str]:
    """The arguments of a test run, split like in chat (quotes keep spaces). Raises `ValueError`."""
    return split_command_line(text)


async def run_test(
    app_state: AppState,
    *,
    script_name: Optional[str],
    form: CommandScriptForm,
    arguments: list[str],
    live_effects: Optional[Callable[[TtsRequestInfo], Effects]] = None,
) -> list[TimelineEntry] | list[str]:
    """Runs the editor's script (saved or not) as if the command was sent in chat, and returns what would happen, or
    the problems that keep it from running. Stored values don't change. Without `live_effects`, it is a preview:
    nothing is sent to the chat. With `live_effects` (the bot's real effects, for where the texts read out come from),
    it runs on stream (#467): its effects happen for real, and its answer is sent to the chat."""
    name: Final = script_name or form.command.strip().removeprefix("!") or "new"
    kinds: Final = frozenset({TriggerKind.COMMAND}) if script_name is None else _trigger_kinds(app_state, script_name)
    compiled: Final = await compile_command_script(app_state, name, form.source_code, kinds)
    if isinstance(compiled, CompileError):
        return [f"Script: {message}" for message in compiled.messages]
    stores: Final[list[ScriptStoreData]] = (
        compiled.stores
        if script_name is None
        else carry_over_store_values(app_state.database.get_script_stores(script_name), compiled)
    )
    command: Final = form.command.strip().removeprefix("!") or name
    # For the moderators' view of the TTS queue: the broadcaster tests the command.
    info: Final = TtsRequestInfo(
        redemption_id=f"test-{uuid4()}",
        user_display_name=app_state.config.twitch_channel,
        reward_title=f"!{command} (test)",
    )
    effects: Final = (
        PreviewEffects(review_decision=ReviewDecision.ALLOWED, tts_player=app_state.tts_player)
        if live_effects is None
        else RecordingEffects(live_effects(info))
    )
    persistent_store: Final = PreviewPersistentStore(StartingStores(compiled, stores, app_state))
    environment: Final = ExecutionEnvironment(
        persistent_store=persistent_store,
        effects=effects,
        budget=ExecutionBudget(),
        trigger=TriggerKind.COMMAND,
    )
    on_stream: Final = live_effects is not None
    timeline: Final[list[TimelineEntry]] = []
    permission: Final = _permission_detail(compiled.script.permission)
    timeline.append(
        TimelineEntry(
            EntryKind.COMMAND,
            "Someone sends the command",
            text=" ".join([f"!{command}", *arguments]),
            detail=f"A test. {ON_STREAM_DETAIL} {permission}" if on_stream else permission,
        )
    )
    output: Optional[str] = None
    error: Optional[str] = None
    try:
        output = await run_script(
            compiled.script,
            arguments=arguments,
            environment=environment,
            call_script=make_script_caller(app_state),
            app_state=app_state,
            timeout_seconds=script_timeout_seconds(app_state.database),
            # On stream, texts wait in the TTS queue and are read out.
            max_waiting_seconds=FAKE_REDEEM_MAX_WAITING_SECONDS if on_stream else _TEST_MAX_WAITING_SECONDS,
        )
    except ScriptTimeoutError as e:
        error = f"Timed out: {e}"
    except Exception as e:
        error = str(e)
    timeline.extend(live_effect_entry(effect) if on_stream else effect_entry(effect) for effect in effects.recorded)
    changes: Final = persistent_store.changes()
    if changes:
        timeline.append(
            TimelineEntry(
                EntryKind.STORE_CHANGES,
                "Stored values change",
                detail="Only in this test: the stored values stay as they are.",
                store_changes=tuple(
                    StoreChange(
                        name=store_label(key, compiled),
                        before=None if before is None else before.to_string(),
                        after=after.to_string(),
                    )
                    for key, (before, after) in changes.items()
                ),
            )
        )
    if error is not None:
        timeline.append(
            TimelineEntry(
                EntryKind.ERROR,
                "The script failed",
                text=error,
                detail="Not sent to the chat in this test." if on_stream else None,
                tone=Tone.DANGER,
            )
        )
    elif output is not None and live_effects is not None:
        # Like the answer of a real run (`ScriptCommandHandler`); separate from the script's own messages, which have a
        # limit per run.
        await live_effects(info).send_chat_message(output)
        timeline.append(TimelineEntry(EntryKind.CHAT_MESSAGE, "The bot answered", text=output, tone=Tone.SUCCESS))
    elif output is not None:
        timeline.append(TimelineEntry(EntryKind.CHAT_MESSAGE, "The bot answers", text=output, tone=Tone.SUCCESS))
    else:
        timeline.append(TimelineEntry(EntryKind.CHAT_MESSAGE, "The bot doesn't answer", tone=Tone.NEUTRAL))
    return timeline


def _permission_detail(permission: ScriptPermission) -> str:
    match permission:
        case ScriptPermission.VIEWER:
            return "Everyone may run it."
        case ScriptPermission.MODERATOR:
            return "Only moderators and the broadcaster may run it from chat (PERMISSION moderator)."
        case ScriptPermission.BROADCASTER:
            return "Only the broadcaster may run it from chat (PERMISSION broadcaster)."
