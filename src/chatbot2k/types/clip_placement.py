"""Where a video clip (a soundboard clip or an entrance sound) shows on the overlay (#432): a box on the 1920×1080
canvas. The video is fitted into the box (keeping its aspect ratio). Without a placement it fills the canvas."""

from typing import Final
from typing import Optional
from typing import Self
from typing import final

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import model_validator

STAGE_WIDTH: Final = 1920
STAGE_HEIGHT: Final = 1080
MIN_CLIP_WIDTH: Final = 32
MIN_CLIP_HEIGHT: Final = 18


@final
class ClipPlacement(BaseModel):
    """A box on the canvas (pixels), inside it."""

    model_config = ConfigDict(frozen=True)

    x: int = Field(ge=0, le=STAGE_WIDTH - MIN_CLIP_WIDTH)
    y: int = Field(ge=0, le=STAGE_HEIGHT - MIN_CLIP_HEIGHT)
    width: int = Field(ge=MIN_CLIP_WIDTH, le=STAGE_WIDTH)
    height: int = Field(ge=MIN_CLIP_HEIGHT, le=STAGE_HEIGHT)

    @model_validator(mode="after")
    def _check_inside(self) -> Self:
        if self.x + self.width > STAGE_WIDTH or self.y + self.height > STAGE_HEIGHT:
            raise ValueError("The box must be inside the 1920×1080 canvas.")
        return self

    @property
    def is_full_screen(self) -> bool:
        return self.x == 0 and self.y == 0 and self.width == STAGE_WIDTH and self.height == STAGE_HEIGHT


FULL_SCREEN: Final = ClipPlacement(x=0, y=0, width=STAGE_WIDTH, height=STAGE_HEIGHT)


def placement_from_columns(
    x: Optional[int], y: Optional[int], width: Optional[int], height: Optional[int]
) -> Optional[ClipPlacement]:
    """The placement stored in a clip's columns (`None` unless all are set, or if they aren't valid any more)."""
    if x is None or y is None or width is None or height is None:
        return None
    try:
        return ClipPlacement(x=x, y=y, width=width, height=height)
    except ValueError:
        return None
