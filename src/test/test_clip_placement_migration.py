"""Tests for the migration that adds a placement on the overlay to soundboard clips and entrance sounds (#432,
`c6a8e0f2b347`): existing clips have none (the whole canvas), and the downgrade drops the columns."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from alembic import command
from alembic.config import Config

from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE

_BEFORE: Final = "b8f2c4d6e013"
_REVISION: Final = "c6a8e0f2b347"
_MIGRATIONS: Final = Path(__file__).resolve().parents[2] / "migrations"
_COLUMNS: Final = {"placement_x", "placement_y", "placement_width", "placement_height"}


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


def _columns(connection: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}


def test_existing_clips_fill_the_screen(connection: sqlite3.Connection, config: Config) -> None:
    connection.execute("INSERT INTO soundboardcommand (name, filename, volume) VALUES ('wave', 'wave.webm', 1.0)")
    connection.execute("INSERT INTO entrancesound (twitch_user_id, filename) VALUES ('100', 'friend.webm')")
    connection.commit()

    command.upgrade(config, _REVISION)

    for table in ("soundboardcommand", "entrancesound"):
        assert connection.execute(
            f"SELECT placement_x, placement_y, placement_width, placement_height FROM {table}"  # noqa: S608
        ).fetchall() == [(None, None, None, None)]


def test_the_downgrade_drops_the_columns(connection: sqlite3.Connection, config: Config) -> None:
    command.upgrade(config, _REVISION)
    for table in ("soundboardcommand", "entrancesound"):
        assert _COLUMNS <= _columns(connection, table)

    command.downgrade(config, _BEFORE)

    for table in ("soundboardcommand", "entrancesound"):
        assert not _COLUMNS & _columns(connection, table)
