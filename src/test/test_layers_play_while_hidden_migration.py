"""Tests for the migration that adds "play while hidden" to the Stage layers (#433, `a3d5f7e9b120`): existing layers
stay muted while hidden, and the downgrade drops the column."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from alembic import command
from alembic.config import Config

from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE

_BEFORE: Final = "c4e9a7d2b5f1"
_REVISION: Final = "a3d5f7e9b120"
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
    return {row[1] for row in connection.execute("PRAGMA table_info(stagelayer)")}


def test_existing_layers_stay_muted_while_hidden(connection: sqlite3.Connection, config: Config) -> None:
    connection.execute(
        "INSERT INTO stagelayer (id, name, position, is_visible, volume, is_muted) VALUES (1, 'Alerts', 0, 0, 1.0, 0)"
    )
    connection.commit()

    command.upgrade(config, _REVISION)

    assert connection.execute("SELECT plays_while_hidden FROM stagelayer WHERE id = 1").fetchone() == (0,)


def test_the_downgrade_drops_the_column(connection: sqlite3.Connection, config: Config) -> None:
    command.upgrade(config, _REVISION)
    assert "plays_while_hidden" in _columns(connection)

    command.downgrade(config, _BEFORE)

    assert "plays_while_hidden" not in _columns(connection)
