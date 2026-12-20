"""Tests for scripts with triggers (#337): the permission declaration, the check of built-in functions per trigger,
'trigger'(), and the chat commands of scripts in the database."""

import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Final
from typing import cast

import pytest
from sqlmodel import SQLModel

from chatbot2k.app_state import AppState
from chatbot2k.command_handlers.command_management_command import CommandManagementCommand
from chatbot2k.command_handlers.script_command_handler import ScriptCommandHandler
from chatbot2k.database.engine import Database
from chatbot2k.scripting_engine.analysis import check_script
from chatbot2k.scripting_engine.compiler import CompileError
from chatbot2k.scripting_engine.compiler import compile_script
from chatbot2k.scripting_engine.environment import ExecutionBudget
from chatbot2k.scripting_engine.environment import ExecutionEnvironment
from chatbot2k.scripting_engine.environment import Redemption
from chatbot2k.scripting_engine.environment import UnavailableEffects
from chatbot2k.scripting_engine.lexer import Lexer
from chatbot2k.scripting_engine.parser import Parser
from chatbot2k.scripting_engine.parser import ParserError
from chatbot2k.scripting_engine.runner import run_reward_script
from chatbot2k.scripting_engine.runner import run_script
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.scripting_engine.types.ast import Script
from chatbot2k.scripting_engine.types.ast import ScriptPermission
from chatbot2k.types.chat_command import ChatCommand
from chatbot2k.types.permission_level import PermissionLevel
from test.mock_store import MockStore
from test.test_execution import _app_state  # type: ignore[reportPrivateUsage]


def _parse(source: str) -> Script:
    return Parser("test", Lexer(source).tokenize()).parse()


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield database


# The permission declaration.


def test_scripts_without_a_permission_declaration_are_viewer_scripts() -> None:
    assert _parse("STORE n = 0; PRINT n;").permission == ScriptPermission.VIEWER


@pytest.mark.parametrize("level", ["viewer", "moderator", "broadcaster"])
def test_the_permission_is_declared_before_stores_and_parameters(level: str) -> None:
    script: Final = _parse(f"PERMISSION {level}; STORE n = 0; PARAMS name; PRINT name;")

    assert script.permission == ScriptPermission(level)
    assert [store.name for store in script.stores] == ["n"]
    assert [parameter.name for parameter in script.parameters] == ["name"]


def test_an_unknown_permission_level_is_an_error() -> None:
    with pytest.raises(ParserError, match="Unknown permission level 'admin'"):
        _parse("PERMISSION admin; PRINT 1;")


@pytest.mark.parametrize(
    "source", ["STORE n = 0; PERMISSION moderator; PRINT n;", "PARAMS a; PERMISSION viewer; PRINT a;"]
)
def test_the_permission_declaration_must_come_first(source: str) -> None:
    with pytest.raises(ParserError, match="must come first"):
        _parse(source)


def test_saved_scripts_from_before_the_declaration_are_viewer_scripts() -> None:
    saved: Final = json.loads(_parse("PRINT 1;").model_dump_json())
    del saved["permission"]

    assert Script.model_validate(saved).permission == ScriptPermission.VIEWER


@pytest.mark.parametrize(
    ("level", "expected"),
    [
        ("viewer", PermissionLevel.VIEWER),
        ("moderator", PermissionLevel.MODERATOR),
        ("broadcaster", PermissionLevel.ADMIN),
    ],
)
def test_a_script_command_requires_the_declared_level(level: str, expected: PermissionLevel) -> None:
    handler: Final = ScriptCommandHandler(
        _app_state(),
        name="secret",
        script_json=_parse(f"PERMISSION {level}; PRINT 1;").model_dump_json(),
        call_script=_never_called,
    )

    assert handler.min_required_permission_level == expected


async def _never_called(script_name: str, *args: str, environment: ExecutionEnvironment) -> str:
    raise AssertionError


# The check of built-in functions per trigger.


def test_reward_functions_are_allowed_if_every_trigger_is_a_reward() -> None:
    assert check_script(_parse("PRINT 'redeem_fulfill'();"), [TriggerKind.REWARD]) == []


def test_reward_functions_are_rejected_if_the_script_also_has_another_trigger() -> None:
    problems: Final = check_script(_parse("PRINT 'redeem_fulfill'();"), [TriggerKind.REWARD, TriggerKind.COMMAND])

    assert problems == [
        "'redeem_fulfill' can only be used in reward scripts, and this script also has other triggers (command)."
    ]


def test_scripts_without_triggers_can_only_use_functions_every_script_may_use() -> None:
    assert check_script(_parse("PRINT 'chat_send'('hi');"), []) == []
    assert check_script(_parse("PRINT 'redeem_user'();"), []) == ["'redeem_user' can only be used in reward scripts."]


@pytest.mark.parametrize("triggers", [[TriggerKind.COMMAND], [TriggerKind.REWARD], []])
def test_every_script_may_ask_for_its_trigger(triggers: list[TriggerKind]) -> None:
    decide: Final = " PRINT 'redeem_fulfill'();" if TriggerKind.REWARD in triggers else ""

    assert check_script(_parse("PRINT 'trigger'();" + decide), triggers) == []


# 'trigger'().


@pytest.mark.asyncio
async def test_trigger_tells_a_command_script_that_a_command_started_it() -> None:
    environment: Final = ExecutionEnvironment(
        persistent_store=MockStore(), effects=UnavailableEffects(), budget=ExecutionBudget(), trigger="command"
    )

    output: Final = await run_script(
        _parse("PRINT 'trigger'();"),
        arguments=[],
        environment=environment,
        call_script=_never_called,
        app_state=_app_state(),
        timeout_seconds=5,
    )

    assert output == "command"


@pytest.mark.asyncio
async def test_trigger_tells_a_reward_script_that_a_reward_started_it() -> None:
    result: Final = await run_reward_script(
        _parse("PRINT 'trigger'(); PRINT 'redeem_fulfill'();"),
        redemption=Redemption(
            redemption_id="1",
            reward_id="r",
            reward_title="Reward",
            cost=1,
            user_id="1",
            user_login="viewer",
            user_display_name="Viewer",
            user_input="",
        ),
        effects=UnavailableEffects(),
        persistent_store=MockStore(),
        call_script=_never_called,
        app_state=_app_state(),
        timeout_seconds=5,
    )

    assert result.output == "reward"


@pytest.mark.asyncio
async def test_trigger_is_not_available_in_the_initial_values_of_stores() -> None:
    compiled: Final = await compile_script("test", "STORE t = 'trigger'(); PRINT t;", TriggerKind.COMMAND, _app_state())

    assert isinstance(compiled, CompileError)
    assert "'trigger' is not available here." in str(compiled)


# Chat commands of scripts in the database.


def test_a_script_added_as_a_command_is_named_after_it_and_has_it_as_trigger(database: Database) -> None:
    database.add_script(command="counter", source_code="PRINT 1;", script_json="{}", stores=[])

    (command_script,) = database.get_command_scripts()
    assert (command_script.command, command_script.script.name) == ("counter", "counter")
    assert [trigger.kind for trigger in database.get_script_triggers("counter")] == [TriggerKind.COMMAND]


def test_removing_the_command_removes_the_script_and_its_stores(database: Database) -> None:
    database.add_script(
        command="Counter",
        source_code="STORE n = 0; PRINT n;",
        script_json="{}",
        stores=[],
    )

    assert database.remove_command_case_insensitive(name="counter")

    assert database.get_scripts() == []
    assert database.get_script_triggers() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("level", "is_public"), [("viewer", True), ("moderator", False), ("broadcaster", False)])
async def test_scripts_added_from_chat_show_their_code_publicly_only_for_viewers(
    database: Database, level: str, is_public: bool
) -> None:
    app_state: Final = SimpleNamespace(
        database=database,
        command_handlers=[],
        translations_manager=SimpleNamespace(get_translation=str),
    )
    command: Final = SimpleNamespace(arguments=["add-script", "secret", f"PERMISSION {level}; PRINT 'psst';"])

    success, _ = await CommandManagementCommand._add_script_command(  # type: ignore[reportPrivateUsage]
        cast(AppState, app_state), cast(ChatCommand, command)
    )

    assert success
    script: Final = database.get_script("secret")
    assert script is not None
    assert script.is_code_public == is_public
