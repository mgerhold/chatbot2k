from typing import Literal
from typing import final

from pydantic.main import BaseModel


@final
class TtsEvent(BaseModel):
    """Tells the overlay to play a piece of synthesized speech, after any TTS audio it is still playing."""

    tts_audio_url: str
    volume: float


@final
class TtsStopEvent(BaseModel):
    """Tells the overlay to stop the TTS audio it is playing, and to drop the TTS audio it hasn't played yet (a
    moderator skipped the text, or turned TTS off)."""

    tts_stop: Literal[True] = True


# What the TTS player sends to the overlay.
type TtsOverlayEvent = TtsEvent | TtsStopEvent
