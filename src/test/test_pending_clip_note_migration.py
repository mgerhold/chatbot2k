"""Tests for the migration that adds the uploader's note to pending clips (#125, `a3d5f7b9c1e2`): existing clips get
no note, and the downgrade drops the column but keeps the clips."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from alembic import command
from alembic.config import Config

from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE

_BEFORE: Final = "c7e3a9d2f514"
_REVISION: Final = "a3d5f7b9c1e2"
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
        """
        INSERT INTO pendingsoundboardclip (
            name, filename, uploader_twitch_id, uploader_twitch_login, uploader_twitch_display_name,
            may_persist_uploader_info
        ) VALUES ('airhorn', 'airhorn.mp3', '2', 'viewer', 'Viewer', 1)
        """
    )
    connection.commit()
    yield connection
    connection.close()


def _columns(connection: sqlite3.Connection) -> set[str]:
    return {row[1] for row in connection.execute("PRAGMA table_info(pendingsoundboardclip)")}


def test_the_upgrade_adds_an_empty_note(connection: sqlite3.Connection, config: Config) -> None:
    command.upgrade(config, _REVISION)

    assert connection.execute("SELECT name, note FROM pendingsoundboardclip").fetchall() == [("airhorn", None)]


def test_the_downgrade_drops_the_note(connection: sqlite3.Connection, config: Config) -> None:
    command.upgrade(config, _REVISION)
    connection.execute("UPDATE pendingsoundboardclip SET note = 'A re-upload'")
    connection.commit()

    command.downgrade(config, _BEFORE)

    assert "note" not in _columns(connection)
    assert connection.execute("SELECT name FROM pendingsoundboardclip").fetchall() == [("airhorn",)]
