"""Tests for the migration that adds when the monitored channels were live (#97, `e4b8c2d6f0a1`): existing channels
start without a live status, and the downgrade drops the columns but keeps the channels."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from alembic import command
from alembic.config import Config

from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE

_BEFORE: Final = "a3d5f7b9c1e2"
_REVISION: Final = "e4b8c2d6f0a1"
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
        "INSERT INTO livenotificationchannel (broadcaster_id, text_template, target_channel) "
        + "VALUES ('100', '{broadcaster} is live!', 'general')"
    )
    connection.commit()
    yield connection
    connection.close()


def _columns(connection: sqlite3.Connection) -> set[str]:
    return {row[1] for row in connection.execute("PRAGMA table_info(livenotificationchannel)")}


def test_the_upgrade_adds_an_empty_live_status(connection: sqlite3.Connection, config: Config) -> None:
    command.upgrade(config, _REVISION)

    assert connection.execute(
        "SELECT broadcaster_id, live_since, last_live_at FROM livenotificationchannel"
    ).fetchall() == [("100", None, None)]


def test_the_downgrade_drops_the_live_status(connection: sqlite3.Connection, config: Config) -> None:
    command.upgrade(config, _REVISION)
    connection.execute("UPDATE livenotificationchannel SET last_live_at = '2026-12-27 20:00:00'")
    connection.commit()

    command.downgrade(config, _BEFORE)

    assert {"live_since", "last_live_at"}.isdisjoint(_columns(connection))
    assert connection.execute("SELECT broadcaster_id FROM livenotificationchannel").fetchall() == [("100",)]
