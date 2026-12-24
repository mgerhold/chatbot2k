from typing import Optional
from typing import final

from pydantic import BaseModel
from pydantic import ConfigDict

from chatbot2k.mixer import SoundKind
from chatbot2k.types.clip_placement import PlacementPick


@final
class SoundboardEvent(BaseModel):
    """Tells the overlay to play a clip (a soundboard clip, or an entrance sound)."""

    clip_url: str
    volume: float
    # The kind of sound: the overlay plays it on the layer this kind is routed to (#435), and shows a video there
    # (#432); without a route, straight into the master and above every layer.
    sound_kind: SoundKind = SoundKind.SOUNDBOARD
    # Where a video shows (`None`: the whole canvas): the clip's placement, with its random values drawn (#457).
    placement: Optional[PlacementPick] = None


@final
class ClipPreview(BaseModel):
    model_config = ConfigDict(frozen=True)

    clip_url: str
    # The clip's volume: the preview plays with sound, through the strip of its layer (#464).
    volume: float = 1.0
    sound_kind: SoundKind
    placement: Optional[PlacementPick] = None
    # Shown on the frame, e.g. "!bonk".
    label: str


@final
class ClipPreviewEvent(BaseModel):
    """Plays a video clip on the overlay with a frame around its box, while its placement is edited (#432). It plays
    with its sound, like a real play (#464); each preview is a play of its own, so several can run at once."""

    clip_preview: ClipPreview
