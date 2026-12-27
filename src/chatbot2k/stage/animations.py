"""The animation presets of the overlay (#347): how elements enter, leave, or draw attention.

The server decides the durations and sends them with every animation, and the overlay (`frontend/overlay/
animations.js`) runs the preset for exactly that long. So the server knows when an animation ends without asking the
overlay (no acknowledgements, #345): a script's waits are timed from these durations.
"""

from enum import StrEnum
from typing import Final
from typing import Literal
from typing import final

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field


@final
class AnimationPhase(StrEnum):
    # How an element appears.
    ENTER = "enter"
    # How it leaves (it's removed afterwards).
    EXIT = "exit"
    # Drawing attention to an element that stays (e.g. a shake).
    EMPHASIS = "emphasis"


@final
class AnimationPreset(StrEnum):
    NONE = "none"
    FADE = "fade"
    POP = "pop"
    SHAKE = "shake"
    # From (in) or to (out) the left edge.
    SLIDE_LEFT = "slide-left"
    SLIDE_RIGHT = "slide-right"
    SLIDE_TOP = "slide-top"
    SLIDE_BOTTOM = "slide-bottom"


# The names scripts use, per phase. "slide-in"/"slide-out" are the left edge.
_NAMES: Final[dict[str, AnimationPreset]] = {
    "none": AnimationPreset.NONE,
    "fade": AnimationPreset.FADE,
    "fade-in": AnimationPreset.FADE,
    "fade-out": AnimationPreset.FADE,
    "pop": AnimationPreset.POP,
    "pop-in": AnimationPreset.POP,
    "pop-out": AnimationPreset.POP,
    "shake": AnimationPreset.SHAKE,
    "slide-in": AnimationPreset.SLIDE_LEFT,
    "slide-out": AnimationPreset.SLIDE_LEFT,
    "slide-in-left": AnimationPreset.SLIDE_LEFT,
    "slide-out-left": AnimationPreset.SLIDE_LEFT,
    "slide-in-right": AnimationPreset.SLIDE_RIGHT,
    "slide-out-right": AnimationPreset.SLIDE_RIGHT,
    "slide-in-top": AnimationPreset.SLIDE_TOP,
    "slide-out-top": AnimationPreset.SLIDE_TOP,
    "slide-in-bottom": AnimationPreset.SLIDE_BOTTOM,
    "slide-out-bottom": AnimationPreset.SLIDE_BOTTOM,
}

# Which names fit which phase ("slide-in" doesn't make sense as an exit).
_PHASE_NAMES: Final[dict[AnimationPhase, frozenset[str]]] = {
    AnimationPhase.ENTER: frozenset(name for name in _NAMES if "-out" not in name),
    AnimationPhase.EXIT: frozenset(name for name in _NAMES if "-in" not in name),
    AnimationPhase.EMPHASIS: frozenset({"none", "shake", "pop"}),
}

DURATIONS_MS: Final[dict[AnimationPreset, int]] = {
    AnimationPreset.NONE: 0,
    AnimationPreset.FADE: 400,
    AnimationPreset.POP: 450,
    AnimationPreset.SHAKE: 600,
    AnimationPreset.SLIDE_LEFT: 600,
    AnimationPreset.SLIDE_RIGHT: 600,
    AnimationPreset.SLIDE_TOP: 600,
    AnimationPreset.SLIDE_BOTTOM: 600,
}

# The longest animation a template may ask for.
MAX_ANIMATION_MS: Final = 10_000

# The easing functions of the overlay's tween engine (`Easing` in frontend/overlay/tween.js), for the motions of a
# template's nodes (#577).
type EasingName = Literal[
    "linear",
    "quadIn",
    "quadOut",
    "quadInOut",
    "cubicIn",
    "cubicOut",
    "cubicInOut",
    "sineInOut",
    "backIn",
    "backOut",
    "backInOut",
    "elasticOut",
]


@final
class Animation(BaseModel):
    """An animation as the overlay gets it: the preset and how long it takes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    preset: AnimationPreset
    duration_ms: int = Field(ge=0, le=MAX_ANIMATION_MS)

    @classmethod
    def of(cls, preset: AnimationPreset) -> "Animation":
        return cls(preset=preset, duration_ms=DURATIONS_MS[preset])


NO_ANIMATION: Final = Animation.of(AnimationPreset.NONE)


@final
class UnknownAnimationError(ValueError):
    pass


def animation_names(phase: AnimationPhase) -> list[str]:
    """The names scripts can use for the phase, sorted."""
    return sorted(_PHASE_NAMES[phase])


def parse_animation(name: str, phase: AnimationPhase) -> Animation:
    """The animation a script names, e.g. 'slide-in' (case and surrounding spaces don't matter)."""
    key: Final = name.strip().lower()
    if key not in _PHASE_NAMES[phase]:
        raise UnknownAnimationError(
            f"There is no {phase.value} animation '{name}'. Use one of: {', '.join(animation_names(phase))}."
        )
    return Animation.of(_NAMES[key])
