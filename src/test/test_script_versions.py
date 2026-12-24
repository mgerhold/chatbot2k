"""Tests for the language versions of saved scripts (`chatbot2k.script_versions`, #329): outdated ASTs are compiled
again from the source code at startup; scripts that no longer compile are disabled and flagged until they are saved
again."""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from sqlmodel import SQLModel

from chatbot2k import command_scripts
from chatbot2k import library_scripts
from chatbot2k.command_handlers.loader import load_commands
from chatbot2k.command_handlers.loader import make_script_caller
from chatbot2k.command_scripts import CommandScriptForm
from chatbot2k.database.engine import Database
from chatbot2k.database.engine import ScriptStoreData
from chatbot2k.event_scripts import EventScriptsOutcome
from chatbot2k.library_scripts import LibraryForm
from chatbot2k.redemptions import REASON_FAILED
from chatbot2k.redemptions import RedemptionStatus
from chatbot2k.script_versions import is_saved_library
from chatbot2k.script_versions import recompile_outdated_scripts
from chatbot2k.script_versions import saved_language_version
from chatbot2k.scripting_engine.compiler import CompileError
from chatbot2k.scripting_engine.compiler import compile_script
from chatbot2k.scripting_engine.environment import ExecutionBudget
from chatbot2k.scripting_engine.environment import ExecutionEnvironment
from chatbot2k.scripting_engine.environment import UnavailableEffects
from chatbot2k.scripting_engine.stores import AlwaysEmptyPersistentStore
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.scripting_engine.types.ast import CURRENT_LANGUAGE_VERSION
from chatbot2k.scripting_engine.types.execution_error import ExecutionError
from chatbot2k.twitch_events.models import TwitchEventKind
from test.test_event_scripts import _follow  # type: ignore[reportPrivateUsage]
from test.test_event_scripts import _Setup as _EventSetup  # type: ignore[reportPrivateUsage]
from test.test_execution import _app_state  # type: ignore[reportPrivateUsage]
from test.test_redemptions import _Setup as _RewardSetup  # type: ignore[reportPrivateUsage]

_COUNTER: Final = "STORE count = 0; count = count + 1; PRINT count;"


class _AppState:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.config = _app_state(database).config
        self.reloads = 0
        self.command_handlers = load_commands(self)  # type: ignore[arg-type]

    def reload_command_handlers(self) -> None:
        self.reloads += 1
        self.command_handlers = load_commands(self)  # type: ignore[arg-type]


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield database


@pytest.fixture
def app_state(database: Database) -> _AppState:
    return _AppState(database)


@pytest.fixture
def newer_language(monkeypatch: pytest.MonkeyPatch) -> int:
    """Pretends that the language changed since the scripts were saved: the parser writes a newer version."""
    newer: Final = CURRENT_LANGUAGE_VERSION + 1
    monkeypatch.setattr("chatbot2k.script_versions.CURRENT_LANGUAGE_VERSION", newer)
    monkeypatch.setattr("chatbot2k.scripting_engine.parser.CURRENT_LANGUAGE_VERSION", newer)
    return newer


def _without_version(script_json: str) -> str:
    """The AST as saved before language versions existed."""
    data: Final = json.loads(script_json)
    del data["language_version"]
    return json.dumps(data)


async def _add_command(app_state: _AppState, command: str, source_code: str) -> None:
    await command_scripts.create(app_state, CommandScriptForm(command=command, source_code=source_code))  # type: ignore[arg-type]


def _save_as(database: Database, name: str, *, source_code: str, script_json: str) -> None:
    """Changes what is saved, as if an older version of the bot had saved it."""
    script: Final = database.get_script(name)
    assert script is not None
    database.update_script(
        name=name,
        source_code=source_code,
        script_json=script_json,
        stores=[],
        is_code_public=script.is_code_public,
    )
    for store in database.get_script_stores(name):  # pragma: no cover (the stores were replaced)
        raise AssertionError(store)


def test_the_saved_version_is_read_without_validating_the_ast() -> None:
    assert saved_language_version('{"name": "x", "statements": []}') == 1
    assert saved_language_version('{"language_version": 7}') == 7
    assert saved_language_version("not json") == 0
    assert saved_language_version("[1, 2]") == 0
    assert saved_language_version('{"language_version": "2"}') == 0


@pytest.mark.asyncio
async def test_new_asts_carry_the_current_version(app_state: _AppState) -> None:
    compiled: Final = await compile_script("x", "PRINT 1;", TriggerKind.COMMAND, app_state)  # type: ignore[arg-type]
    assert not isinstance(compiled, CompileError)
    assert compiled.script.language_version == CURRENT_LANGUAGE_VERSION
    assert saved_language_version(compiled.script_json) == CURRENT_LANGUAGE_VERSION


@pytest.mark.asyncio
async def test_up_to_date_scripts_are_left_alone(app_state: _AppState, database: Database) -> None:
    await _add_command(app_state, "counter", _COUNTER)
    before: Final = database.get_script("counter")

    summary: Final = await recompile_outdated_scripts(app_state)  # type: ignore[arg-type]

    assert summary.recompiled == summary.kept == summary.disabled == []
    assert database.get_script("counter") == before


@pytest.mark.asyncio
async def test_outdated_scripts_are_compiled_again_and_keep_their_store_values(
    app_state: _AppState, database: Database, newer_language: int
) -> None:
    await _add_command(app_state, "counter", _COUNTER)
    script: Final = database.get_script("counter")
    assert script is not None
    database.update_script_store_value(script_name="counter", store_name="count", value_json='{"value": 5.0}')
    database.save_recompiled_script(
        "counter", script_json=_without_version(script.script_json), stores=_stores(database, "counter")
    )

    summary: Final = await recompile_outdated_scripts(app_state)  # type: ignore[arg-type]

    assert summary.recompiled == ["counter"]
    recompiled: Final = database.get_script("counter")
    assert recompiled is not None
    assert saved_language_version(recompiled.script_json) == newer_language
    assert recompiled.compile_error is None
    store: Final = database.get_script_store(script_name="counter", store_name="count")
    assert store is not None and json.loads(store.value_json)["value"] == 5.0


def _stores(database: Database, name: str) -> list[ScriptStoreData]:
    return [
        ScriptStoreData(store_name=store.store_name, store_json=store.store_json, value_json=store.value_json)
        for store in database.get_script_stores(name)
    ]


@pytest.mark.asyncio
async def test_a_script_that_no_longer_compiles_is_disabled_until_it_is_saved(
    app_state: _AppState, database: Database, newer_language: int
) -> None:
    await _add_command(app_state, "greet", "PRINT 'hi';")
    script: Final = database.get_script("greet")
    assert script is not None
    # Code that the language doesn't accept anymore (here: a syntax error), saved with an old AST that still loads.
    _save_as(database, "greet", source_code="PRINT ;", script_json=_without_version(script.script_json))
    app_state.reload_command_handlers()
    assert [handler.name for handler in app_state.command_handlers] == ["greet"]

    summary: Final = await recompile_outdated_scripts(app_state)  # type: ignore[arg-type]

    assert summary.disabled == ["greet"]
    disabled: Final = database.get_script("greet")
    assert disabled is not None
    assert disabled.compile_error is not None and disabled.compile_error.startswith("Script parsing error:")
    # Its triggers don't fire, and other scripts can't call it.
    app_state.reload_command_handlers()
    assert app_state.command_handlers == []
    environment: Final = ExecutionEnvironment(
        persistent_store=AlwaysEmptyPersistentStore(), effects=UnavailableEffects(), budget=ExecutionBudget()
    )
    with pytest.raises(ExecutionError, match="disabled because it doesn't compile anymore"):
        await make_script_caller(app_state)("!greet", environment=environment)  # type: ignore[arg-type]

    # Saving it with code that compiles enables it again.
    await command_scripts.update(app_state, "greet", CommandScriptForm(command="greet", source_code="PRINT 'hello';"))  # type: ignore[arg-type]
    fixed: Final = database.get_script("greet")
    assert fixed is not None and fixed.compile_error is None
    assert [handler.name for handler in app_state.command_handlers] == ["greet"]


@pytest.mark.asyncio
async def test_a_disabled_script_is_retried_at_every_startup(
    app_state: _AppState, database: Database, newer_language: int
) -> None:
    await _add_command(app_state, "greet", "PRINT 'hi';")
    script: Final = database.get_script("greet")
    assert script is not None
    old_json: Final = _without_version(script.script_json)
    _save_as(database, "greet", source_code="PRINT ;", script_json=old_json)
    await recompile_outdated_scripts(app_state)  # type: ignore[arg-type]
    # E.g. a later version of the bot accepts the code again.
    database.update_script(
        name="greet", source_code="PRINT 'hi';", script_json=old_json, stores=[], is_code_public=True
    )
    database.disable_script("greet", compile_error="old error")

    summary: Final = await recompile_outdated_scripts(app_state)  # type: ignore[arg-type]

    assert summary.recompiled == ["greet"]
    enabled: Final = database.get_script("greet")
    assert enabled is not None and enabled.compile_error is None


@pytest.mark.asyncio
async def test_url_scripts_keep_their_ast_while_it_is_valid(
    app_state: _AppState, database: Database, newer_language: int
) -> None:
    await _add_command(app_state, "remote", "PRINT 'remote';")
    await _add_command(app_state, "broken", "PRINT 'remote';")
    remote: Final = database.get_script("remote")
    assert remote is not None
    _save_as(
        database,
        "remote",
        source_code="https://example.com/remote.txt",
        script_json=_without_version(remote.script_json),
    )
    _save_as(database, "broken", source_code="https://example.com/broken.txt", script_json='{"nonsense": true}')

    summary: Final = await recompile_outdated_scripts(app_state)  # type: ignore[arg-type]

    # Nothing is fetched at startup.
    assert summary.kept == ["remote"]
    assert summary.disabled == ["broken"]
    broken: Final = database.get_script("broken")
    assert broken is not None and broken.compile_error is not None and "URL" in broken.compile_error


@pytest.mark.asyncio
async def test_scripts_without_triggers_keep_their_ast_while_it_is_valid(
    app_state: _AppState, database: Database, newer_language: int
) -> None:
    compiled: Final = await compile_script("helper", "PRINT 'event_type'();", TriggerKind.EVENT, app_state)  # type: ignore[arg-type]
    assert not isinstance(compiled, CompileError)
    database.add_event_script(
        name="helper",
        source_code="PRINT 'event_type'();",
        script_json=_without_version(compiled.script_json),
        stores=[],
        event_kinds=["follow"],
    )
    database.set_event_triggers("helper", [])

    summary: Final = await recompile_outdated_scripts(app_state)  # type: ignore[arg-type]

    # Without triggers, 'event_type' isn't allowed by the checks, but other scripts may still call it.
    assert summary.kept == ["helper"]


@pytest.mark.asyncio
async def test_a_disabled_event_script_records_why_it_did_not_run(database: Database) -> None:
    setup: Final = _EventSetup(database)
    await setup.add("alert", "PRINT 'chat_send'('Hi');", TwitchEventKind.FOLLOW)
    database.disable_script("alert", compile_error="Script parsing error: nope")

    await setup.handler.handle(_follow())
    await setup.handler.wait_until_idle()

    assert setup.outcome("follow-1") == EventScriptsOutcome.FAILED
    (run,) = setup.runs("follow-1")
    assert run.error is not None and "disabled" in run.error and "nope" in run.error
    assert setup.chat("follow-1", "alert") == []


@pytest.mark.asyncio
async def test_a_disabled_reward_script_is_refunded(database: Database) -> None:
    setup: Final = _RewardSetup(database)
    reward_script: Final = await setup.add_reward("PRINT 'redeem_fulfill'();")
    database.disable_script(reward_script.script_name, compile_error="Script parsing error: nope")

    setup.redeem(reward_script)
    await setup.handler.wait_until_idle()

    record: Final = setup.record()
    assert record.status == RedemptionStatus.REFUNDED
    assert record.reason == REASON_FAILED
    assert record.error is not None and "disabled" in record.error
    assert setup.effects == []


@pytest.mark.asyncio
async def test_libraries_are_compiled_again_before_the_scripts_that_import_them(
    app_state: _AppState, database: Database, newer_language: int
) -> None:
    """#331: a script is compiled against the libraries it imports, so they come first (each after its own imports)."""
    await library_scripts.create(
        app_state,  # type: ignore[arg-type]
        LibraryForm(name="zbase", source_code="FUNCTION two() ~> number {\n    RETURN 2;\n}"),
    )
    await library_scripts.create(
        app_state,  # type: ignore[arg-type]
        LibraryForm(
            name="alerts", source_code="IMPORT zbase;\nFUNCTION four() ~> number {\n    RETURN zbase.two() * 2;\n}"
        ),
    )
    await _add_command(app_state, "four", "IMPORT alerts;\nPRINT alerts.four();")
    for name in ("zbase", "alerts", "four"):
        script = database.get_script(name)
        assert script is not None
        database.save_recompiled_script(name, script_json=_without_version(script.script_json), stores=[])

    summary: Final = await recompile_outdated_scripts(app_state)  # type: ignore[arg-type]

    assert summary.recompiled == ["zbase", "alerts", "four"]
    assert summary.disabled == []
    for name in ("zbase", "alerts", "four"):
        script = database.get_script(name)
        assert script is not None and saved_language_version(script.script_json) == newer_language
    library: Final = database.get_script("alerts")
    assert library is not None and is_saved_library(library)
