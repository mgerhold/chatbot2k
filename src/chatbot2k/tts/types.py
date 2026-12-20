from enum import StrEnum
from typing import final

from pydantic import BaseModel
from pydantic import ConfigDict


@final
class TtsLanguage(StrEnum):
    ENGLISH = "en"
    GERMAN = "de"


@final
class SynthesizedAudio(BaseModel):
    model_config = ConfigDict(frozen=True)

    # A complete WAV file.
    wav: bytes
    duration_seconds: float


@final
class TtsOutcome(StrEnum):
    PLAYED = "played"
    # Synthesis failed; the parts of the text that were synthesized before the failure were played.
    FAILED = "failed"
    # A moderator stopped it (`!tts skip`), or TTS was turned off, before or while it was played.
    SKIPPED = "skipped"
