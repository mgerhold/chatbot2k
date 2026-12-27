"""Tests for the migration of #435 (`b8f2c4d6e013`): the kind strips become layer strips, and nothing sounds different
afterwards. For each kind of sound, the gain before the limiter, the limiter and the gain after it are the same before
and after the upgrade (the limiter is the only part of a strip that isn't linear, so these three decide the sound)."""

import math
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Final
from typing import Optional

import pytest
from alembic import command
from alembic.config import Config

from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE
from chatbot2k.database.engine import Database
from chatbot2k.mixer import MASTER
from chatbot2k.mixer import LimiterSettings
from chatbot2k.mixer import MixerChannelState
from chatbot2k.mixer import MixerState
from chatbot2k.mixer import SoundKind
from chatbot2k.mixer import load_mixer_state

_BEFORE: Final = "a3d5f7e9b120"
_REVISION: Final = "b8f2c4d6e013"
_MIGRATIONS: Final = Path(__file__).resolve().parents[2] / "migrations"


def _db(gain: float) -> float:
    return 20.0 * math.log10(gain)


def _gain(db: float) -> float:
    return 10.0 ** (db / 20.0)


@dataclass(frozen=True)
class _Sound:
    """How a kind of sound is processed: the gain before the limiter (dB; `None`: silent), the limiter (`None`:
    bypassed, else ceiling, output gain, release, lookahead) and the gain after it (linear)."""

    pre_db: Optional[float]
    limiter: Optional[tuple[float, float, float, float]]
    post: float

    def assert_same_as(self, other: "_Sound") -> None:
        silent: Final = self.pre_db is None or self.post == 0.0
        assert silent == (other.pre_db is None or other.post == 0.0)
        if silent:
            return
        assert self.pre_db == pytest.approx(other.pre_db, abs=1e-9)  # pyright: ignore[reportUnknownMemberType]
        assert self.limiter == other.limiter
        assert self.post == pytest.approx(other.post, abs=1e-9)  # pyright: ignore[reportUnknownMemberType]


def _limiter(row: Optional[sqlite3.Row]) -> Optional[tuple[float, float, float, float]]:
    if row is None or row["is_bypassed"]:
        return None
    return (row["ceiling_db"], row["output_gain_db"], row["release_ms"], row["lookahead_ms"])


def _old_sound(connection: sqlite3.Connection, kind: SoundKind) -> _Sound:
    """Before #435: clip × layer gain (volume; off while muted or hidden) → kind strip (input gain → limiter → fader
    and mute)."""
    strip: Final = connection.execute("SELECT * FROM mixerchannelsetting WHERE channel = ?", (kind.value,)).fetchone()
    limiter: Final = connection.execute("SELECT * FROM limitersetting WHERE channel = ?", (kind.value,)).fetchone()
    layer: Final = connection.execute(
        """SELECT stagelayer.* FROM stagelayer JOIN stagesoundroute ON stagesoundroute.layer_id = stagelayer.id
        WHERE sound_kind = ?""",
        (kind.value,),
    ).fetchone()
    layer_gain = 1.0
    if layer is not None:
        silent = layer["is_muted"] or (not layer["is_visible"] and not layer["plays_while_hidden"])
        layer_gain = 0.0 if silent else layer["volume"]
    input_db: Final = 0.0 if strip is None else strip["input_gain_db"]
    pre_db: Final = None if layer_gain == 0.0 else _db(layer_gain) + input_db
    post: Final = 1.0 if strip is None else (0.0 if strip["is_muted"] else strip["volume"])
    return _Sound(pre_db=pre_db, limiter=_limiter(limiter), post=post)


def _limiter_of(strip: MixerChannelState) -> LimiterSettings:
    return next(effect for effect in strip.effects if isinstance(effect, LimiterSettings))


def _new_sound(state: MixerState, kind: SoundKind) -> _Sound:
    """After #435: clip → layer strip (input gain → limiter → fader, mute and hiding), or straight to the master."""
    layer: Final = state.route(kind)
    if layer is None:
        return _Sound(pre_db=0.0, limiter=None, post=1.0)
    limiter: Final = _limiter_of(layer.strip)
    return _Sound(
        pre_db=layer.strip.input_gain_db,
        limiter=None
        if limiter.is_bypassed
        else (limiter.ceiling_db, limiter.output_gain_db, limiter.release_ms, limiter.lookahead_ms),
        post=0.0 if layer.is_effectively_muted else layer.strip.volume,
    )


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
    connection.row_factory = sqlite3.Row
    yield connection
    connection.close()


def _strip(connection: sqlite3.Connection, channel: str, *, input_gain_db: float = 0.0, volume: float = 1.0) -> None:
    connection.execute(
        "INSERT INTO mixerchannelsetting (channel, input_gain_db, volume, is_muted, is_soloed) VALUES (?, ?, ?, 0, 0)",
        (channel, input_gain_db, volume),
    )


def _limiter_on(connection: sqlite3.Connection, channel: str, ceiling_db: float) -> None:
    connection.execute(
        "INSERT INTO limitersetting (channel, is_bypassed, ceiling_db, output_gain_db, release_ms, lookahead_ms) "
        + "VALUES (?, 0, ?, 0, 100, 5)",
        (channel, ceiling_db),
    )


def _production_like(connection: sqlite3.Connection) -> None:
    """The settings of the production mixer before #435 (approximately)."""
    _strip(connection, "soundboard", input_gain_db=3.5)
    _limiter_on(connection, "soundboard", -11.0)
    _strip(connection, "entrance_sound", input_gain_db=5.0, volume=_gain(-6.0))
    _limiter_on(connection, "entrance_sound", -12.0)
    _strip(connection, "master", volume=_gain(-4.0))
    _limiter_on(connection, "master", -12.0)
    # A row at the defaults (e.g. a fader moved and moved back).
    _strip(connection, "tts")


def _layer(
    connection: sqlite3.Connection, name: str, position: int, *, volume: float = 1.0, visible: bool = True
) -> int:
    cursor: Final = connection.execute(
        "INSERT INTO stagelayer (name, position, is_visible, volume, is_muted, plays_while_hidden) "
        + "VALUES (?, ?, ?, ?, 0, 0)",
        (name, position, visible, volume),
    )
    assert cursor.lastrowid is not None
    return cursor.lastrowid


def _route(connection: sqlite3.Connection, kind: str, layer_id: int) -> None:
    connection.execute("INSERT INTO stagesoundroute (sound_kind, layer_id) VALUES (?, ?)", (kind, layer_id))


def _upgrade_and_compare(connection: sqlite3.Connection, config: Config, database_file: Path) -> MixerState:
    connection.commit()
    before: Final = {kind: _old_sound(connection, kind) for kind in SoundKind}
    master_before: Final = (
        connection.execute("SELECT volume, is_muted FROM mixerchannelsetting WHERE channel = 'master'").fetchone(),
        connection.execute("SELECT * FROM limitersetting WHERE channel = 'master'").fetchone(),
    )

    command.upgrade(config, _REVISION)

    # No kind strips are left.
    assert [row["channel"] for row in connection.execute("SELECT channel FROM mixerchannelsetting")] == [MASTER]
    assert all(
        row["channel"] == MASTER or row["channel"].startswith("layer-")
        for row in connection.execute("SELECT channel FROM limitersetting")
    )
    # (Read with the newest models, so through the later migrations, e.g. the effect chains of #398.)
    command.upgrade(config, "head")
    state: Final = load_mixer_state(Database(database_file))
    for kind in SoundKind:
        _new_sound(state, kind).assert_same_as(before[kind])
    # The master keeps its settings.
    master_row, master_limiter = master_before
    assert state.master.volume == pytest.approx(master_row["volume"])  # pyright: ignore[reportUnknownMemberType]
    assert state.master.is_muted == bool(master_row["is_muted"])
    assert not _limiter_of(state.master).is_bypassed
    assert _limiter_of(state.master).ceiling_db == master_limiter["ceiling_db"]
    return state


def test_production_like_settings_become_layers_and_sound_the_same(
    connection: sqlite3.Connection, config: Config, database_file: Path
) -> None:
    _production_like(connection)

    state: Final = _upgrade_and_compare(connection, config, database_file)

    # The soundboard and the entrance sounds got a layer each (on top, visible, with the kind's icon); TTS (at the
    # defaults) and the overlay's sounds go straight to the master.
    assert [(layer.name, layer.icon, layer.is_visible) for layer in state.layers] == [
        ("Soundboard", "pads", True),
        ("Entrance sounds", "entrance", True),
    ]
    soundboard: Final = state.route(SoundKind.SOUNDBOARD)
    assert soundboard is not None
    assert soundboard.strip.input_gain_db == 3.5
    assert _limiter_of(soundboard.strip).ceiling_db == -11.0
    entrance: Final = state.route(SoundKind.ENTRANCE_SOUND)
    assert entrance is not None
    assert entrance.strip.volume == pytest.approx(_gain(-6.0))  # pyright: ignore[reportUnknownMemberType]
    assert state.route(SoundKind.TTS) is None
    assert state.route(SoundKind.OVERLAY) is None
    assert state.groups == ()


def test_a_kind_alone_on_its_layer_moves_onto_that_layer(
    connection: sqlite3.Connection, config: Config, database_file: Path
) -> None:
    _production_like(connection)
    sounds: Final = _layer(connection, "Sounds", 0, volume=0.5)
    _route(connection, "soundboard", sounds)

    state: Final = _upgrade_and_compare(connection, config, database_file)

    layer: Final = state.route(SoundKind.SOUNDBOARD)
    assert layer is not None
    assert (layer.id, layer.name, layer.icon) == (sounds, "Sounds", "pads")
    # The layer's volume (−6 dB) came before the input gain and the limiter.
    assert layer.strip.input_gain_db == pytest.approx(3.5 + _db(0.5))  # pyright: ignore[reportUnknownMemberType]
    assert layer.strip.volume == 1.0
    assert [layer.name for layer in state.layers] == ["Sounds", "Entrance sounds"]


def test_a_kind_on_a_shared_hidden_layer_gets_a_layer_of_its_own_above_it(
    connection: sqlite3.Connection, config: Config, database_file: Path
) -> None:
    _production_like(connection)
    background: Final = _layer(connection, "Background", 0)
    alerts: Final = _layer(connection, "Alerts", 1, volume=0.25, visible=False)
    _layer(connection, "Top", 2)
    _route(connection, "entrance_sound", alerts)
    _route(connection, "tts", alerts)
    _route(connection, "overlay", background)

    state: Final = _upgrade_and_compare(connection, config, database_file)

    assert [layer.name for layer in state.layers] == ["Background", "Alerts", "Entrance sounds", "Top", "Soundboard"]
    entrance: Final = state.route(SoundKind.ENTRANCE_SOUND)
    assert entrance is not None
    # Hidden like the layer it shared, so it stays silent until that is shown (or unmuted while hidden).
    assert not entrance.is_visible
    tts: Final = state.route(SoundKind.TTS)
    assert tts is not None
    assert tts.id == alerts


def test_a_name_that_is_taken_gets_a_number(
    connection: sqlite3.Connection, config: Config, database_file: Path
) -> None:
    _production_like(connection)
    _layer(connection, "soundboard", 0)

    state: Final = _upgrade_and_compare(connection, config, database_file)

    assert [layer.name for layer in state.layers] == ["soundboard", "Soundboard 2", "Entrance sounds"]


def test_a_fresh_install_has_only_the_master(
    connection: sqlite3.Connection, config: Config, database_file: Path
) -> None:
    connection.commit()
    command.upgrade(config, _REVISION)
    command.upgrade(config, "head")

    state: Final = load_mixer_state(Database(database_file))

    assert state.layers == ()
    assert state.groups == ()
    assert state.sound_routes == {}


def test_the_downgrade_drops_the_new_columns_and_the_groups(
    connection: sqlite3.Connection, config: Config, database_file: Path
) -> None:
    command.upgrade(config, _REVISION)
    connection.execute(
        "INSERT INTO mixergroup (name, position, icon, input_gain_db, volume, is_muted, is_soloed) "
        + "VALUES ('Effects', 0, 'queue', 0, 1, 0, 0)"
    )
    connection.commit()

    command.downgrade(config, _BEFORE)

    tables: Final = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert "mixergroup" not in tables
    columns: Final = {row[1] for row in connection.execute("PRAGMA table_info(stagelayer)")}
    assert not {"input_gain_db", "is_soloed", "icon", "group_id"} & columns
