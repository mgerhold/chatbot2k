"""Tests for the dB scale of the volume faders (the frontend converts the same way, see clip-player.js)."""

import math

import pytest

from chatbot2k.utils.volume_fader import MIN_DB
from chatbot2k.utils.volume_fader import OFF_POSITION
from chatbot2k.utils.volume_fader import fader_gain
from chatbot2k.utils.volume_fader import fader_label
from chatbot2k.utils.volume_fader import fader_position
from chatbot2k.utils.volume_fader import volume_fader


@pytest.mark.parametrize(
    ("gain", "position"),
    [
        (1.0, 0.0),
        (0.5, -6.0),
        (0.1, -20.0),
        (0.001, -60.0),
        (0.0009, OFF_POSITION),
        (0.0, OFF_POSITION),
        # Out of range (can't be saved, but mustn't break the page).
        (1.5, 0.0),
        (-0.1, OFF_POSITION),
    ],
)
def test_a_gain_is_shown_at_its_level_in_db(gain: float, position: float) -> None:
    assert fader_position(gain) == position


def test_positions_are_rounded_to_half_a_db() -> None:
    assert fader_position(10 ** (-12.3 / 20)) == -12.5
    assert fader_position(10 ** (-12.2 / 20)) == -12.0


@pytest.mark.parametrize("position", [0.0, -0.5, -6.0, -20.0, -37.5, MIN_DB])
def test_a_position_saves_the_gain_it_shows(position: float) -> None:
    assert math.isclose(20 * math.log10(fader_gain(position)), position)
    assert fader_position(fader_gain(position)) == position


def test_the_lowest_position_is_off() -> None:
    assert fader_gain(OFF_POSITION) == 0.0
    assert fader_label(OFF_POSITION) == "Off"


def test_labels_show_the_level_with_a_real_minus_sign() -> None:
    assert fader_label(0.0) == "0.0 dB"
    assert fader_label(-6.0) == "−6.0 dB"
    assert fader_label(-12.5) == "−12.5 dB"


def test_the_slider_fill_goes_from_off_to_0_db() -> None:
    assert volume_fader(0.0).fill_percent == 0.0
    assert volume_fader(1.0).fill_percent == 100.0
