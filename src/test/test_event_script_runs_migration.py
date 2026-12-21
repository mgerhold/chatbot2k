"""Tests for the migration that adds the runs of event scripts (#340, `b8d3f6a1e2c7`): the table is created next to the
event log, its rows are deleted with their event, and the downgrade drops it."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from alembic import command
from alembic.config import Config

from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE

_BEFORE: Final = "e5b1c7a2d849"
_REVISION: Final = "b8d3f6a1e2c7"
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
        "INSERT INTO twitcheventrecord (message_id, kind, occurred_at, raw_payload, outcome) "
        + "VALUES ('follow-1', 'follow', '2026-12-21 18:00:00', '{}', NULL)"
    )
    connection.commit()
    yield connection
    connection.close()


def _tables(connection: sqlite3.Connection) -> set[str]:
    return {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def test_the_upgrade_adds_the_runs_which_are_deleted_with_their_event(
    connection: sqlite3.Connection, config: Config
) -> None:
    command.upgrade(config, _REVISION)

    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute(
        "INSERT INTO twitcheventscriptrun (message_id, script_name, started_at, output) "
        + "VALUES ('follow-1', 'alert', '2026-12-21 18:00:01', 'Thanks!')"
    )
    assert connection.execute("SELECT script_name, output FROM twitcheventscriptrun").fetchall() == [
        ("alert", "Thanks!")
    ]
    connection.execute("DELETE FROM twitcheventrecord WHERE message_id = 'follow-1'")
    assert connection.execute("SELECT COUNT(*) FROM twitcheventscriptrun").fetchone() == (0,)


def test_the_downgrade_drops_the_runs(connection: sqlite3.Connection, config: Config) -> None:
    command.upgrade(config, _REVISION)
    assert "twitcheventscriptrun" in _tables(connection)

    command.downgrade(config, _BEFORE)

    assert "twitcheventscriptrun" not in _tables(connection)
    assert connection.execute("SELECT message_id FROM twitcheventrecord").fetchall() == [("follow-1",)]
