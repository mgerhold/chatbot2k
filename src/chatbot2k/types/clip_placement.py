"""Where a video clip (a soundboard clip or an entrance sound) shows on the overlay (#432, #457).

A placement is a box on the 1920×1080 canvas, a rotation around the box's center (degrees, clockwise) and a crop of the
video (per edge, in percent of the video). The cropped video is fitted into the box (keeping its aspect ratio). Without
a placement the video fills the canvas.

Randomized placement (#457): X, Y, the size, the rotation and the crop can each be a range instead of a single value.
The field itself is the lower end, `*_max` the upper end. On every play, `pick` draws the values at random within these
ranges. The size is the box's width; the height follows the box's aspect ratio.

A box may reach past the canvas edges, so that only part of the clip shows (#475; the overlay cuts it off there). At
least the smallest box (32×18) of every box that can be drawn stays on the canvas (before the rotation), so a clip can't
vanish entirely, and the editor's handles stay reachable.
"""

import random
from typing import Final
from typing import Optional
from typing import Self
from typing import final

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import ValidationError
from pydantic import model_validator

STAGE_WIDTH: Final = 1920
STAGE_HEIGHT: Final = 1080
MIN_CLIP_WIDTH: Final = 32
MIN_CLIP_HEIGHT: Final = 18
MAX_ROTATION: Final = 180.0
# At most this many percent of the video can be cropped away per direction (left + right, top + bottom).
MAX_CROP_PERCENT: Final = 90.0
# How far a box may reach past the canvas edges (#475): at least MIN_CLIP_WIDTH × MIN_CLIP_HEIGHT of it stays on the
# canvas. (The left and top limits depend on the box's size; these are those of the largest box.)
MIN_X: Final = MIN_CLIP_WIDTH - STAGE_WIDTH
MIN_Y: Final = MIN_CLIP_HEIGHT - STAGE_HEIGHT
MAX_X: Final = STAGE_WIDTH - MIN_CLIP_WIDTH
MAX_Y: Final = STAGE_HEIGHT - MIN_CLIP_HEIGHT
OFF_CANVAS_ERROR: Final = (
    f"At least {MIN_CLIP_WIDTH}×{MIN_CLIP_HEIGHT} pixels of the video's box must stay on the 1920×1080 canvas."
)


@final
class PlacementCrop(BaseModel):
    """How much of the video is cut away at each edge, in percent of its width (left, right) or height (top, bottom)."""

    model_config = ConfigDict(frozen=True)

    left: float = Field(default=0.0, ge=0.0, le=MAX_CROP_PERCENT)
    top: float = Field(default=0.0, ge=0.0, le=MAX_CROP_PERCENT)
    right: float = Field(default=0.0, ge=0.0, le=MAX_CROP_PERCENT)
    bottom: float = Field(default=0.0, ge=0.0, le=MAX_CROP_PERCENT)

    @model_validator(mode="after")
    def _check_room(self) -> Self:
        if self.left + self.right > MAX_CROP_PERCENT or self.top + self.bottom > MAX_CROP_PERCENT:
            raise ValueError(f"At most {MAX_CROP_PERCENT:g} % of the video can be cropped away per direction.")
        return self

    @property
    def is_none(self) -> bool:
        return self.left == 0 and self.top == 0 and self.right == 0 and self.bottom == 0

    def covers(self, low: "PlacementCrop") -> bool:
        """Whether every edge is at least that of `low` (for the upper end of a range)."""
        return self.left >= low.left and self.top >= low.top and self.right >= low.right and self.bottom >= low.bottom


NO_CROP: Final = PlacementCrop()


@final
class PlacementPick(BaseModel):
    """One placement as the overlay draws it: the values drawn for one play (no ranges)."""

    model_config = ConfigDict(frozen=True)

    x: int
    y: int
    width: int
    height: int
    rotation: float = 0.0
    crop: PlacementCrop = NO_CROP


def _uniform(rng: random.Random, low: float, high: Optional[float]) -> float:
    return low if high is None or high <= low else rng.uniform(low, high)


@final
class ClipPlacement(BaseModel):
    """The box on the canvas (pixels; at the lower ends of the ranges), its rotation and the crop, and the upper ends of
    the randomized values (`None`: fixed)."""

    model_config = ConfigDict(frozen=True)

    x: int = Field(ge=MIN_X, le=MAX_X)
    y: int = Field(ge=MIN_Y, le=MAX_Y)
    width: int = Field(ge=MIN_CLIP_WIDTH, le=STAGE_WIDTH)
    height: int = Field(ge=MIN_CLIP_HEIGHT, le=STAGE_HEIGHT)
    rotation: float = Field(default=0.0, ge=-MAX_ROTATION, le=MAX_ROTATION)
    crop: PlacementCrop = NO_CROP
    x_max: Optional[int] = Field(default=None, ge=MIN_X, le=MAX_X)
    y_max: Optional[int] = Field(default=None, ge=MIN_Y, le=MAX_Y)
    width_max: Optional[int] = Field(default=None, ge=MIN_CLIP_WIDTH, le=STAGE_WIDTH)
    rotation_max: Optional[float] = Field(default=None, ge=-MAX_ROTATION, le=MAX_ROTATION)
    crop_max: Optional[PlacementCrop] = None

    @model_validator(mode="after")
    def _check_ranges(self) -> Self:
        if self.x_max is not None and self.x_max < self.x:
            raise ValueError("The largest X must not be less than the smallest.")
        if self.y_max is not None and self.y_max < self.y:
            raise ValueError("The largest Y must not be less than the smallest.")
        if self.width_max is not None and self.width_max < self.width:
            raise ValueError("The largest size must not be less than the smallest.")
        if self.rotation_max is not None and self.rotation_max < self.rotation:
            raise ValueError("The largest rotation must not be less than the smallest.")
        if self.crop_max is not None and not self.crop_max.covers(self.crop):
            raise ValueError("The largest crop must not be less than the smallest, at every edge.")
        if self.width_max is not None and self.height_for(self.width_max) > STAGE_HEIGHT:
            raise ValueError("The largest size must not be bigger than the 1920×1080 canvas.")
        # The smallest box at the lowest X and Y reaches farthest past the left and top edges; the field limits cover
        # the right and bottom edges (for every size).
        if self.x + self.width < MIN_CLIP_WIDTH or self.y + self.height < MIN_CLIP_HEIGHT:
            raise ValueError(OFF_CANVAS_ERROR)
        return self

    def height_for(self, width: float) -> int:
        """The height of the box at a width (a random size keeps the box's aspect ratio)."""
        return round(self.height * width / self.width)

    @property
    def is_randomized(self) -> bool:
        return any(
            value is not None for value in (self.x_max, self.y_max, self.width_max, self.rotation_max, self.crop_max)
        )

    @property
    def is_full_screen(self) -> bool:
        """The default: the whole canvas, not rotated, not cropped, nothing random (stored as no placement)."""
        return (
            self.x == 0
            and self.y == 0
            and self.width == STAGE_WIDTH
            and self.height == STAGE_HEIGHT
            and self.rotation == 0
            and self.crop.is_none
            and not self.is_randomized
        )

    def pick(self, rng: Optional[random.Random] = None) -> PlacementPick:
        """The values for one play: random within the ranges (`rng`: for tests)."""
        generator: Final = rng if rng is not None else random.Random()  # noqa: S311 # Not security-sensitive.
        width: Final = round(_uniform(generator, self.width, self.width_max))
        crop_max: Final = self.crop_max
        crop: Final = (
            self.crop
            if crop_max is None
            else PlacementCrop(
                left=round(_uniform(generator, self.crop.left, crop_max.left), 2),
                top=round(_uniform(generator, self.crop.top, crop_max.top), 2),
                right=round(_uniform(generator, self.crop.right, crop_max.right), 2),
                bottom=round(_uniform(generator, self.crop.bottom, crop_max.bottom), 2),
            )
        )
        return PlacementPick(
            x=round(_uniform(generator, self.x, self.x_max)),
            y=round(_uniform(generator, self.y, self.y_max)),
            width=width,
            height=self.height_for(width),
            rotation=round(_uniform(generator, self.rotation, self.rotation_max), 2),
            crop=crop,
        )


FULL_SCREEN: Final = ClipPlacement(x=0, y=0, width=STAGE_WIDTH, height=STAGE_HEIGHT)


def placement_from_json(stored: Optional[str]) -> Optional[ClipPlacement]:
    """The placement stored in a clip's `placement` column (`None` if there is none, or it isn't valid any more)."""
    if not stored:
        return None
    try:
        return ClipPlacement.model_validate_json(stored)
    except ValidationError:
        return None


def placement_to_json(placement: Optional[ClipPlacement]) -> Optional[str]:
    """What's stored for a placement: nothing for the default (the whole canvas)."""
    if placement is None or placement.is_full_screen:
        return None
    return placement.model_dump_json(exclude_defaults=True)


def pick_of(placement: Optional[ClipPlacement]) -> Optional[PlacementPick]:
    """The values for one play of a clip with this placement (`None`: the whole canvas)."""
    return None if placement is None else placement.pick()
