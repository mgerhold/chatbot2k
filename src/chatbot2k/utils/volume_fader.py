"""The volume faders of the web interface work in decibels, like on a mixing desk; volumes are saved as linear gain.

A fader position is a level in dB from `MIN_DB` to 0 dB (in steps of `STEP_DB`), or `OFF_POSITION` (one step below
`MIN_DB`), which means silent. The frontend does the same conversion (`frontend/components/clip-player.js`); keep the
two in step. Clip volumes have no boost above 0 dB (media elements can't play louder than their full volume); a Stage
layer's volume is the fader of its strip in the mixer and goes up to +6 dB (`max_db`, #435).
"""

import math
from dataclasses import dataclass
from typing import Final
from typing import final

MIN_DB: Final = -60.0
STEP_DB: Final = 0.5
# The lowest fader position: off.
OFF_POSITION: Final = MIN_DB - 1.0


def fader_position(gain: float, max_db: float = 0.0) -> float:
    """The fader position that shows a saved gain (0.0 up to `max_db`), rounded to the fader's steps."""
    if gain <= 0.0:
        return OFF_POSITION
    level: Final = 20.0 * math.log10(gain)
    if level < MIN_DB:
        return OFF_POSITION
    return min(max_db, round(level / STEP_DB) * STEP_DB)


def fader_gain(position: float, max_db: float = 0.0) -> float:
    """The gain (0.0 up to `max_db`) of a fader position."""
    if position < MIN_DB:
        return 0.0
    return 10.0 ** (min(position, max_db) / 20.0)


def fader_label(position: float) -> str:
    """How the fader shows its position, e.g. "−6.0 dB" or "Off"."""
    if position < MIN_DB:
        return "Off"
    return f"{'+' if position > 0 else ''}{position:.1f} dB".replace("-", "−")


@final
@dataclass(frozen=True)
class VolumeFader:
    """What the `volume_control` template macro needs to show a gain."""

    position: float
    label: str
    # How far the slider is filled, in percent.
    fill_percent: float
    min_position: float = OFF_POSITION
    max_position: float = 0.0
    step: float = STEP_DB


def volume_fader(gain: float, max_db: float = 0.0) -> VolumeFader:
    position: Final = fader_position(gain, max_db)
    return VolumeFader(
        position=position,
        label=fader_label(position),
        fill_percent=round((position - OFF_POSITION) / (max_db - OFF_POSITION) * 100.0, 2),
        max_position=max_db,
    )
