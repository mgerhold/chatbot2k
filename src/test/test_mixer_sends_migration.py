"""Tests for the migration that adds the mixer's sends and group outputs (#398, `d7a3e9c5f1b4`): existing layers get no
sends, existing groups go into the master, so the mix sounds the same; the downgrade drops both columns."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from alembic import command
from alembic.config import Config

from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE
from chatbot2k.database.engine import Database
from chatbot2k.mixer import OUTPUT_MASTER
from chatbot2k.mixer import load_mixer_state

_BEFORE: Final = "c6f2d8b4e0a3"
_REVISION: Final = "d7a3e9c5f1b4"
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
        """INSERT INTO mixergroup (id, name, position, icon, input_gain_db, volume, is_muted, is_soloed)
        VALUES (1, 'Voices', 0, 'queue', 0.0, 0.5, 0, 0)"""
    )
    connection.execute(
        """INSERT INTO stagelayer (id, name, position, is_visible, volume, is_muted, group_id)
        VALUES (1, 'TTS', 0, 1, 1.0, 0, 1)"""
    )
    connection.execute(
        "INSERT INTO stagelayer (id, name, position, is_visible, volume, is_muted) VALUES (2, 'Music', 1, 1, 0.7, 0)"
    )
    connection.commit()
    yield connection
    connection.close()


def test_the_upgrade_keeps_existing_setups_unchanged(
    connection: sqlite3.Connection, database_file: Path, config: Config
) -> None:
    command.upgrade(config, _REVISION)

    assert connection.execute("SELECT id, sends_json FROM stagelayer ORDER BY id").fetchall() == [(1, "[]"), (2, "[]")]
    assert connection.execute("SELECT id, output FROM mixergroup").fetchall() == [(1, "master")]
    state: Final = load_mixer_state(Database(database_file))
    assert [layer.sends for layer in state.layers] == [(), ()]
    assert [group.output for group in state.groups] == [OUTPUT_MASTER]
    assert state.layer(1) is not None and state.layer(1).group_id == 1  # type: ignore[union-attr]
    assert state.group(1) is not None and state.group(1).strip.volume == 0.5  # type: ignore[union-attr]


def test_the_downgrade_drops_the_sends_and_outputs(
    connection: sqlite3.Connection, database_file: Path, config: Config
) -> None:
    command.upgrade(config, _REVISION)
    connection.execute('UPDATE stagelayer SET sends_json = \'[{"id": 1, "group_id": 1}]\' WHERE id = 2')
    connection.execute("UPDATE mixergroup SET output = 'none'")
    connection.commit()

    command.downgrade(config, _BEFORE)

    layer_columns: Final = {row[1] for row in connection.execute("PRAGMA table_info(stagelayer)")}
    group_columns: Final = {row[1] for row in connection.execute("PRAGMA table_info(mixergroup)")}
    assert "sends_json" not in layer_columns
    assert "output" not in group_columns
    assert connection.execute("SELECT id, name, group_id FROM stagelayer ORDER BY id").fetchall() == [
        (1, "TTS", 1),
        (2, "Music", None),
    ]
