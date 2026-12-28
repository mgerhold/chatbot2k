"""Tests for the migration that adds the language version and the new language's settings to scripts (#522,
`b5e1c7a3d9f2`): existing scripts are old-language scripts (version 2) with the default settings, and the downgrade
drops the columns without losing the scripts."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from alembic import command
from alembic.config import Config

from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE

_BEFORE: Final = "a7d3e5f9c214"
_REVISION: Final = "b5e1c7a3d9f2"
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
        "INSERT INTO script (name, source_code, script_json, is_code_public) VALUES ('hello', 'PRINT 1;', '{}', 1)"
    )
    connection.commit()
    yield connection
    connection.close()


def _columns(connection: sqlite3.Connection) -> set[str]:
    return {row[1] for row in connection.execute("PRAGMA table_info(script)")}


def test_the_upgrade_makes_existing_scripts_old_language_scripts(
    connection: sqlite3.Connection, config: Config
) -> None:
    command.upgrade(config, _REVISION)

    assert connection.execute("SELECT name, language_version, permission, may_control_obs FROM script").fetchall() == [
        ("hello", 2, "viewer", 0)
    ]


def test_the_downgrade_drops_the_columns(connection: sqlite3.Connection, config: Config) -> None:
    command.upgrade(config, _REVISION)
    assert {"language_version", "permission", "may_control_obs"} <= _columns(connection)

    command.downgrade(config, _BEFORE)

    assert not {"language_version", "permission", "may_control_obs"} & _columns(connection)
    assert connection.execute("SELECT name FROM script").fetchall() == [("hello",)]
