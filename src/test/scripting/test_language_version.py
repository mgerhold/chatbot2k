"""Language versions, storage and the developer flag (PR 16, spec §7.1, §11.1): new-language scripts (language
version 3) are saved as source and settings, compiled into a cache in memory, compiled again at startup, and run by
the dispatchers of commands, events and rewards, all only with `CHATBOT2K_SCRIPTING_V3`. Without the flag, old-language
scripts work as before."""

import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Final
from typing import Optional
from typing import override

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from chatbot2k import command_scripts
from chatbot2k import event_script_editing
from chatbot2k.command_handlers.command_handler import CommandHandler
from chatbot2k.command_handlers.loader import load_commands
from chatbot2k.command_handlers.loader import make_script_caller
from chatbot2k.command_handlers.script_command_handler import ScriptCommandHandler
from chatbot2k.command_handlers.v3_script_command_handler import V3ScriptCommandHandler
from chatbot2k.command_scripts import CommandScriptError
from chatbot2k.command_scripts import CommandScriptForm
from chatbot2k.config import SCRIPTING_V3_ENV_VARIABLE
from chatbot2k.config import is_scripting_v3_enabled
from chatbot2k.database.engine import Database
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.event_script_editing import EventScriptForm
from chatbot2k.event_scripts import EventScriptsOutcome
from chatbot2k.redemptions import REASON_FAILED
from chatbot2k.redemptions import RedemptionStatus
from chatbot2k.reward_scripts import RewardScriptForm
from chatbot2k.routes.admin_visual_scripts import include_scripting_v3_routes
from chatbot2k.script_runs.budget import ExecutionBudget
from chatbot2k.script_runs.effects import UnavailableEffects
from chatbot2k.script_runs.errors import ExecutionError
from chatbot2k.script_runs.preview_effects import ChatMessageEffect
from chatbot2k.script_runs.stores import AlwaysEmptyPersistentStore
from chatbot2k.script_versions import FLAG_NEEDED
from chatbot2k.script_versions import V3SaveError
from chatbot2k.script_versions import compiled_v3_script
from chatbot2k.script_versions import is_new_language
from chatbot2k.script_versions import recompile_outdated_scripts
from chatbot2k.script_versions import recompile_v3_scripts
from chatbot2k.script_versions import save_v3_script
from chatbot2k.script_versions import v3_trigger_kinds
from chatbot2k.scripting.catalogue.triggers import TriggerKind as V3TriggerKind
from chatbot2k.scripting.compiled_scripts import CompiledScripts
from chatbot2k.scripting.compiled_scripts import ScriptSettings
from chatbot2k.scripting.runtime.runs import Permission
from chatbot2k.scripting.runtime.runs import V3Script
from chatbot2k.scripting_engine.compiler import CompileError
from chatbot2k.scripting_engine.compiler import compile_script
from chatbot2k.scripting_engine.environment import ExecutionEnvironment
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.tts.state import is_tts_reward
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from chatbot2k.types.permission_level import PermissionLevel
from test.scripting.v3_runs import FakeChat
from test.scripting.v3_runs import RunAppState
from test.scripting.v3_runs import command
from test.test_event_scripts import _follow  # pyright: ignore[reportPrivateUsage]
from test.test_event_scripts import _Setup as _EventSetup  # pyright: ignore[reportPrivateUsage]
from test.test_redemptions import _Setup as _RewardSetup  # pyright: ignore[reportPrivateUsage]

GREET: Final = 'function main(name: String) { chat.reply("Hello, {name}!"); }'
COUNTER: Final = 'store count: Int = 0;\nfunction main() { count += 1; chat.reply("{count}"); }'
BROKEN: Final = "function main() { let x = ; }"


class _AppState(RunAppState):
    """With the chat commands loaded from the database (`load_commands`)."""

    def __init__(self, database: Database) -> None:
        super().__init__()
        self._database = database
        self._handlers: list[CommandHandler] = []
        self.reloads = 0

    @property
    @override
    def command_handlers(self) -> list[CommandHandler]:
        return self._handlers

    @override
    def reload_command_handlers(self) -> None:
        self.reloads += 1
        self._handlers = load_commands(self)


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    database.store_configuration_setting(ConfigurationSettingKind.SCRIPT_EXECUTION_TIMEOUT, "5")
    yield database


@pytest.fixture
def app_state(database: Database) -> _AppState:
    return _AppState(database)


@pytest.fixture
def flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """The developer flag is on."""
    monkeypatch.setenv(SCRIPTING_V3_ENV_VARIABLE, "1")


@pytest.fixture(autouse=True)
def no_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """The developer flag is off unless a test asks for it (the environment of the test run doesn't count)."""
    monkeypatch.delenv(SCRIPTING_V3_ENV_VARIABLE, raising=False)


def _add_v3_command(app_state: _AppState, name: str, source: str, *, permission: str = "viewer") -> None:
    """A script with the chat command `name`, saved in the new language (needs the flag)."""
    app_state.database.add_script(command=name, source_code="", script_json="", stores=[])
    save_v3_script(app_state, name, source, [V3TriggerKind.COMMAND], permission=permission)


def _store_value(database: Database, script: str, store: str) -> Optional[str]:
    row: Final = database.get_script_store(script_name=script, store_name=store)
    return None if row is None else row.value_json


async def _send(app_state: _AppState, text: str, **options: object) -> FakeChat:
    """Sends a command to its handler like the bot does (after its permission check) and returns the chat."""
    chat: Final = FakeChat()
    chat_command: Final = command(text, chat=chat, **options)  # type: ignore[arg-type]
    handler: Final = app_state.lookup_command(chat_command.name)
    assert handler is not None
    assert handler.min_required_permission_level <= chat_command.source_message.sender_permission_level
    responses: Final = await handler.handle_command(chat_command)
    chat.sent.extend((response.text, response.is_reply) for response in responses or [])
    return chat


# --- The developer flag ---


@pytest.mark.parametrize(("value", "enabled"), [("1", True), ("true", True), ("0", False), ("", False)])
def test_the_developer_flag_is_read_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, value: str, enabled: bool
) -> None:
    monkeypatch.setenv(SCRIPTING_V3_ENV_VARIABLE, value)
    assert is_scripting_v3_enabled() is enabled


def test_the_block_editor_endpoints_are_included_for_the_broadcaster() -> None:
    app: Final = FastAPI()
    include_scripting_v3_routes(app)
    app.dependency_overrides[get_broadcaster_user] = lambda: None
    response: Final = TestClient(app).post(
        "/admin/scripts/v3/blocks/from-code", json={"source": GREET, "triggers": ["command"]}
    )
    assert response.status_code == 200, response.text


# --- Storage ---


def test_scripts_are_old_language_scripts_unless_saved_in_the_new_language(
    app_state: _AppState, database: Database, flag: None
) -> None:
    database.add_script(command="old", source_code="PRINT 1;", script_json="{}", stores=[])
    _add_v3_command(app_state, "greet", GREET, permission="moderator")

    old: Final = database.get_script("old")
    new: Final = database.get_script("greet")
    assert old is not None and new is not None
    assert (old.language_version, is_new_language(old)) == (2, False)
    assert (new.language_version, is_new_language(new)) == (3, True)
    # The source, the settings and the language version; no compiled form.
    assert (new.source_code, new.script_json, new.permission, new.may_control_obs) == (GREET, "", "moderator", False)


def test_saving_needs_the_developer_flag(app_state: _AppState, database: Database) -> None:
    database.add_script(command="greet", source_code="", script_json="", stores=[])
    with pytest.raises(V3SaveError, match="developer flag CHATBOT2K_SCRIPTING_V3"):
        save_v3_script(app_state, "greet", GREET, [V3TriggerKind.COMMAND])


def test_a_script_with_errors_is_not_saved(app_state: _AppState, database: Database, flag: None) -> None:
    database.add_script(command="greet", source_code="PRINT 1;", script_json="{}", stores=[])
    with pytest.raises(V3SaveError, match=r"^Line 1, column \d+: "):
        save_v3_script(app_state, "greet", BROKEN, [V3TriggerKind.COMMAND])
    script: Final = database.get_script("greet")
    assert script is not None and (script.language_version, script.source_code) == (2, "PRINT 1;")


def test_an_unknown_permission_setting_is_refused(app_state: _AppState, database: Database, flag: None) -> None:
    database.add_script(command="greet", source_code="", script_json="", stores=[])
    with pytest.raises(V3SaveError, match="The permission setting 'regulars' is unknown."):
        save_v3_script(app_state, "greet", GREET, [V3TriggerKind.COMMAND], permission="regulars")


def test_the_source_is_saved_as_typed(app_state: _AppState, database: Database, flag: None) -> None:
    typed: Final = "function   main(name: String)   {\n  chat.reply(name);   // as typed\n}\n"
    _add_v3_command(app_state, "echo", typed)
    script: Final = database.get_script("echo")
    assert script is not None and script.source_code == typed


def test_saving_keeps_store_values_unless_their_type_changed(
    app_state: _AppState, database: Database, flag: None
) -> None:
    _add_v3_command(app_state, "count", COUNTER)
    assert _store_value(database, "count", "count") == '{"type":"Int","value":0}'
    database.update_script_store_value(script_name="count", store_name="count", value_json='{"type":"Int","value":7}')

    save_v3_script(app_state, "count", COUNTER.replace('"{count}"', '"Count: {count}"'), [V3TriggerKind.COMMAND])
    assert _store_value(database, "count", "count") == '{"type":"Int","value":7}'

    save_v3_script(
        app_state, "count", COUNTER.replace("Int = 0", "Float = 0.0").replace("+= 1", "+= 1.0"), [V3TriggerKind.COMMAND]
    )
    assert _store_value(database, "count", "count") == '{"type":"Float","value":0.0}'


# --- The cache ---


def test_the_cache_compiles_a_script_once_per_source_and_settings() -> None:
    cache: Final = CompiledScripts()
    settings: Final = ScriptSettings.of([V3TriggerKind.COMMAND], permission=Permission.VIEWER, may_control_obs=False)
    first: Final = cache.get("greet", GREET, settings)
    assert isinstance(first, V3Script)
    assert cache.get("greet", GREET, settings) is first
    # Another source, other settings, another library version: compiled again.
    changed_source: Final = cache.get("greet", GREET.replace("Hello", "Hi"), settings)
    assert changed_source is not first
    moderator: Final = ScriptSettings.of(
        [V3TriggerKind.COMMAND], permission=Permission.MODERATOR, may_control_obs=False
    )
    by_moderators: Final = cache.get("greet", GREET, moderator)
    assert isinstance(by_moderators, V3Script) and by_moderators.permission is Permission.MODERATOR
    assert cache.get("greet", GREET, moderator, [("lib", "2")]) is not by_moderators
    cache.forget("greet")
    assert cache.cached("greet") is None


def test_the_cache_keeps_the_diagnostics_of_a_broken_script() -> None:
    cache: Final = CompiledScripts()
    settings: Final = ScriptSettings.of([V3TriggerKind.COMMAND], permission=Permission.VIEWER, may_control_obs=False)
    broken: Final = cache.get("broken", BROKEN, settings)
    assert isinstance(broken, tuple) and broken
    assert cache.get("broken", BROKEN, settings) is broken


def test_the_trigger_kinds_are_part_of_the_check(app_state: _AppState, database: Database, flag: None) -> None:
    _add_v3_command(app_state, "greet", GREET)
    script: Final = database.get_script("greet")
    assert script is not None
    assert isinstance(compiled_v3_script(app_state, script), V3Script)
    # With a follow trigger too, `main` has to take the trigger (a follow has no command arguments).
    error: Final = compiled_v3_script(app_state, script, [V3TriggerKind.COMMAND, V3TriggerKind.FOLLOW])
    assert isinstance(error, str) and error.startswith("Line 1, column")


def test_saving_caches_the_compiled_script(app_state: _AppState, flag: None) -> None:
    _add_v3_command(app_state, "greet", GREET)
    assert isinstance(app_state.v3_scripts.cached("greet"), V3Script)


def test_the_trigger_kinds_of_saved_triggers(app_state: _AppState, database: Database) -> None:
    database.add_event_script(
        name="alert", source_code="", script_json="", stores=[], event_kinds=["raid", "follow", "cheer"]
    )
    assert v3_trigger_kinds(database.get_script_triggers("alert")) == (
        V3TriggerKind.FOLLOW,
        V3TriggerKind.CHEER,
        V3TriggerKind.RAID,
    )
    database.add_script(command="hi", source_code="", script_json="", stores=[])
    assert v3_trigger_kinds(database.get_script_triggers("hi")) == (V3TriggerKind.COMMAND,)


# --- Startup ---


@pytest.mark.asyncio
async def test_startup_compiles_new_language_scripts_and_disables_broken_ones(
    app_state: _AppState, database: Database, flag: None
) -> None:
    _add_v3_command(app_state, "greet", GREET)
    _add_v3_command(app_state, "count", COUNTER)
    # E.g. a bot update changed the language: the saved source doesn't compile anymore.
    database.save_v3_script("count", source_code=BROKEN, permission="viewer", may_control_obs=False)
    fresh: Final = _AppState(database)  # A restart: nothing cached.

    summary: Final = await recompile_v3_scripts(fresh)

    assert (summary.recompiled, summary.disabled) == (["greet"], ["count"])
    assert isinstance(fresh.v3_scripts.cached("greet"), V3Script)
    broken: Final = database.get_script("count")
    assert broken is not None and broken.compile_error is not None and broken.compile_error.startswith("Line 1")

    # Compiles again (e.g. after the next update): enabled.
    database.save_v3_script("count", source_code=COUNTER, permission="viewer", may_control_obs=False)
    database.disable_script("count", compile_error="old error")
    again: Final = await recompile_v3_scripts(_AppState(database))
    assert again.recompiled == ["count", "greet"]
    enabled: Final = database.get_script("count")
    assert enabled is not None and enabled.compile_error is None


@pytest.mark.asyncio
async def test_startup_leaves_new_language_scripts_alone_without_the_flag(
    app_state: _AppState, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(SCRIPTING_V3_ENV_VARIABLE, "1")
    _add_v3_command(app_state, "greet", GREET)
    database.save_v3_script("greet", source_code=BROKEN, permission="viewer", may_control_obs=False)
    monkeypatch.delenv(SCRIPTING_V3_ENV_VARIABLE)

    v3_summary: Final = await recompile_v3_scripts(app_state)
    old_summary: Final = await recompile_outdated_scripts(app_state)

    assert v3_summary.recompiled == v3_summary.disabled == []
    # The old language's recompile doesn't take their empty AST for an outdated one.
    assert old_summary.recompiled == old_summary.kept == old_summary.disabled == []
    script: Final = database.get_script("greet")
    assert script is not None and script.compile_error is None


# --- Chat commands ---


def test_new_language_commands_are_only_loaded_with_the_flag(
    app_state: _AppState, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    compiled: Final = asyncio.run(compile_script("old", "PRINT 'old';", TriggerKind.COMMAND, app_state))
    assert not isinstance(compiled, CompileError)
    database.add_script(command="old", source_code="PRINT 'old';", script_json=compiled.script_json, stores=[])
    monkeypatch.setenv(SCRIPTING_V3_ENV_VARIABLE, "1")
    _add_v3_command(app_state, "greet", GREET)

    with_flag: Final = load_commands(app_state)
    monkeypatch.delenv(SCRIPTING_V3_ENV_VARIABLE)
    without_flag: Final = load_commands(app_state)

    assert sorted((type(handler).__name__, handler.name) for handler in with_flag) == [
        (ScriptCommandHandler.__name__, "old"),
        (V3ScriptCommandHandler.__name__, "greet"),
    ]
    assert [(type(handler).__name__, handler.name) for handler in without_flag] == [
        (ScriptCommandHandler.__name__, "old")
    ]


@pytest.mark.asyncio
async def test_a_new_language_command_runs_and_answers_in_its_chat(app_state: _AppState, flag: None) -> None:
    _add_v3_command(app_state, "greet", GREET)
    app_state.reload_command_handlers()

    chat: Final = await _send(app_state, "!greet Bob")

    assert chat.sent == [("Hello, Bob!", True)]


@pytest.mark.asyncio
async def test_the_stores_of_a_command_are_live_and_saved(app_state: _AppState, database: Database, flag: None) -> None:
    _add_v3_command(app_state, "count", COUNTER)
    app_state.reload_command_handlers()

    first: Final = await _send(app_state, "!count")
    second: Final = await _send(app_state, "!count")
    app_state.live_stores.flush()

    assert (first.sent, second.sent) == ([("1", True)], [("2", True)])
    assert _store_value(database, "count", "count") == '{"type":"Int","value":2}'


@pytest.mark.asyncio
async def test_the_permission_setting_is_checked_by_the_run(app_state: _AppState, flag: None) -> None:
    _add_v3_command(app_state, "greet", GREET, permission="moderator")
    app_state.reload_command_handlers()
    handler: Final = app_state.lookup_command("greet")
    assert isinstance(handler, V3ScriptCommandHandler)
    # The handler admits everyone; the run decides (`permits`), so the Commands page needs the setting's level.
    assert handler.min_required_permission_level == PermissionLevel.VIEWER
    assert handler.permission_level == PermissionLevel.MODERATOR

    viewer: Final = await _send(app_state, "!greet Bob")
    moderator: Final = await _send(app_state, "!greet Bob", level=PermissionLevel.MODERATOR)

    assert viewer.sent == []  # Silent, like every command without permission.
    assert moderator.sent == [("Hello, Bob!", True)]


@pytest.mark.asyncio
async def test_old_language_scripts_cant_call_new_language_ones(app_state: _AppState, flag: None) -> None:
    _add_v3_command(app_state, "greet", GREET)
    call_script: Final = make_script_caller(app_state)
    environment: Final = ExecutionEnvironment(
        persistent_store=AlwaysEmptyPersistentStore(), effects=UnavailableEffects(), budget=ExecutionBudget()
    )
    with pytest.raises(ExecutionError, match="written in the new scripting language"):
        await call_script("greet", "Bob", environment=environment)


@pytest.mark.asyncio
async def test_the_command_editor_saves_a_new_language_script(
    app_state: _AppState, database: Database, flag: None
) -> None:
    _add_v3_command(app_state, "count", COUNTER)
    database.update_script_store_value(script_name="count", store_name="count", value_json='{"type":"Int","value":3}')
    changed: Final = COUNTER.replace('"{count}"', '"Count: {count}"')

    await command_scripts.update(app_state, "count", CommandScriptForm(command="count", source_code=changed))

    script: Final = database.get_script("count")
    assert script is not None and (script.language_version, script.source_code) == (3, changed)
    assert _store_value(database, "count", "count") == '{"type":"Int","value":3}'
    assert app_state.reloads == 1
    with pytest.raises(CommandScriptError) as error:
        await command_scripts.update(app_state, "count", CommandScriptForm(command="count", source_code=BROKEN))
    assert error.value.errors["source"].startswith("Line 1, column")


@pytest.mark.asyncio
async def test_without_the_flag_the_editor_refuses_to_save_a_new_language_script(
    app_state: _AppState, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(SCRIPTING_V3_ENV_VARIABLE, "1")
    _add_v3_command(app_state, "greet", GREET)
    monkeypatch.delenv(SCRIPTING_V3_ENV_VARIABLE)

    with pytest.raises(CommandScriptError) as error:
        await command_scripts.update(app_state, "greet", CommandScriptForm(command="greet", source_code=GREET))
    assert error.value.errors == {"source": FLAG_NEEDED}


@pytest.mark.asyncio
async def test_deleting_a_script_forgets_its_live_stores_and_compiled_form(
    app_state: _AppState, database: Database, flag: None
) -> None:
    _add_v3_command(app_state, "count", COUNTER)
    app_state.reload_command_handlers()
    await _send(app_state, "!count")
    app_state.live_stores.flush()

    command_scripts.delete(app_state, "count")
    assert app_state.v3_scripts.cached("count") is None
    # A new script of the same name starts with its initial values, not the forgotten copy.
    _add_v3_command(app_state, "count", COUNTER)
    app_state.reload_command_handlers()
    assert (await _send(app_state, "!count")).sent == [("1", True)]


# --- Event scripts ---

WELCOME: Final = 'function main() { chat.send("Welcome!"); log("done"); }'


async def _add_v3_event_script(setup: _EventSetup, source: str = WELCOME) -> None:
    setup.database.add_event_script(name="alert", source_code="", script_json="", stores=[], event_kinds=["follow"])
    save_v3_script(setup.app_state, "alert", source, [V3TriggerKind.FOLLOW])


@pytest.mark.asyncio
async def test_a_new_language_event_script_runs_for_its_event(database: Database, flag: None) -> None:
    setup: Final = _EventSetup(database)
    await _add_v3_event_script(setup)

    await setup.handler.handle(_follow())
    await setup.handler.wait_until_idle()

    assert setup.outcome("follow-1") == EventScriptsOutcome.RAN
    assert setup.chat("follow-1", "alert") == ["Welcome!"]
    (run,) = setup.runs("follow-1")
    assert (run.output, run.error) == ("done", None)  # The `log` lines are the output.


@pytest.mark.asyncio
async def test_a_failing_new_language_event_script_records_its_error(database: Database, flag: None) -> None:
    setup: Final = _EventSetup(database)
    await _add_v3_event_script(setup, 'function main() {\n  let zero = 0;\n  log("{1 / zero}");\n}')

    await setup.handler.handle(_follow())
    await setup.handler.wait_until_idle()

    assert setup.outcome("follow-1") == EventScriptsOutcome.FAILED
    (run,) = setup.runs("follow-1")
    assert run.error is not None and run.error_line == 3


@pytest.mark.asyncio
async def test_without_the_flag_new_language_event_scripts_dont_run(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup: Final = _EventSetup(database)
    monkeypatch.setenv(SCRIPTING_V3_ENV_VARIABLE, "1")
    await _add_v3_event_script(setup)
    monkeypatch.delenv(SCRIPTING_V3_ENV_VARIABLE)

    await setup.handler.handle(_follow())
    await setup.handler.wait_until_idle()

    assert setup.runs("follow-1") == []


@pytest.mark.asyncio
async def test_the_event_editor_saves_a_new_language_script(database: Database, flag: None) -> None:
    setup: Final = _EventSetup(database)
    await _add_v3_event_script(setup)
    raid: Final = 'function main(trigger: Trigger) {\n  match trigger {\n    _ => log("hi"),\n  }\n}'

    await event_script_editing.update(
        setup.app_state, "alert", EventScriptForm(name="alert", source_code=raid, event_kinds=("follow", "raid"))
    )

    script: Final = database.get_script("alert")
    assert script is not None and (script.language_version, script.source_code) == (3, raid)
    assert v3_trigger_kinds(database.get_script_triggers("alert")) == (V3TriggerKind.FOLLOW, V3TriggerKind.RAID)
    with pytest.raises(event_script_editing.EventScriptError) as error:
        await event_script_editing.update(
            setup.app_state, "alert", EventScriptForm(name="alert", source_code=BROKEN, event_kinds=("raid",))
        )
    assert set(error.value.errors) == {"source"}


# --- Reward scripts ---

FULFILL: Final = 'function main() ~> Decision { chat.send("Thanks!"); Decision::Fulfill }'


@pytest.mark.asyncio
async def test_a_new_language_reward_script_decides_about_the_redemption(database: Database, flag: None) -> None:
    setup: Final = _RewardSetup(database)
    reward_script: Final = await setup.add_reward("PRINT 'redeem_fulfill'();")
    save_v3_script(setup.app_state, reward_script.script_name, FULFILL, [V3TriggerKind.REWARD])

    setup.redeem(reward_script)
    await setup.handler.wait_until_idle()

    assert setup.record().status == RedemptionStatus.FULFILLED
    (effects,) = setup.effects
    assert effects.recorded == [ChatMessageEffect("Thanks!")]


@pytest.mark.asyncio
async def test_a_new_language_reward_script_refunds_with_its_reason(database: Database, flag: None) -> None:
    setup: Final = _RewardSetup(database)
    reward_script: Final = await setup.add_reward("PRINT 'redeem_fulfill'();")
    save_v3_script(
        setup.app_state,
        reward_script.script_name,
        'function main() ~> Decision { Decision::Refund("Not today.") }',
        [V3TriggerKind.REWARD],
    )

    setup.redeem(reward_script)
    await setup.handler.wait_until_idle()

    record: Final = setup.record()
    assert (record.status, record.reason) == (RedemptionStatus.REFUNDED, "Not today.")


@pytest.mark.asyncio
async def test_without_the_flag_a_new_language_reward_script_is_refunded(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup: Final = _RewardSetup(database)
    reward_script: Final = await setup.add_reward("PRINT 'redeem_fulfill'();")
    monkeypatch.setenv(SCRIPTING_V3_ENV_VARIABLE, "1")
    save_v3_script(setup.app_state, reward_script.script_name, FULFILL, [V3TriggerKind.REWARD])
    monkeypatch.delenv(SCRIPTING_V3_ENV_VARIABLE)

    setup.redeem(reward_script)
    await setup.handler.wait_until_idle()

    record: Final = setup.record()
    assert (record.status, record.reason, record.error) == (RedemptionStatus.REFUNDED, REASON_FAILED, FLAG_NEEDED)
    assert setup.effects == []


@pytest.mark.asyncio
async def test_the_reward_editor_saves_a_new_language_script(database: Database, flag: None) -> None:
    setup: Final = _RewardSetup(database)
    reward_script: Final = await setup.add_reward("PRINT 'redeem_fulfill'();")
    save_v3_script(setup.app_state, reward_script.script_name, FULFILL, [V3TriggerKind.REWARD])
    refund: Final = 'function main() ~> Decision { Decision::Refund("No.") }'

    updated: Final = await setup.service.update(
        reward_script.id,
        RewardScriptForm(title="Read my message", cost="600", is_user_input_required=True, source_code=refund),
    )

    assert (updated.cost, updated.source_code) == (600, refund)
    script: Final = database.get_script(reward_script.script_name)
    assert script is not None and (script.language_version, script.source_code, script.script_json) == (3, refund, "")
    saved: Final = database.get_reward_script(reward_script.id)
    assert saved is not None and not is_tts_reward(saved)  # New-language scripts don't count as TTS rewards yet.

    await setup.service.delete(reward_script.id)
    assert app_state_forgot(setup, reward_script.script_name)


def app_state_forgot(setup: _RewardSetup, name: str) -> bool:
    return setup.app_state.v3_scripts.cached(name) is None and setup.database.get_script(name) is None
