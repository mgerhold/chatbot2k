"""Tests for the migration to mixer channel strips (#392, `e5b1c7a2d849`): the limiter's input gain moves to the
channel, `is_enabled` becomes `is_bypassed`, and the downgrade restores the old columns."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from alembic import command
from alembic.config import Config

from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE
from chatbot2k.database.engine import Database
from chatbot2k.mixer import LimiterSettings
from chatbot2k.mixer import MixerChannel
from chatbot2k.mixer import MixerChannelState
from chatbot2k.mixer import load_mixer_state

_BEFORE: Final = "c3f8a1d6e924"
_REVISION: Final = "e5b1c7a2d849"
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
    # As in production: limiters on with input gain (one without a channel row), the master's input gain is dropped.
    connection.executemany(
        "INSERT INTO mixerchannelsetting VALUES (?, ?, ?)",
        [("master", 1.0, 0), ("entrance_sound", 0.5, 1), ("tts", 1.0, 0)],
    )
    connection.executemany(
        "INSERT INTO limitersetting VALUES (?, ?, ?, ?, ?, ?)",
        [
            ("soundboard", 1, -12.0, 6.0, 100.0, 5.0),
            ("master", 1, -12.0, 3.0, 150.0, 4.0),
            ("entrance_sound", 1, -10.0, 5.0, 100.0, 5.0),
            # Off: its input gain did nothing.
            ("tts", 0, -1.0, 9.0, 100.0, 5.0),
        ],
    )
    connection.commit()
    yield connection
    connection.close()


def test_the_upgrade_moves_the_limiter_input_gain_to_the_channel(
    connection: sqlite3.Connection, database_file: Path, config: Config
) -> None:
    command.upgrade(config, _REVISION)

    state: Final = load_mixer_state(Database(database_file))
    assert state.channel(MixerChannel.SOUNDBOARD) == MixerChannelState(
        input_gain_db=6.0, effects=(LimiterSettings(is_bypassed=False, ceiling_db=-12.0),)
    )
    assert state.channel(MixerChannel.ENTRANCE_SOUND) == MixerChannelState(
        input_gain_db=5.0, volume=0.5, is_muted=True, effects=(LimiterSettings(is_bypassed=False, ceiling_db=-10.0),)
    )
    assert state.channel(MixerChannel.TTS) == MixerChannelState(effects=(LimiterSettings(is_bypassed=True),))
    assert state.channel(MixerChannel.MASTER) == MixerChannelState(
        effects=(LimiterSettings(is_bypassed=False, ceiling_db=-12.0, release_ms=150.0, lookahead_ms=4.0),)
    )


def test_the_downgrade_restores_the_old_columns(
    connection: sqlite3.Connection, database_file: Path, config: Config
) -> None:
    command.upgrade(config, _REVISION)
    connection.execute("UPDATE mixerchannelsetting SET volume = 1.5 WHERE channel = 'tts'")
    connection.commit()

    command.downgrade(config, _BEFORE)

    assert connection.execute("SELECT * FROM limitersetting ORDER BY channel").fetchall() == [
        ("entrance_sound", -10.0, 100.0, 5.0, 1, 5.0),
        ("master", -12.0, 150.0, 4.0, 1, 0.0),
        ("soundboard", -12.0, 100.0, 5.0, 1, 6.0),
        ("tts", -1.0, 100.0, 5.0, 0, 0.0),
    ]
    assert connection.execute("SELECT * FROM mixerchannelsetting ORDER BY channel").fetchall() == [
        ("entrance_sound", 0.5, 1),
        ("master", 1.0, 0),
        ("soundboard", 1.0, 0),
        ("tts", 1.0, 0),
    ]
