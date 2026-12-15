import pytest

from chatbot2k.tts.text_splitting import normalize_whitespace
from chatbot2k.tts.text_splitting import split_into_chunks


def _split(text: str, *, max_length: int = 40, min_length: int = 10) -> list[str]:
    return split_into_chunks(text, max_chunk_length=max_length, min_chunk_length=min_length)


def test_a_short_text_is_one_chunk() -> None:
    assert _split("Hello chat!") == ["Hello chat!"]


def test_sentences_become_chunks() -> None:
    assert _split("This is the first one. And here is number two! Is this three?") == [
        "This is the first one.",
        "And here is number two!",
        "Is this three?",
    ]


def test_short_sentences_are_merged() -> None:
    assert _split("Hi. Ok. This sentence is long enough.") == ["Hi. Ok. This sentence is long enough."]


def test_a_short_remainder_is_merged_into_the_previous_chunk() -> None:
    assert _split("This sentence is long enough. Ok?!") == ["This sentence is long enough. Ok?!"]


def test_long_sentences_are_split_at_commas_first() -> None:
    chunks = _split("Thanks for the raid, welcome to all the raiders, have a great time here")
    assert chunks == ["Thanks for the raid,", "welcome to all the raiders,", "have a great time here"]
    assert all(len(chunk) <= 40 for chunk in chunks)


def test_long_sentences_without_commas_are_split_at_spaces() -> None:
    chunks = _split("word " * 20)
    assert all(len(chunk) <= 40 for chunk in chunks)
    assert " ".join(chunks).split() == ["word"] * 20


def test_words_longer_than_a_chunk_are_cut() -> None:
    chunks = _split("a" * 100)
    assert chunks == ["a" * 40, "a" * 40, "a" * 20]


def test_whitespace_is_normalized() -> None:
    assert normalize_whitespace("  a \n\t b  ") == "a b"
    assert _split("One  sentence.\n\nAnother   sentence.", min_length=1) == ["One sentence.", "Another sentence."]


def test_min_must_not_exceed_max() -> None:
    with pytest.raises(ValueError):
        _split("text", max_length=10, min_length=20)
