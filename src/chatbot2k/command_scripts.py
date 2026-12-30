"""Scripts with a chat command trigger, as the Scripts page adds, edits, tests and deletes them (#337).

A script (#491) is checked and saved with `chatbot2k.script_versions`, with its permission and "may control OBS"
settings from the editor. It has a snake_case script name of its own (other scripts call it by it, `scripts.<name>(…)`,
§5.8), made from the command unless one is entered, and the setting "Called by scripts". The command can't be changed
afterwards.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.app_state import AppState
from chatbot2k.command_handlers.command_management_command import triggers_overlap
from chatbot2k.database.tables import Script
from chatbot2k.lanes import RunMode
from chatbot2k.lanes import RunSettings
from chatbot2k.lanes import validate_run_settings
from chatbot2k.script_triggers import TriggerKind
from chatbot2k.script_versions import CheckedV3Script
from chatbot2k.script_versions import V3SaveError
from chatbot2k.script_versions import check_v3_script
from chatbot2k.script_versions import forget_deleted_script
from chatbot2k.script_versions import other_v3_trigger_kinds
from chatbot2k.script_versions import remove_v3_triggers
from chatbot2k.script_versions import save_called_trigger
from chatbot2k.script_versions import save_v3_script
from chatbot2k.script_versions import script_name_problem
from chatbot2k.script_versions import store_v3_script
from chatbot2k.script_versions import suggested_script_name
from chatbot2k.scripting.catalogue.triggers import TriggerKind as V3TriggerKind
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.utils.regular_expressions import parse_regular_expression

# The longest command name (or pattern) the editor accepts.
MAX_COMMAND_LENGTH: Final = 100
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
    # The script's settings (#491, `None`: as saved).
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
    return _create_v3(app_state, form, command, run_settings, errors)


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
    if not isinstance(run_settings, RunSettings):
        raise CommandScriptError(dict(run_settings))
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
