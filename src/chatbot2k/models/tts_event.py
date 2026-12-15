from typing import final

from pydantic.main import BaseModel


@final
class TtsEvent(BaseModel):
    """Tells the overlay to play a piece of synthesized speech, after any TTS audio it is still playing."""

    tts_audio_url: str
    volume: float
