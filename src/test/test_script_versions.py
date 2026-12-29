"""Tests for the language versions of saved scripts (`chatbot2k.script_versions`, #329): the version of a saved AST, and
disabled scripts don't run (their compiling at startup: test_language_version)."""

from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from sqlmodel import SQLModel

from chatbot2k.command_handlers.loader import load_commands
from chatbot2k.database.engine import Database
from chatbot2k.event_scripts import EventScriptsOutcome
from chatbot2k.redemptions import REASON_FAILED
from chatbot2k.redemptions import RedemptionStatus
from chatbot2k.script_versions import saved_language_version
from chatbot2k.scripting_engine.compiler import CompileError
from chatbot2k.scripting_engine.compiler import compile_script
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.scripting_engine.types.ast import CURRENT_LANGUAGE_VERSION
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
async def test_a_disabled_event_script_records_why_it_did_not_run(database: Database) -> None:
    setup: Final = _EventSetup(database)
    await setup.add("alert", 'function main() {\n    chat.send("Hi");\n}\n', TwitchEventKind.FOLLOW)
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
    reward_script: Final = await setup.add_reward("function main() ~> Decision {\n    Decision::Fulfill\n}\n")
    database.disable_script(reward_script.script_name, compile_error="Script parsing error: nope")

    setup.redeem(reward_script)
    await setup.handler.wait_until_idle()

    record: Final = setup.record()
    assert record.status == RedemptionStatus.REFUNDED
    assert record.reason == REASON_FAILED
    assert record.error is not None and "disabled" in record.error
    assert setup.effects == []
