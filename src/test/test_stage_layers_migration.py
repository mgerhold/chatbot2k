"""Tests for the migration that adds the layers of the Stage (#346, `60479d9c4c68`): the tables are created, the sound
routes are deleted with their layer, and the downgrade drops both."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from alembic import command
from alembic.config import Config

from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE

_BEFORE: Final = "b8d3f6a1e2c7"
_REVISION: Final = "60479d9c4c68"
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


def _tables(connection: sqlite3.Connection) -> set[str]:
    return {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def test_the_upgrade_adds_the_layers_and_routes_that_go_with_their_layer(
    connection: sqlite3.Connection, config: Config
) -> None:
    command.upgrade(config, _REVISION)

    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute(
        "INSERT INTO stagelayer (id, name, position, is_visible, volume, is_muted) VALUES (1, 'Alerts', 0, 1, 1.0, 0)"
    )
    connection.execute("INSERT INTO stagesoundroute (sound_kind, layer_id) VALUES ('tts', 1)")
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "INSERT INTO stagelayer (name, position, is_visible, volume, is_muted) VALUES ('Alerts', 1, 1, 1.0, 0)"
        )
    connection.execute("DELETE FROM stagelayer WHERE id = 1")
    assert connection.execute("SELECT COUNT(*) FROM stagesoundroute").fetchone() == (0,)


def test_the_downgrade_drops_the_tables(connection: sqlite3.Connection, config: Config) -> None:
    command.upgrade(config, _REVISION)
    assert {"stagelayer", "stagesoundroute"} <= _tables(connection)

    command.downgrade(config, _BEFORE)

    assert not {"stagelayer", "stagesoundroute"} & _tables(connection)
