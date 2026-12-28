"""Tests for the migration that adds the all-time chat totals (#593, `f9c5a1b7d3e6`): additive (the counts per stream
stay as they are), one row per platform and viewer, and the downgrade drops the table."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from alembic import command
from alembic.config import Config

from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE

_BEFORE: Final = "e8b4f0a6c2d5"
_REVISION: Final = "f9c5a1b7d3e6"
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


def _insert_total(connection: sqlite3.Connection, platform: str) -> None:
    connection.execute(
        "INSERT INTO chattertotal (platform, user_id, user_login, user_display_name, message_count, stream_count, "
        + "first_message_at, last_message_at) "
        + "VALUES (?, '10', 'viewer_a', 'Viewer_A', 3, 1, '2026-12-26 18:10:00', '2026-12-26 18:30:00')",
        (platform,),
    )


def test_the_upgrade_adds_the_totals_and_keeps_the_counts_per_stream(
    connection: sqlite3.Connection, config: Config
) -> None:
    connection.execute(
        "INSERT INTO twitchstream (id, twitch_stream_id, started_at, message_count) "
        + "VALUES (1, 'stream-1', '2026-12-26 18:00:00', 3)"
    )
    connection.execute(
        "INSERT INTO twitchchattercount "
        + "(stream_id, user_id, user_login, user_display_name, message_count, last_message_at) "
        + "VALUES (1, '10', 'viewer_a', 'Viewer_A', 3, '2026-12-26 18:30:00')"
    )
    connection.commit()

    command.upgrade(config, _REVISION)

    assert connection.execute("SELECT user_login, message_count FROM twitchchattercount").fetchall() == [
        ("viewer_a", 3)
    ]
    assert connection.execute("SELECT COUNT(*) FROM chattertotal").fetchone() == (0,)
    _insert_total(connection, "TWITCH")
    _insert_total(connection, "DISCORD")
    with pytest.raises(sqlite3.IntegrityError):
        _insert_total(connection, "TWITCH")


def test_the_downgrade_drops_the_table(connection: sqlite3.Connection, config: Config) -> None:
    command.upgrade(config, _REVISION)
    assert "chattertotal" in _tables(connection)

    command.downgrade(config, _BEFORE)

    assert "chattertotal" not in _tables(connection)
