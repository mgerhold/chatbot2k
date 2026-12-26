"""Tests for the migration that adds the chat activity (#366, `c7e3a9d2f514`): the streams and the counts per viewer,
which are deleted with their stream, and the downgrade drops both."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from alembic import command
from alembic.config import Config

from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE

_BEFORE: Final = "f2a6c8e1d4b9"
_REVISION: Final = "c7e3a9d2f514"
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


def test_the_upgrade_adds_the_streams_and_the_counts_which_are_deleted_with_their_stream(
    connection: sqlite3.Connection, config: Config
) -> None:
    command.upgrade(config, _REVISION)

    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute(
        "INSERT INTO twitchstream (id, twitch_stream_id, started_at, message_count) "
        + "VALUES (1, 'stream-1', '2026-12-26 18:00:00', 3)"
    )
    connection.execute(
        "INSERT INTO twitchchattercount "
        + "(stream_id, user_id, user_login, user_display_name, message_count, last_message_at) "
        + "VALUES (1, '10', 'alice', 'Alice', 3, '2026-12-26 18:30:00')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "INSERT INTO twitchstream (twitch_stream_id, started_at, message_count) "
            + "VALUES ('stream-1', '2026-12-27 18:00:00', 0)"
        )
    assert connection.execute("SELECT user_login, message_count FROM twitchchattercount").fetchall() == [("alice", 3)]

    connection.execute("DELETE FROM twitchstream WHERE id = 1")

    assert connection.execute("SELECT COUNT(*) FROM twitchchattercount").fetchone() == (0,)


def test_the_downgrade_drops_the_tables(connection: sqlite3.Connection, config: Config) -> None:
    command.upgrade(config, _REVISION)
    assert {"twitchstream", "twitchchattercount"} <= _tables(connection)

    command.downgrade(config, _BEFORE)

    assert not {"twitchstream", "twitchchattercount"} & _tables(connection)
