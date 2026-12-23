"""Tests for the migration that marks the event script runs of replays (#418, `a3f9d2c7e418`): existing runs count as
runs when their event came in, and the downgrade drops the column but keeps the runs."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from alembic import command
from alembic.config import Config

from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE

_BEFORE: Final = "e8b2c4d6f013"
_REVISION: Final = "a3f9d2c7e418"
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
        + "VALUES ('follow-1', 'follow', '2026-12-21 18:00:00', '{}', 'ran')"
    )
    connection.execute(
        "INSERT INTO twitcheventscriptrun (message_id, script_name, started_at, output) "
        + "VALUES ('follow-1', 'alert', '2026-12-21 18:00:01', 'Thanks!')"
    )
    connection.commit()
    yield connection
    connection.close()


def _columns(connection: sqlite3.Connection) -> set[str]:
    return {row[1] for row in connection.execute("PRAGMA table_info(twitcheventscriptrun)")}


def test_existing_runs_are_no_replays(connection: sqlite3.Connection, config: Config) -> None:
    command.upgrade(config, _REVISION)

    assert connection.execute("SELECT script_name, replayed_at FROM twitcheventscriptrun").fetchall() == [
        ("alert", None)
    ]


def test_the_downgrade_drops_the_column_and_keeps_the_runs(connection: sqlite3.Connection, config: Config) -> None:
    command.upgrade(config, _REVISION)
    assert "replayed_at" in _columns(connection)

    command.downgrade(config, _BEFORE)

    assert "replayed_at" not in _columns(connection)
    assert connection.execute("SELECT script_name, output FROM twitcheventscriptrun").fetchall() == [
        ("alert", "Thanks!")
    ]
