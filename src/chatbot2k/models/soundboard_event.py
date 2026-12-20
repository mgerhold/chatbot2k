from typing import final

from pydantic.main import BaseModel

from chatbot2k.mixer import SoundKind


@final
class SoundboardEvent(BaseModel):
    """Tells the overlay to play a clip (a soundboard clip, or an entrance sound)."""

    clip_url: str
    volume: float
    # The mixer channel the clip plays through.
    sound_kind: SoundKind = SoundKind.SOUNDBOARD
