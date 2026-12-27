"""Tests for the migration that adds the table for per-user store values (#521, `a7d3e5f9c214`): additive (existing
scripts and stores stay as they are), rows are deleted with their script, and the downgrade drops the table."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from alembic import command
from alembic.config import Config

from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE

_BEFORE: Final = "f2c7a9d4b816"
_REVISION: Final = "a7d3e5f9c214"
_MIGRATIONS: Final = Path(__file__).resolve().parents[2] / "migrations"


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
    connection.execute("PRAGMA foreign_keys=ON")
    yield connection
    connection.close()


def _tables(connection: sqlite3.Connection) -> set[str]:
    return {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def test_the_table_is_added_and_existing_stores_stay(connection: sqlite3.Connection, config: Config) -> None:
    connection.execute("INSERT INTO script (name, source_code, script_json) VALUES ('points', '', '{}')")
    connection.execute(
        "INSERT INTO scriptstore (script_name, store_name, store_json, value_json) VALUES ('points', 'n', '{}', '1')"
    )
    connection.commit()

    command.upgrade(config, _REVISION)

    assert connection.execute("SELECT script_name, store_name, value_json FROM scriptstore").fetchall() == [
        ("points", "n", "1")
    ]
    assert connection.execute("SELECT * FROM userstorevalue").fetchall() == []
    connection.execute(
        "INSERT INTO userstorevalue (script_name, store_name, platform, user_id, login, display_name, value_json) "
        + "VALUES ('points', 'points', 'twitch', '1', 'ann', 'Ann', '5')"
    )
    connection.commit()
    connection.execute("DELETE FROM script WHERE name = 'points'")
    connection.commit()
    assert connection.execute("SELECT * FROM userstorevalue").fetchall() == []  # Deleted with the script.


def test_the_downgrade_drops_the_table(connection: sqlite3.Connection, config: Config) -> None:
    command.upgrade(config, _REVISION)
    assert "userstorevalue" in _tables(connection)

    command.downgrade(config, _BEFORE)

    assert "userstorevalue" not in _tables(connection)
