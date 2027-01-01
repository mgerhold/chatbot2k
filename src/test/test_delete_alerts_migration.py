"""Tests for the migration that deletes the alerts for the new timing model (#683, `f2b4d6a8c0e1`): the alerts, their
revisions, and their generated scripts (with triggers and stores) and templates go; scripts and templates written by
hand stay."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from alembic import command
from alembic.config import Config

from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE

_BEFORE: Final = "e1a9c3f7b5d2"
_REVISION: Final = "f2b4d6a8c0e1"
_MIGRATIONS: Final = Path(__file__).resolve().parents[2] / "migrations"
_NOW: Final = "2027-01-01 12:00:00"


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
        """INSERT INTO stage_alert (id, name, event_kind, draft_json, draft_revision, script_name, created_at,
        updated_at) VALUES ('al_a', 'Cheers', 'cheer', '{}', 1, 'alert_cheers', ?, ?)""",
        (_NOW, _NOW),
    )
    connection.execute(
        """INSERT INTO stage_alert_revision (alert_id, revision, document_json, operation_json, author, is_published,
        created_at) VALUES ('al_a', 1, '{}', '{}', 'ui', 0, ?)""",
        (_NOW,),
    )
    for name, alert in (("alert_cheers", "al_a"), ("by_hand", None)):
        connection.execute(
            """INSERT INTO script (name, source_code, is_code_public, language_version, managed_by_alert_id)
            VALUES (?, 'function main() {}', 1, 3, ?)""",
            (name, alert),
        )
        connection.execute(
            "INSERT INTO scripttrigger (id, script_name, kind, argument) VALUES (?, ?, 'event', 'cheer')",
            (f"t-{name}", name),
        )
        connection.execute(
            "INSERT INTO scriptstore (script_name, store_name, value_json) VALUES (?, 'count', '1')", (name,)
        )
    for name, alert in (("alert-cheers-otherwise", "al_a"), ("card", None)):
        connection.execute(
            """INSERT INTO stage_template (name, data, created_at, updated_at, managed_by_alert_id)
            VALUES (?, '{}', ?, ?, ?)""",
            (name, _NOW, _NOW, alert),
        )
    connection.commit()
    yield connection
    connection.close()


def _names(connection: sqlite3.Connection, query: str) -> list[object]:
    return [row[0] for row in connection.execute(query).fetchall()]


def test_the_upgrade_deletes_the_alerts_with_their_scripts_and_templates(
    connection: sqlite3.Connection, config: Config
) -> None:
    command.upgrade(config, _REVISION)

    assert _names(connection, "SELECT id FROM stage_alert") == []
    assert _names(connection, "SELECT alert_id FROM stage_alert_revision") == []
    assert _names(connection, "SELECT name FROM script") == ["by_hand"]
    assert _names(connection, "SELECT script_name FROM scripttrigger") == ["by_hand"]
    assert _names(connection, "SELECT script_name FROM scriptstore") == ["by_hand"]
    assert _names(connection, "SELECT name FROM stage_template") == ["card"]


def test_the_downgrade_keeps_what_is_left(connection: sqlite3.Connection, config: Config) -> None:
    command.upgrade(config, _REVISION)
    command.downgrade(config, _BEFORE)

    assert _names(connection, "SELECT name FROM script") == ["by_hand"]
