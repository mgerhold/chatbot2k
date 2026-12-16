import re
from typing import Final

# A sentence ends with ".", "!", "?" or "…" (possibly repeated, e.g. "?!"), followed by whitespace.
_SENTENCE_END: Final = re.compile(r"(?<=[.!?…])\s+")
_WHITESPACE: Final = re.compile(r"\s+")


def normalize_whitespace(text: str) -> str:
    return _WHITESPACE.sub(" ", text).strip()


def split_into_chunks(text: str, *, max_chunk_length: int, min_chunk_length: int) -> list[str]:
    """
    Splits a text into chunks that are synthesized one after another, so that playback can
    start once the first chunk is ready instead of after the whole text.

    Chunks end at sentence boundaries. Sentences shorter than `min_chunk_length` are merged
    with the next one (every chunk costs a little overhead and a short pause), and sentences
    longer than `max_chunk_length` are split at commas or, if there are none, at spaces.
    """
    if min_chunk_length > max_chunk_length:
        raise ValueError("min_chunk_length must not be greater than max_chunk_length")
    sentences: Final = [s for s in _SENTENCE_END.split(normalize_whitespace(text)) if s]
    pieces: Final = [piece for sentence in sentences for piece in _split_long(sentence, max_chunk_length)]

    chunks: Final[list[str]] = []
    current = ""
    for piece in pieces:
        candidate = f"{current} {piece}" if current else piece
        if len(candidate) <= max_chunk_length and (len(current) < min_chunk_length or not current):
            current = candidate
            continue
        chunks.append(current)
        current = piece
    if current:
        # A short remainder is merged into the previous chunk if it still fits.
        if chunks and len(current) < min_chunk_length and len(chunks[-1]) + 1 + len(current) <= max_chunk_length:
            chunks[-1] = f"{chunks[-1]} {current}"
        else:
            chunks.append(current)
    return chunks


def _split_long(sentence: str, max_length: int) -> list[str]:
    if len(sentence) <= max_length:
        return [sentence]
    for separator in (", ", " "):
        parts = sentence.split(separator)
        if len(parts) == 1:
            continue
        result: list[str] = []
        current = ""
        for i, part in enumerate(parts):
            # Keep the comma at the end of its part, so the pause stays where it belongs.
            word = part + (separator.rstrip() if i < len(parts) - 1 else "")
            candidate = f"{current} {word}" if current else word
            if len(candidate) <= max_length or not current:
                current = candidate
            else:
                result.append(current)
                current = word
        result.append(current)
        # A single part can still be too long (e.g. no spaces at all); split it further.
        return [piece for part in result for piece in _split_long(part, max_length)]
    # No separator at all: cut hard.
    return [sentence[i : i + max_length] for i in range(0, len(sentence), max_length)]
