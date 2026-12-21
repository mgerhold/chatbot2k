"""Tests for the migration that adds the compile error of scripts (#329, `c4e9a7d2b815`): existing scripts are enabled
(no error), and the downgrade drops the column without losing the scripts."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from alembic import command
from alembic.config import Config

from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE

_BEFORE: Final = "7c2e9a4d1f05"
_REVISION: Final = "c4e9a7d2b815"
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
    connection.execute(
        "INSERT INTO script (name, source_code, script_json, is_code_public) VALUES ('hello', 'PRINT 1;', '{}', 1)"
    )
    connection.commit()
    yield connection
    connection.close()


def _columns(connection: sqlite3.Connection) -> set[str]:
    return {row[1] for row in connection.execute("PRAGMA table_info(script)")}


def test_the_upgrade_adds_the_compile_error_and_existing_scripts_are_enabled(
    connection: sqlite3.Connection, config: Config
) -> None:
    command.upgrade(config, _REVISION)

    assert connection.execute("SELECT name, compile_error FROM script").fetchall() == [("hello", None)]


def test_the_downgrade_drops_the_compile_error(connection: sqlite3.Connection, config: Config) -> None:
    command.upgrade(config, _REVISION)
    assert "compile_error" in _columns(connection)

    command.downgrade(config, _BEFORE)

    assert "compile_error" not in _columns(connection)
    assert connection.execute("SELECT name FROM script").fetchall() == [("hello",)]
