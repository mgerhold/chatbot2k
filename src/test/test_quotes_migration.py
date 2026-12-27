"""Tests for the migration that adds quotes (#282, `b8e2f4a6c1d3`): the IDs of deleted quotes aren't used again, and
the downgrade drops the table."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from alembic import command
from alembic.config import Config

from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE

_BEFORE: Final = "e4b8c2d6f0a1"
_REVISION: Final = "b8e2f4a6c1d3"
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


def _insert(connection: sqlite3.Connection, text: str) -> int:
    cursor: Final = connection.execute(
        """
        INSERT INTO quote (status, chat_platform, quoted_platform, quoted_login, quoted_display_name, original_text,
            created_at)
        VALUES ('approved', 'twitch', 'twitch', 'funny', 'Funny', ?, '2026-12-27 18:00:00')
        """,
        (text,),
    )
    connection.commit()
    assert cursor.lastrowid is not None
    return cursor.lastrowid


def _tables(connection: sqlite3.Connection) -> set[str]:
    return {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def test_the_ids_of_deleted_quotes_arent_used_again(connection: sqlite3.Connection, config: Config) -> None:
    command.upgrade(config, _REVISION)

    assert _insert(connection, "one") == 1
    assert _insert(connection, "two") == 2
    connection.execute("DELETE FROM quote WHERE id = 2")
    connection.commit()

    assert _insert(connection, "three") == 3
    assert connection.execute("SELECT is_hidden_while_banned FROM quote WHERE id = 3").fetchone() == (0,)


def test_the_downgrade_drops_the_table(connection: sqlite3.Connection, config: Config) -> None:
    command.upgrade(config, _REVISION)
    assert "quote" in _tables(connection)

    command.downgrade(config, _BEFORE)

    assert "quote" not in _tables(connection)
