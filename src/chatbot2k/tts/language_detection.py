from abc import ABC
from abc import abstractmethod
from functools import cached_property
from typing import Final
from typing import final
from typing import override

from lingua import Language
from lingua import LanguageDetector as LinguaDetector
from lingua import LanguageDetectorBuilder

from chatbot2k.tts.types import TtsLanguage

_LINGUA_LANGUAGES: Final = {
    Language.ENGLISH: TtsLanguage.ENGLISH,
    Language.GERMAN: TtsLanguage.GERMAN,
}


class LanguageDetector(ABC):
    @abstractmethod
    def detect(self, text: str) -> TtsLanguage: ...


@final
class LinguaLanguageDetector(LanguageDetector):
    """
    Picks English or German with Lingua (high accuracy mode). Messages that aren't clearly
    either language (e.g. "gg") get the default language.

    A confidence threshold with a fallback to the default language was tried during the
    investigation and made the results worse, so the detector always takes Lingua's pick.
    """

    def __init__(self, default_language: TtsLanguage) -> None:
        self._default_language: Final = default_language

    @cached_property
    def _detector(self) -> LinguaDetector:
        return LanguageDetectorBuilder.from_languages(*_LINGUA_LANGUAGES).build()

    @override
    def detect(self, text: str) -> TtsLanguage:
        language: Final = self._detector.detect_language_of(text)
        if language is None:
            return self._default_language
        return _LINGUA_LANGUAGES[language]
