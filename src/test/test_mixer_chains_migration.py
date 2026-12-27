"""Tests for the migration to free effect chains (#398, `f2c7a9d4b816`): every saved limiter becomes the only effect of
its strip's chain, strips without one keep the default chain, and the downgrade restores the limiters."""

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from alembic import command
from alembic.config import Config

from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE
from chatbot2k.database.engine import Database
from chatbot2k.database.tables import MixerEffectChain
from chatbot2k.mixer import EchoSettings
from chatbot2k.mixer import LimiterSettings
from chatbot2k.mixer import effects_to_json
from chatbot2k.mixer import load_mixer_state

_BEFORE: Final = "b8e2f4a6c1d3"
_REVISION: Final = "f2c7a9d4b816"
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
        "INSERT INTO stagelayer (id, name, position, is_visible, volume, is_muted) VALUES (1, 'Voices', 0, 1, 1.0, 0)"
    )
    connection.execute(
        "INSERT INTO stagelayer (id, name, position, is_visible, volume, is_muted) VALUES (2, 'Music', 1, 1, 1.0, 0)"
    )
    # (channel, ceiling_db, release_ms, lookahead_ms, is_bypassed, output_gain_db): the master's limiter on, the first
    # layer's changed but bypassed; the second layer has none saved.
    connection.executemany(
        """INSERT INTO limitersetting (channel, ceiling_db, release_ms, lookahead_ms, is_bypassed, output_gain_db)
        VALUES (?, ?, ?, ?, ?, ?)""",
        [("master", -3.0, 200.0, 4.0, 0, 2.5), ("layer-1", -6.0, 100.0, 5.0, 1, 0.0)],
    )
    connection.commit()
    yield connection
    connection.close()


def test_the_upgrade_makes_each_limiter_the_only_effect_of_its_chain(
    connection: sqlite3.Connection, database_file: Path, config: Config
) -> None:
    command.upgrade(config, _REVISION)

    rows: Final = dict(connection.execute("SELECT channel, effects_json FROM mixereffectchain").fetchall())
    assert {channel: json.loads(text) for channel, text in rows.items()} == {
        "master": [
            {
                "id": 1,
                "is_bypassed": False,
                "type": "limiter",
                "ceiling_db": -3.0,
                "output_gain_db": 2.5,
                "release_ms": 200.0,
                "lookahead_ms": 4.0,
            }
        ],
        "layer-1": [
            {
                "id": 1,
                "is_bypassed": True,
                "type": "limiter",
                "ceiling_db": -6.0,
                "output_gain_db": 0.0,
                "release_ms": 100.0,
                "lookahead_ms": 5.0,
            }
        ],
    }
    assert connection.execute("SELECT name FROM sqlite_master WHERE name = 'limitersetting'").fetchall() == []

    command.upgrade(config, "head")
    state: Final = load_mixer_state(Database(database_file))
    assert state.master.effects == (
        LimiterSettings(
            id=1, is_bypassed=False, ceiling_db=-3.0, output_gain_db=2.5, release_ms=200.0, lookahead_ms=4.0
        ),
    )
    voices: Final = state.layer(1)
    music: Final = state.layer(2)
    assert voices is not None and music is not None
    assert voices.strip.effects == (LimiterSettings(id=1, ceiling_db=-6.0),)
    # Never changed: the default chain, as before.
    assert music.strip.effects == (LimiterSettings(id=1),)


def test_the_downgrade_keeps_the_first_limiter_of_each_chain(
    connection: sqlite3.Connection, database_file: Path, config: Config
) -> None:
    command.upgrade(config, _REVISION)
    database: Final = Database(database_file)
    database.store_mixer_effect_chain(
        MixerEffectChain(
            channel="master",
            effects_json=effects_to_json(
                [
                    EchoSettings(id=2, is_bypassed=False),
                    LimiterSettings(id=1, is_bypassed=False, ceiling_db=-9.0),
                    LimiterSettings(id=3, ceiling_db=-1.0),
                ]
            ),
        )
    )
    # Every effect removed: the old version gets its default (a bypassed limiter).
    database.store_mixer_effect_chain(MixerEffectChain(channel="layer-1", effects_json="[]"))

    command.downgrade(config, _BEFORE)

    assert connection.execute(
        """SELECT channel, ceiling_db, release_ms, lookahead_ms, is_bypassed, output_gain_db FROM limitersetting
        ORDER BY channel"""
    ).fetchall() == [("master", -9.0, 100.0, 5.0, 0, 0.0)]
    assert connection.execute("SELECT name FROM sqlite_master WHERE name = 'mixereffectchain'").fetchall() == []
