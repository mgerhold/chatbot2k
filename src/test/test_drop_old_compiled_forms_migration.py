"""Tests for the migration that drops what only the old scripting language used (#531, `d8f2b6e0a4c7`):
`script.script_json` and `scriptstore.store_json`. The scripts, their stores and triggers stay; the downgrade adds the
columns back, empty, and the downgrade past the switch-over (`c7e1a5d9b3f2`) still works."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from alembic import command
from alembic.config import Config

from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE
from chatbot2k.database.engine import Database

_BEFORE: Final = "c7e1a5d9b3f2"
_REVISION: Final = "d8f2b6e0a4c7"
_BEFORE_THE_SWITCH_OVER: Final = "b4f8d2a6c0e3"
_MIGRATIONS: Final = Path(__file__).resolve().parents[2] / "migrations"
_SOURCE: Final = 'store count: Int = 0;\n\nfunction main() {\n    count += 1;\n    chat.reply("{count}");\n}\n'


@pytest.fixture
def database_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path: Final = tmp_path / "database.sqlite"
    monkeypatch.setenv(DATABASE_FILE_ENV_VARIABLE, str(path))
    return path


@pytest.fixture
def config() -> Config:
    # Without an ini file: the migrations' env.py would reconfigure the logging otherwise.
    config: Final = Config()
    config.set_main_option("script_location", str(_MIGRATIONS))
    return config


@pytest.fixture
def connection(database_file: Path, config: Config) -> Iterator[sqlite3.Connection]:
    command.upgrade(config, _BEFORE)
    connection = sqlite3.connect(database_file)
    connection.execute(
        """INSERT INTO script (name, source_code, script_json, is_code_public, language_version)
        VALUES ('counter', ?, '', 1, 3)""",
        (_SOURCE,),
    )
    connection.execute(
        """INSERT INTO scriptstore (script_name, store_name, store_json, value_json)
        VALUES ('counter', 'count', '', '{"type": "Int", "value": 41}')"""
    )
    connection.execute(
        "INSERT INTO scripttrigger (id, script_name, kind, argument) VALUES ('t1', 'counter', 'command', 'counter')"
    )
    connection.commit()
    yield connection
    connection.close()


def _columns(connection: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}


def _rows(connection: sqlite3.Connection) -> list[list[tuple[object, ...]]]:
    return [
        connection.execute("SELECT name, source_code, language_version FROM script").fetchall(),
        connection.execute("SELECT script_name, store_name, value_json FROM scriptstore").fetchall(),
        connection.execute("SELECT script_name, kind, argument FROM scripttrigger").fetchall(),
    ]


def test_the_upgrade_drops_the_columns_and_keeps_the_scripts(
    connection: sqlite3.Connection, config: Config, database_file: Path
) -> None:
    before: Final = _rows(connection)

    command.upgrade(config, _REVISION)

    assert "script_json" not in _columns(connection, "script")
    assert "store_json" not in _columns(connection, "scriptstore")
    assert _rows(connection) == before
    database: Final = Database(database_file)
    (command_script,) = database.get_command_scripts()
    assert (command_script.command, command_script.script.source_code) == ("counter", _SOURCE)
    assert [store.value_json for store in database.get_script_stores("counter")] == ['{"type": "Int", "value": 41}']


def test_the_downgrade_adds_the_columns_back_empty(connection: sqlite3.Connection, config: Config) -> None:
    before: Final = _rows(connection)
    command.upgrade(config, _REVISION)

    command.downgrade(config, _BEFORE)

    assert _rows(connection) == before
    assert connection.execute("SELECT script_json FROM script").fetchall() == [("",)]
    assert connection.execute("SELECT store_json FROM scriptstore").fetchall() == [("",)]


def test_a_fresh_database_goes_up_and_back_down_past_the_switch_over(config: Config, database_file: Path) -> None:
    command.upgrade(config, "head")
    command.downgrade(config, _BEFORE_THE_SWITCH_OVER)
    command.upgrade(config, "head")

    assert Database(database_file).get_scripts() == []
