"""The faders of the mixer page (#392) have a taper like a mixing desk: a position from 0 to 100 maps to a level in
dB, with more travel near 0 dB (which sits at `ZERO_DB_POSITION`, about three quarters up) and +6 dB at the top. The
bottom (0) is off. The frontend does the same conversion (`frontend/components/mixer-desk.js`); keep the two in step.
Volumes are saved as linear gain.
"""

import math
from dataclasses import dataclass
from typing import Final
from typing import final

# (position, dB) points; linear in dB between them. Below the second point the fader is off.
TAPER: Final[tuple[tuple[float, float], ...]] = (
    (2.0, -60.0),
    (14.0, -40.0),
    (28.0, -30.0),
    (44.0, -20.0),
    (62.0, -10.0),
    (72.0, -5.0),
    (82.0, 0.0),
    (100.0, 6.0),
)
ZERO_DB_POSITION: Final = 82.0
MAX_DB: Final = 6.0


def position_db(position: float) -> float | None:
    """The level of a fader position (`None`: off)."""
    if position < TAPER[0][0]:
        return None
    for (p0, d0), (p1, d1) in zip(TAPER, TAPER[1:], strict=False):
        if position <= p1:
            return d0 + (position - p0) / (p1 - p0) * (d1 - d0)
    return MAX_DB


def db_position(db: float | None) -> float:
    """The fader position that shows a level (`None` or below −60 dB: off), rounded to the fader's steps (0.5)."""
    if db is None or db < TAPER[0][1]:
        return 0.0
    for (p0, d0), (p1, d1) in zip(TAPER, TAPER[1:], strict=False):
        if db <= d1:
            return round((p0 + (db - d0) / (d1 - d0) * (p1 - p0)) * 2.0) / 2.0
    return 100.0


def gain_db(gain: float) -> float | None:
    return 20.0 * math.log10(gain) if gain > 0.0 else None


def format_db(db: float | None, unit: str = "dB") -> str:
    """E.g. "+3.0 dB", "−6.5 dB", "0.0 dB" or "Off"."""
    if db is None:
        return "Off"
    rounded: Final = round(db, 1)
    sign: Final = "+" if rounded > 0 else "−" if rounded < 0 else ""
    return f"{sign}{abs(rounded):.1f} {unit}"


@final
@dataclass(frozen=True)
class ScaleTick:
    label: str
    # Of the fader's travel, in percent.
    position: float
    is_zero: bool = False


SCALE: Final[tuple[ScaleTick, ...]] = tuple(
    ScaleTick(label=label, position=db_position(db) if db is not None else 0.0, is_zero=db == 0.0)
    for db, label in (
        (6.0, "+6"),
        (0.0, "0"),
        (-5.0, "5"),
        (-10.0, "10"),
        (-20.0, "20"),
        (-30.0, "30"),
        (-40.0, "40"),
        (None, "∞"),
    )
)
