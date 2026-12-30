"""Tests for the chat commands of scripts in the database (#337)."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlmodel import SQLModel

from chatbot2k.database.engine import Database
from chatbot2k.script_triggers import TriggerKind


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield database


# Chat commands of scripts in the database.


def test_a_script_added_as_a_command_is_named_after_it_and_has_it_as_trigger(database: Database) -> None:
    database.add_script(command="counter", source_code="PRINT 1;", stores=[])

    (command_script,) = database.get_command_scripts()
    assert (command_script.command, command_script.script.name) == ("counter", "counter")
    assert [trigger.kind for trigger in database.get_script_triggers("counter")] == [TriggerKind.COMMAND]


def test_removing_the_command_removes_the_script_and_its_stores(database: Database) -> None:
    database.add_script(
        command="Counter",
        source_code="STORE n = 0; PRINT n;",
        stores=[],
    )

    assert database.remove_command_case_insensitive(name="counter")

    assert database.get_scripts() == []
    assert database.get_script_triggers() == []
