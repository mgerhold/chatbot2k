"""Tests for the migration to scripts with triggers (#337, `5d2c8e1f7a93`): command scripts and reward scripts, their
stores and the redemptions keep working, and the downgrade restores the old tables."""

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from alembic import command
from alembic.config import Config

from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE
from chatbot2k.database.engine import Database
from chatbot2k.script_runs.stores import StoreKey
from chatbot2k.scripting_engine.database_persistent_store import DatabasePersistentStore
from chatbot2k.scripting_engine.lexer import Lexer
from chatbot2k.scripting_engine.parser import Parser
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.scripting_engine.types.value import NumberValue

_BEFORE: Final = "a4d9e2c6b813"
_REVISION: Final = "5d2c8e1f7a93"
_MIGRATIONS: Final = Path(__file__).resolve().parents[2] / "migrations"
_OLD_TABLES: Final = ("script", "scriptstore", "rewardscript", "rewardscriptstore", "rewardredemption")
_NOW: Final = "2026-12-01 12:00:00.000000"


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
    yield connection
    connection.close()


def _ast(name: str, source_code: str) -> str:
    return Parser(name, Lexer(source_code).tokenize()).parse().model_dump_json()


def _number(value: float) -> str:
    return json.dumps({"kind": "number", "value": value})


def _fill_old_tables(connection: sqlite3.Connection) -> None:
    counter: Final = "STORE count = 0; count = count + 1; PRINT count;"
    connection.execute("INSERT INTO script VALUES (?, ?, ?)", ("counter", counter, _ast("counter", counter)))
    # Like a real one: the command is a regular expression, the AST (and the store) has the unescaped name.
    connection.execute("INSERT INTO script VALUES (?, ?, ?)", (r"anders\+\+", counter, _ast("anders++", counter)))
    connection.execute(
        "INSERT INTO script VALUES (?, ?, ?)", ("hello", "https://example.com/hello", _ast("hello", "PRINT 'hi';"))
    )
    store_json: Final = json.dumps({"name": "count", "value": {"kind": "number_literal"}})
    connection.execute("INSERT INTO scriptstore VALUES ('counter', 'count', ?, ?)", (store_json, _number(41)))
    connection.execute("INSERT INTO scriptstore VALUES ('anders++', 'count', ?, ?)", (store_json, _number(176)))
    # Can't be read by any script.
    connection.execute("INSERT INTO scriptstore VALUES ('gone', 'count', ?, ?)", (store_json, _number(1)))

    reward_source: Final = "STORE count = 0; count = count + 1; PRINT 'redeem_fulfill'();"
    connection.execute(
        """INSERT INTO rewardscript (id, title, cost, prompt, background_color, is_user_input_required,
        global_cooldown_seconds, max_per_stream, max_per_user_per_stream, is_enabled, is_paused, source_code,
        script_json, twitch_reward_id, created_at, max_input_length, check_terms, remove_links, remove_noise,
        is_paused_for_tts) VALUES ('abc', 'Read my message', 500, 'Text', '#9147FF', 1, 60, NULL, 3, 1, 0, ?, ?,
        'twitch-abc', ?, 200, 1, 0, 1, 1)""",
        (reward_source, _ast("reward-abc", reward_source), _NOW),
    )
    connection.execute("INSERT INTO rewardscriptstore VALUES ('abc', 'count', ?, ?)", (store_json, _number(7)))
    for redemption_id, reward_script_id in (("r1", "abc"), ("r2", None)):
        connection.execute(
            """INSERT INTO rewardredemption (id, twitch_reward_id, reward_script_id, reward_title, cost, user_id,
            user_login, user_display_name, user_input, redeemed_at, status, is_review_by_script)
            VALUES (?, 'twitch-abc', ?, 'Read my message', 500, '1', 'viewer', 'Viewer', 'Hi', ?, 'fulfilled', 0)""",
            (redemption_id, reward_script_id, _NOW),
        )
    connection.commit()


def _dump(connection: sqlite3.Connection) -> dict[str, list[tuple[object, ...]]]:
    return {
        table: sorted(connection.execute(f"SELECT * FROM {table}").fetchall(), key=repr)  # noqa: S608
        for table in _OLD_TABLES
    }


def _upgrade_to_before_the_switch_over(config: Config, connection: sqlite3.Connection) -> None:
    """Up to the migration before the switch-over to the new language (c7e1a5d9b3f2), which converts the scripts, with
    the columns it adds: `Database` reads the current tables."""
    command.upgrade(config, "b4f8d2a6c0e3")
    for column in ("legacy_source", "legacy_name", "legacy_stores", "migration_notes"):
        connection.execute(f"ALTER TABLE script ADD COLUMN {column} VARCHAR")
    connection.commit()


def test_command_scripts_become_scripts_with_a_command_trigger(
    connection: sqlite3.Connection, config: Config, database_file: Path
) -> None:
    _fill_old_tables(connection)

    command.upgrade(config, _REVISION)
    _upgrade_to_before_the_switch_over(config, connection)

    database: Final = Database(database_file)
    commands: Final = {
        command_script.command: command_script.script for command_script in database.get_command_scripts()
    }
    assert {command: script.name for command, script in commands.items()} == {
        "counter": "counter",
        r"anders\+\+": "anders++",
        "hello": "hello",
    }
    assert commands["hello"].source_code == "https://example.com/hello"
    assert all(script.is_code_public for script in commands.values())
    store: Final = DatabasePersistentStore(database)
    keys: Final = {StoreKey("counter", "count"), StoreKey("anders++", "count")}
    assert store.read_values(keys) == {
        StoreKey("counter", "count"): NumberValue(value=41),
        StoreKey("anders++", "count"): NumberValue(value=176),
    }
    assert database.get_script_stores("gone") == []


def test_reward_scripts_become_scripts_with_a_reward_trigger(
    connection: sqlite3.Connection, config: Config, database_file: Path
) -> None:
    _fill_old_tables(connection)

    command.upgrade(config, _REVISION)
    _upgrade_to_before_the_switch_over(config, connection)

    database: Final = Database(database_file)
    (reward_script,) = database.get_reward_scripts()
    assert reward_script.id == "abc"
    assert reward_script.script_name == "reward-abc"
    assert (reward_script.title, reward_script.cost, reward_script.twitch_reward_id) == (
        "Read my message",
        500,
        "twitch-abc",
    )
    assert (reward_script.global_cooldown_seconds, reward_script.max_per_user_per_stream) == (60, 3)
    assert (reward_script.max_input_length, reward_script.remove_links, reward_script.is_paused_for_tts) == (
        200,
        False,
        True,
    )
    script: Final = database.get_script("reward-abc")
    assert script is not None and not script.is_code_public
    assert [trigger.kind for trigger in database.get_script_triggers("reward-abc")] == [TriggerKind.REWARD]
    store: Final = DatabasePersistentStore(database)
    assert store.read_values({StoreKey("reward-abc", "count")}) == {
        StoreKey("reward-abc", "count"): NumberValue(value=7)
    }
    redemptions: Final = {redemption.id: redemption for redemption in database.get_recent_reward_redemptions(limit=5)}
    assert redemptions["r1"].reward_script_id == "abc"
    assert database.get_reward_script("abc") is not None
    assert redemptions["r2"].reward_script_id is None


def test_downgrade_restores_the_old_tables(connection: sqlite3.Connection, config: Config) -> None:
    _fill_old_tables(connection)
    before: Final = _dump(connection)

    command.upgrade(config, _REVISION)
    command.downgrade(config, _BEFORE)

    after: Final = _dump(connection)
    # Only the store of no script is gone.
    assert after["scriptstore"] == [row for row in before["scriptstore"] if row[0] != "gone"]
    assert {table: rows for table, rows in after.items() if table != "scriptstore"} == {
        table: rows for table, rows in before.items() if table != "scriptstore"
    }


def test_upgrade_and_downgrade_an_empty_database(config: Config, database_file: Path) -> None:
    command.upgrade(config, "head")
    command.downgrade(config, _BEFORE)
    command.upgrade(config, "head")

    assert Database(database_file).get_scripts() == []
