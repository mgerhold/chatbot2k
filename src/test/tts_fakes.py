"""TTS test doubles for the route tests: an engine that synthesizes silence instantly, and a player using it."""

from typing import Final
from typing import final
from typing import override

from chatbot2k.models.tts_event import TtsOverlayEvent
from chatbot2k.tts.audio_store import TtsAudioStore
from chatbot2k.tts.engine import TtsEngine
from chatbot2k.tts.language_detection import LanguageDetector
from chatbot2k.tts.player import TtsPlayer
from chatbot2k.tts.types import SynthesizedAudio
from chatbot2k.tts.types import TtsLanguage


@final
class SilentEngine(TtsEngine):
    @override
    async def synthesize(self, text: str, language: TtsLanguage) -> SynthesizedAudio:
        return SynthesizedAudio(wav=b"", duration_seconds=1.0)


@final
class EnglishDetector(LanguageDetector):
    @override
    def detect(self, text: str) -> TtsLanguage:
        return TtsLanguage.ENGLISH


@final
class RecordingPlayer:
    """A TTS player (not running: texts stay queued) and what it sent to the overlay."""

    def __init__(self) -> None:
        self.overlay: Final[list[TtsOverlayEvent]] = []

        async def publish(event: TtsOverlayEvent) -> None:
            self.overlay.append(event)

        self.player: Final = TtsPlayer(
            engine=SilentEngine(), language_detector=EnglishDetector(), audio_store=TtsAudioStore(), publish=publish
        )
