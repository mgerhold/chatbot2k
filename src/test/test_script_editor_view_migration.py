"""Tests for the migration that adds the script editor view to user profiles (#436, `d4e7a1b9c352`): existing
profiles have none (the editors open with the code), and the downgrade drops the column."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from alembic import command
from alembic.config import Config

from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE

_BEFORE: Final = "c6a8e0f2b347"
_REVISION: Final = "d4e7a1b9c352"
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
    return {row[1] for row in connection.execute("PRAGMA table_info(userprofile)")}


def test_existing_profiles_have_no_view(connection: sqlite3.Connection, config: Config) -> None:
    connection.execute("INSERT INTO userprofile (twitch_user_id, email_is_verified) VALUES ('100', 0)")
    connection.commit()

    command.upgrade(config, _REVISION)

    assert connection.execute("SELECT script_editor_view FROM userprofile").fetchall() == [(None,)]


def test_the_downgrade_drops_the_column(connection: sqlite3.Connection, config: Config) -> None:
    command.upgrade(config, _REVISION)
    assert "script_editor_view" in _columns(connection)

    command.downgrade(config, _BEFORE)

    assert "script_editor_view" not in _columns(connection)
