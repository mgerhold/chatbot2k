"""Tests for the migration that adds the persistent elements of the overlay (#347, `7c2e9a4d1f05`)."""

import sqlite3
from pathlib import Path
from typing import Final

import pytest
from alembic import command
from alembic.config import Config

from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE

_BEFORE: Final = "60479d9c4c68"
_REVISION: Final = "7c2e9a4d1f05"
_MIGRATIONS: Final = Path(__file__).resolve().parents[2] / "migrations"


def _tables(connection: sqlite3.Connection) -> set[str]:
    return {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def test_the_upgrade_adds_the_table_and_the_downgrade_drops_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path: Final = tmp_path / "database.sqlite"
    monkeypatch.setenv(DATABASE_FILE_ENV_VARIABLE, str(path))
    # Without an ini file: the migrations' env.py would reconfigure the logging otherwise.
    config: Final = Config()
    config.set_main_option("script_location", str(_MIGRATIONS))
    command.upgrade(config, _BEFORE)

    command.upgrade(config, _REVISION)
    connection: Final = sqlite3.connect(path)
    try:
        assert "stageelement" in _tables(connection)
        connection.execute(
            "INSERT INTO stageelement (id, data, created_at) VALUES ('el-1', '{}', '2026-12-21 12:00:00')"
        )
        connection.commit()
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO stageelement (id, data, created_at) VALUES ('el-1', '{}', '2026-12-21 12:00:00')"
            )
    finally:
        connection.close()

    command.downgrade(config, _BEFORE)
    connection_after: Final = sqlite3.connect(path)
    try:
        assert "stageelement" not in _tables(connection_after)
    finally:
        connection_after.close()
