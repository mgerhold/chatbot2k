"""Scripts with Twitch event triggers, as the Scripts page adds, edits, tests and deletes them (#340). They run when an
event of one of their kinds comes in (see `chatbot2k.event_scripts`). The editor tests them with fake events (#343, see
`chatbot2k.fake_events`).

The broadcaster names an event script when adding it. The name can't be changed afterwards: the script's stores are
keyed by it, and other scripts call it by it (`'!sub-alert'()`).
"""

import re
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.app_state import AppState
from chatbot2k.database.engine import ScriptStoreData
from chatbot2k.database.tables import Script
from chatbot2k.event_log import KIND_LABELS
from chatbot2k.fake_events import FakeEventBusyError
from chatbot2k.fake_events import FakeEventError
from chatbot2k.fake_events import make_fake_event
from chatbot2k.fake_events import run_fake_event
from chatbot2k.fake_redeems import TimelineEntry
from chatbot2k.lanes import RunMode
from chatbot2k.lanes import RunSettings
from chatbot2k.lanes import validate_run_settings
from chatbot2k.script_runs.effects import Effects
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
from chatbot2k.scripting.catalogue.triggers import TriggerKind as V3TriggerKind
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting_engine.compiler import CompileError
from chatbot2k.scripting_engine.compiler import carry_over_store_values
from chatbot2k.scripting_engine.compiler import compile_script
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.twitch_events.models import TwitchEvent
from chatbot2k.twitch_events.models import TwitchEventKind

# The longest name the editor accepts.
MAX_NAME_LENGTH: Final = 50
# Lowercase, since scripts are called by their name in lowercase.
_NAME: Final = re.compile(r"[a-z0-9][a-z0-9_-]*")
# The name of a new-language script (#491): a snake_case identifier (spec §2.3).

# A starting point for new event scripts.
NEW_EVENT_SCRIPT_SOURCE: Final = """LET who = event_user();
chat.send('Thank you, ' + who + '!');"""
# The same in the new language (#491): `main` without the trigger fits any events.
NEW_V3_EVENT_SCRIPT_SOURCE: Final = """function main() {
    chat.send("Thank you!");
}
"""


@final
@dataclass(frozen=True)
class EventScriptForm:
    """The editor's fields, as entered."""

    name: str = ""
    # `TwitchEventKind` values.
    event_kinds: tuple[str, ...] = ()
    source_code: str = ""
    # How the script's runs wait for each other (#342, see `chatbot2k.lanes`).
    run_mode: str = RunMode.PARALLEL.value
    lane: str = ""
    # The new language (#491, only with the developer flag): a new script written in it, and the script's settings
    # (`None`: as saved).
    new_language: bool = False
    permission: Optional[str] = None
    may_control_obs: Optional[bool] = None
    called: Optional[bool] = None  # "Called by scripts" (`scripts.<name>(…)`, §5.8).

    @classmethod
    def of(cls, script: Script, event_kinds: list[str]) -> "EventScriptForm":
        return cls(
            name=script.name,
            event_kinds=tuple(event_kinds),
            source_code=script.source_code,
            run_mode=script.run_mode,
            lane=script.lane or "",
            new_language=is_new_language(script),
            permission=script.permission,
            may_control_obs=script.may_control_obs,
        )


@final
class EventScriptError(Exception):
    """Saving failed. `errors` maps a field name ("name", "event_kinds" or "source") to the message shown next to it.
    `diagnostics`: the errors of a new-language script with their positions (the editor lists them)."""

    def __init__(self, errors: dict[str, str], diagnostics: Sequence[Diagnostic] = ()) -> None:
        super().__init__(" ".join(errors.values()))
        self.errors: Final = errors
        self.diagnostics: Final = tuple(diagnostics)


def event_kind_choices() -> list[tuple[str, str]]:
    """The kinds of events a script can react to: (value, label), as the editor lists them."""
    return [(kind.value, label) for kind, label in KIND_LABELS.items()]


def default_test_kind(event_kinds: tuple[str, ...]) -> TwitchEventKind:
    """The kind of fake event the test starts with: the first chosen kind (in the editor's order), or follows."""
    return next((kind for kind in KIND_LABELS if kind.value in event_kinds), TwitchEventKind.FOLLOW)


def event_kinds_of(app_state: AppState, script_name: str) -> Optional[list[str]]:
    """The kinds of events the script reacts to, or `None` if it has no Twitch event trigger."""
    for event_script in app_state.database.get_event_scripts():
        if event_script.script.name == script_name:
            return event_script.event_kinds
    return None


def _trigger_kinds(app_state: AppState, script_name: Optional[str]) -> frozenset[TriggerKind]:
    """The kinds of the script's triggers (a script edited here has a Twitch event trigger)."""
    if script_name is None:
        return frozenset({TriggerKind.EVENT})
    return frozenset(
        {TriggerKind.EVENT}
        | {TriggerKind(trigger.kind) for trigger in app_state.database.get_script_triggers(script_name)}
    )


def _validate_name(app_state: AppState, text: str, *, new_language: bool = False) -> str | dict[str, str]:
    name: Final = text.strip()
    if not name:
        return {"name": "Enter a name."}
    if len(name) > MAX_NAME_LENGTH:
        return {"name": f"Use at most {MAX_NAME_LENGTH} characters."}
    # Spec §2.3, §5.8: names of new-language scripts appear in code (`scripts.sub_alert`).
    problem: Final = script_name_problem(name) if new_language else None
    if problem is not None:
        return {"name": problem}
    if not _NAME.fullmatch(name):
        return {"name": "Use lowercase letters, digits, - and _ (starting with a letter or digit)."}
    if app_state.database.get_script(name) is not None:
        return {"name": "A script with this name already exists."}
    return name


def _validate_event_kinds(event_kinds: tuple[str, ...]) -> list[str] | dict[str, str]:
    known: Final = {kind.value for kind in TwitchEventKind}
    kinds: Final = sorted({kind for kind in event_kinds if kind in known})
    if not kinds:
        return {"event_kinds": "Choose at least one event."}
    return kinds


async def create(app_state: AppState, form: EventScriptForm) -> str:
    """Saves a new script with a Twitch event trigger per chosen kind of event. Returns its name. Raises
    `EventScriptError`."""
    name: Final = _validate_name(app_state, form.name, new_language=form.new_language)
    kinds: Final = _validate_event_kinds(form.event_kinds)
    run_settings: Final = validate_run_settings(form.run_mode, form.lane)
    errors: Final = {
        **(name if isinstance(name, dict) else {}),
        **(kinds if isinstance(kinds, dict) else {}),
        **(run_settings if isinstance(run_settings, dict) else {}),
    }
    if form.new_language:
        return _create_v3(app_state, form, name, kinds, run_settings, errors)
    compiled: Final = await compile_script(
        name if isinstance(name, str) else "new", form.source_code, _trigger_kinds(app_state, None), app_state
    )
    if isinstance(compiled, CompileError):
        errors["source"] = "\n".join(compiled.messages)
    if (
        errors
        or not isinstance(name, str)
        or not isinstance(kinds, list)
        or not isinstance(run_settings, RunSettings)
        or isinstance(compiled, CompileError)
    ):
        raise EventScriptError(errors)
    app_state.database.add_event_script(
        name=name,
        source_code=form.source_code,
        script_json=compiled.script_json,
        stores=compiled.stores,
        event_kinds=kinds,
    )
    app_state.database.set_script_run_settings(name, run_mode=run_settings.mode.value, lane=run_settings.lane)
    return name


def _create_v3(  # noqa: PLR0913
    app_state: AppState,
    form: EventScriptForm,
    name: str | dict[str, str],
    kinds: list[str] | dict[str, str],
    run_settings: RunSettings | dict[str, str],
    errors: dict[str, str],
) -> str:
    """`create` for a new-language script (#491): checked with `check_v3_script`, then saved as language version 3."""
    diagnostics: tuple[Diagnostic, ...] = ()
    checked: Optional[CheckedV3Script] = None
    if isinstance(kinds, list):
        try:
            checked = check_v3_script(
                app_state,
                name if isinstance(name, str) else "new",
                form.source_code,
                [*(V3TriggerKind(kind) for kind in kinds), *((V3TriggerKind.CALLED,) if form.called else ())],
                permission=form.permission,
                may_control_obs=form.may_control_obs,
            )
        except V3SaveError as e:
            errors["source"] = str(e)
            diagnostics = e.diagnostics
    if (
        errors
        or not isinstance(name, str)
        or not isinstance(kinds, list)
        or not isinstance(run_settings, RunSettings)
        or checked is None
    ):
        raise EventScriptError(errors, diagnostics)
    app_state.database.add_event_script(
        name=name, source_code=form.source_code, script_json="", stores=[], event_kinds=kinds
    )
    store_v3_script(app_state, checked)
    save_called_trigger(app_state, name, form.called)
    app_state.database.set_script_run_settings(name, run_mode=run_settings.mode.value, lane=run_settings.lane)
    return name


async def update(app_state: AppState, script_name: str, form: EventScriptForm) -> None:
    """Saves the script's code (stores keep their values if their type stays the same) and the kinds of events it
    reacts to. Raises `EventScriptError` and `KeyError`."""
    script: Final = app_state.database.get_script(script_name)
    if script is None:
        raise KeyError(script_name)
    kinds: Final = _validate_event_kinds(form.event_kinds)
    run_settings: Final = validate_run_settings(form.run_mode, form.lane)
    errors: Final = {
        **(kinds if isinstance(kinds, dict) else {}),
        **(run_settings if isinstance(run_settings, dict) else {}),
    }
    if is_new_language(script):
        if not isinstance(kinds, list) or not isinstance(run_settings, RunSettings):
            raise EventScriptError(errors)
        _save_v3(app_state, script_name, form, kinds)
        app_state.database.set_event_triggers(script_name, kinds)
        app_state.database.set_script_run_settings(
            script_name, run_mode=run_settings.mode.value, lane=run_settings.lane
        )
        return
    compiled: Final = await compile_script(
        script_name, form.source_code, _trigger_kinds(app_state, script_name), app_state
    )
    if isinstance(compiled, CompileError):
        errors["source"] = "\n".join(compiled.messages)
    if (
        errors
        or not isinstance(kinds, list)
        or not isinstance(run_settings, RunSettings)
        or isinstance(compiled, CompileError)
    ):
        raise EventScriptError(errors)
    app_state.database.update_script(
        name=script_name,
        source_code=form.source_code,
        script_json=compiled.script_json,
        stores=carry_over_store_values(app_state.database.get_script_stores(script_name), compiled),
        is_code_public=script.is_code_public,
    )
    app_state.database.set_event_triggers(script_name, kinds)
    app_state.database.set_script_run_settings(script_name, run_mode=run_settings.mode.value, lane=run_settings.lane)


def _save_v3(app_state: AppState, script_name: str, form: EventScriptForm, event_kinds: list[str]) -> None:
    """Saves a new-language script (#491, only with the developer flag) with the chosen events and its other
    triggers. Raises `EventScriptError`."""
    kinds: Final = (
        *(V3TriggerKind(kind) for kind in event_kinds),
        *other_v3_trigger_kinds(app_state, script_name, TriggerKind.EVENT, called=form.called),
    )
    try:
        save_v3_script(
            app_state,
            script_name,
            form.source_code,
            kinds,
            permission=form.permission,
            may_control_obs=form.may_control_obs,
        )
    except V3SaveError as e:
        raise EventScriptError({"source": str(e)}, e.diagnostics) from e
    save_called_trigger(app_state, script_name, form.called)


def delete(app_state: AppState, script_name: str) -> None:
    """Deletes the script's Twitch event triggers, and the script with its stores unless it has other triggers. Raises
    `KeyError`, and `EventScriptError` if other scripts call it."""
    script: Final = app_state.database.get_script(script_name)
    try:
        removed = remove_v3_triggers(app_state, script_name, TriggerKind.EVENT)
    except V3SaveError as e:  # Other scripts call it (§5.8).
        raise EventScriptError({"source": str(e)}) from e
    if not removed:
        raise KeyError(script_name)
    forget_deleted_script(app_state, script)


async def run_test(
    app_state: AppState,
    *,
    script_name: Optional[str],
    form: EventScriptForm,
    kind: TwitchEventKind,
    values: Mapping[str, str],
    live_effects: Optional[Callable[[TwitchEvent, str], Effects]] = None,
) -> list[TimelineEntry] | list[str]:
    """Runs the editor's script (saved or not) for a fake event of the kind with the entered fields (`values`, see
    `FAKE_EVENT_FIELDS`), and returns what happened, or the problems that keep it from running. With `live_effects`
    (the effects of a run of the named script for the event), it runs on stream; otherwise it is a preview. Stored
    values don't change either way."""
    name: Final = script_name or form.name.strip() or "new"
    compiled: Final = await compile_script(name, form.source_code, _trigger_kinds(app_state, script_name), app_state)
    errors: Final[list[str]] = []
    if isinstance(compiled, CompileError):
        errors.extend(f"Script: {message}" for message in compiled.messages)
    event: Optional[TwitchEvent] = None
    try:
        event = make_fake_event(kind, values, broadcaster_login=app_state.config.twitch_channel)
    except FakeEventError as e:
        errors.extend(e.errors)
    if errors or isinstance(compiled, CompileError) or event is None:
        return errors
    stores: Final[list[ScriptStoreData]] = (
        compiled.stores
        if script_name is None
        else carry_over_store_values(app_state.database.get_script_stores(script_name), compiled)
    )
    try:
        return await run_fake_event(
            app_state,
            compiled=compiled,
            stores=stores,
            event=event,
            live_effects=None if live_effects is None else live_effects(event, name),
        )
    except FakeEventBusyError as e:
        return [str(e)]
