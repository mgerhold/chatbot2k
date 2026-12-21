"""Tests for the taper of the mixer page's faders (#392)."""

import pytest

from chatbot2k.utils.desk_fader import SCALE
from chatbot2k.utils.desk_fader import ZERO_DB_POSITION
from chatbot2k.utils.desk_fader import db_position
from chatbot2k.utils.desk_fader import format_db
from chatbot2k.utils.desk_fader import gain_db
from chatbot2k.utils.desk_fader import position_db


@pytest.mark.parametrize(
    ("position", "db"),
    [(0.0, None), (2.0, -60.0), (44.0, -20.0), (62.0, -10.0), (82.0, 0.0), (91.0, 3.0), (100.0, 6.0)],
)
def test_positions_map_to_levels_and_back(position: float, db: float | None) -> None:
    assert position_db(position) == db
    assert db_position(db) == position


def test_0_db_is_three_quarters_up() -> None:
    assert position_db(ZERO_DB_POSITION) == 0.0
    assert db_position(gain_db(1.0)) == ZERO_DB_POSITION
    # Below −60 dB it's off.
    assert position_db(1.5) is None


def test_levels_are_rounded_to_the_faders_steps() -> None:
    assert db_position(-6.0) == 70.0
    assert db_position(-70.0) == 0.0
    assert db_position(9.0) == 100.0
    assert gain_db(0.0) is None


@pytest.mark.parametrize(
    ("db", "text"), [(None, "Off"), (0.0, "0.0 dB"), (-0.04, "0.0 dB"), (3.0, "+3.0 dB"), (-12.25, "−12.2 dB")]
)
def test_levels_are_shown_with_their_sign(db: float | None, text: str) -> None:
    assert format_db(db) == text


def test_the_scale_runs_from_off_to_plus_6_db() -> None:
    assert [tick.label for tick in SCALE] == ["+6", "0", "5", "10", "20", "30", "40", "∞"]
    assert [tick.position for tick in SCALE] == [100.0, 82.0, 72.0, 62.0, 44.0, 28.0, 14.0, 0.0]
    assert [tick.label for tick in SCALE if tick.is_zero] == ["0"]
