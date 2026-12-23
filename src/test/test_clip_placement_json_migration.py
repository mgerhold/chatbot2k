"""Tests for the migration that stores the placement of soundboard and entrance videos as JSON (#457,
`e3a7c5d9b281`): existing boxes are copied over, and the downgrade copies the box back."""

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from alembic import command
from alembic.config import Config

from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE
from chatbot2k.types.clip_placement import ClipPlacement
from chatbot2k.types.clip_placement import placement_from_json

_BEFORE: Final = "c71e4b9a2d05"
_REVISION: Final = "e3a7c5d9b281"
_MIGRATIONS: Final = Path(__file__).resolve().parents[2] / "migrations"
_COLUMNS: Final = {"placement_x", "placement_y", "placement_width", "placement_height"}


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


def _columns(connection: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}


def test_existing_boxes_are_copied_to_the_json_column(connection: sqlite3.Connection, config: Config) -> None:
    connection.execute(
        "INSERT INTO soundboardcommand (name, filename, volume, placement_x, placement_y, placement_width, "  # noqa: S608
        + "placement_height) VALUES ('wave', 'wave.webm', 1.0, 1280, 40, 600, 338)"
    )
    connection.execute("INSERT INTO soundboardcommand (name, filename, volume) VALUES ('bonk', 'bonk.mp3', 1.0)")
    connection.execute(
        "INSERT INTO entrancesound (twitch_user_id, filename, placement_x, placement_y, placement_width, "  # noqa: S608
        + "placement_height) VALUES ('100', 'friend.webm', 0, 0, 64, 36)"
    )
    connection.commit()

    command.upgrade(config, _REVISION)

    rows: Final = dict(connection.execute("SELECT name, placement FROM soundboardcommand").fetchall())
    assert placement_from_json(rows["wave"]) == ClipPlacement(x=1280, y=40, width=600, height=338)
    assert rows["bonk"] is None
    (entrance,) = connection.execute("SELECT placement FROM entrancesound").fetchone()
    assert placement_from_json(entrance) == ClipPlacement(x=0, y=0, width=64, height=36)
    for table in ("soundboardcommand", "entrancesound"):
        assert not _COLUMNS & _columns(connection, table)


def test_the_downgrade_copies_the_box_back(connection: sqlite3.Connection, config: Config) -> None:
    command.upgrade(config, _REVISION)
    placement: Final = {"x": 10, "y": 20, "width": 640, "height": 360, "rotation": 15.0, "crop": {"left": 5.0}}
    connection.execute(
        "INSERT INTO soundboardcommand (name, filename, volume, placement) VALUES ('wave', 'wave.webm', 1.0, ?)",
        (json.dumps(placement),),
    )
    connection.execute("INSERT INTO entrancesound (twitch_user_id, filename) VALUES ('100', 'friend.webm')")
    connection.commit()

    command.downgrade(config, _BEFORE)

    assert connection.execute(
        "SELECT placement_x, placement_y, placement_width, placement_height FROM soundboardcommand"
    ).fetchall() == [(10, 20, 640, 360)]
    assert connection.execute(
        "SELECT placement_x, placement_y, placement_width, placement_height FROM entrancesound"
    ).fetchall() == [(None, None, None, None)]
    for table in ("soundboardcommand", "entrancesound"):
        assert "placement" not in _columns(connection, table)
