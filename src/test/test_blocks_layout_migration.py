"""Tests for the migration that adds the layout of the blocks to scripts (#436, `e8b2c4d6f013`): existing
scripts have none (their blocks open in one stack), and the downgrade drops the column."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from alembic import command
from alembic.config import Config

from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE

_BEFORE: Final = "d4e7a1b9c352"
_REVISION: Final = "e8b2c4d6f013"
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


def test_existing_scripts_have_no_layout(connection: sqlite3.Connection, config: Config) -> None:
    connection.execute("INSERT INTO script (name, source_code, script_json) VALUES ('hello', 'PRINT 1;', '{}')")
    connection.commit()

    command.upgrade(config, _REVISION)

    assert connection.execute("SELECT blocks_layout FROM script").fetchall() == [(None,)]


def test_the_downgrade_drops_the_column(connection: sqlite3.Connection, config: Config) -> None:
    command.upgrade(config, _REVISION)
    assert "blocks_layout" in _columns(connection)

    command.downgrade(config, _BEFORE)

    assert "blocks_layout" not in _columns(connection)
