"""Tests for the migration that adds lanes and run modes (#342, `f4c1d8a7b302`): existing scripts run in parallel
without a lane, lanes have no changed limits, and the downgrade drops the columns and the table."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from alembic import command
from alembic.config import Config

from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE

_BEFORE: Final = "e3a7c5d9b281"
_REVISION: Final = "f4c1d8a7b302"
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
    yield connection
    connection.close()


def _columns(connection: sqlite3.Connection) -> set[str]:
    return {row[1] for row in connection.execute("PRAGMA table_info(script)")}


def _tables(connection: sqlite3.Connection) -> set[str]:
    return {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def test_existing_scripts_run_in_parallel(connection: sqlite3.Connection, config: Config) -> None:
    connection.execute("INSERT INTO script (name, source_code, script_json) VALUES ('hello', 'PRINT 1;', '{}')")
    connection.commit()

    command.upgrade(config, _REVISION)

    assert connection.execute("SELECT run_mode, lane FROM script").fetchall() == [("parallel", None)]
    assert connection.execute("SELECT * FROM lanelimits").fetchall() == []


def test_the_downgrade_drops_the_columns_and_the_table(connection: sqlite3.Connection, config: Config) -> None:
    command.upgrade(config, _REVISION)
    assert {"run_mode", "lane"} <= _columns(connection)
    assert "lanelimits" in _tables(connection)

    command.downgrade(config, _BEFORE)

    assert not {"run_mode", "lane"} & _columns(connection)
    assert "lanelimits" not in _tables(connection)
