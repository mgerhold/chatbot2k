import pytest

from chatbot2k.tts.language_detection import LinguaLanguageDetector
from chatbot2k.tts.types import TtsLanguage

_DETECTOR = LinguaLanguageDetector(default_language=TtsLanguage.GERMAN)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Willkommen zurück im Stream! Heute schaffen wir den Endboss endlich.", TtsLanguage.GERMAN),
        ("Welcome back to the stream, everyone! Today we're finishing the boss fight.", TtsLanguage.ENGLISH),
        ("Das war ein richtig guter Clutch, GG! Der Aim ist heute einfach on point.", TtsLanguage.GERMAN),
        ("Wie heißt das Spiel?", TtsLanguage.GERMAN),
        ("What game is this?", TtsLanguage.ENGLISH),
    ],
)
def test_detects_english_and_german(text: str, expected: TtsLanguage) -> None:
    assert _DETECTOR.detect(text) == expected


def test_texts_without_letters_get_the_default_language() -> None:
    assert _DETECTOR.detect("1337 !!!") == TtsLanguage.GERMAN
    assert LinguaLanguageDetector(default_language=TtsLanguage.ENGLISH).detect("1337 !!!") == TtsLanguage.ENGLISH
