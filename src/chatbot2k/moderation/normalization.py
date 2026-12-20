"""Normalizing texts for the blocked-term check.

TTS reads many creative spellings out like the plain word, so the check compares normalized words: lower case,
letters of other scripts that look like Latin letters mapped to them, accents removed, leetspeak mapped (`1→i`,
`3→e`, `0→o`, …) and a few spellings that sound the same unified (`ph→f`, `ck→k`, `q→k`, `z→s`). Repeated letters
are handled by the matching (see `checks`), not here, so that e.g. "ass" doesn't become "as".

Blocked terms are normalized the same way, so both sides always agree, also for words of other scripts (e.g. Russian).
"""

import re
import unicodedata
from typing import Final

# Letters of other scripts that look like Latin letters (lower case, after `casefold`).
_LOOKALIKES: Final = str.maketrans(
    {
        # Cyrillic
        "а": "a",
        "е": "e",
        "о": "o",
        "р": "p",
        "с": "c",
        "у": "y",
        "х": "x",
        "к": "k",
        "м": "m",
        "т": "t",
        "і": "i",
        "ј": "j",
        "ѕ": "s",
        "ԁ": "d",
        "һ": "h",
        # Greek
        "α": "a",
        "ο": "o",
        "ρ": "p",
        "ν": "v",
        "ι": "i",
        "κ": "k",
        "τ": "t",
        "υ": "u",
        "ε": "e",
    }
)
# German umlauts as they are written without them, so that "möse" and "moese" are the same.
_UMLAUTS: Final = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue"})
_LEET_DIGITS: Final = str.maketrans("013457", "oieast")
_LETTER: Final = r"[^\W\d_]"
# Symbols used for letters. "@" only after a letter, so that mentions ("@name") stay as they are; "!" and "|" only
# between letters, so that "fuck!" doesn't become "fucki".
_LEET_SYMBOLS: Final = (
    (re.compile(rf"(?<={_LETTER})@+"), "a"),
    (re.compile(rf"(?<={_LETTER})\$+|\$+(?={_LETTER})"), "s"),
    (re.compile(rf"(?<={_LETTER})€+|€+(?={_LETTER})"), "e"),
    (re.compile(rf"(?<={_LETTER})[!|]+(?={_LETTER})"), "i"),
)
_SOUND_ALIKES: Final = (("ph", "f"), ("ck", "k"), ("q", "k"), ("z", "s"))
# Characters that stand for hidden letters ("f*ck", "sh#t").
MASK_CHARACTERS: Final = "*#"
_TOKEN: Final = re.compile(r"[^\W_]+(?:['’*#]+[^\W_]+)*[*#]*|[*#]+[^\W_]+(?:['’*#]+[^\W_]+)*[*#]*")


def _replace_run(match: re.Match[str], replacement: str) -> str:
    return replacement * len(match.group())


def _remove_latin_accents(text: str) -> str:
    """Removes accents from Latin letters only: for other scripts, the marks can change the letter (e.g. Japanese)."""
    result: Final[list[str]] = []
    for character in unicodedata.normalize("NFD", text):
        if unicodedata.combining(character) and result and ord(result[-1]) < 0x250:
            continue
        result.append(character)
    return unicodedata.normalize("NFC", "".join(result))


def normalize_characters(text: str) -> str:
    """The text with every character normalized as described in the module, but its spaces and symbols kept."""
    result = unicodedata.normalize("NFKC", text).casefold()
    result = result.translate(_LOOKALIKES).translate(_UMLAUTS)
    result = _remove_latin_accents(result)
    for pattern, replacement in _LEET_SYMBOLS:
        result = pattern.sub(lambda match, replacement=replacement: _replace_run(match, replacement), result)
    result = result.translate(_LEET_DIGITS)
    return apply_sound_alikes(result)


def apply_sound_alikes(text: str) -> str:
    """Unifies spellings that sound the same. Also for words joined from several (e.g. "fu ck" → "fuk")."""
    for spelling, replacement in _SOUND_ALIKES:
        text = text.replace(spelling, replacement)
    return text


def normalize_words(text: str) -> list[str]:
    """
    The normalized words of the text. Spaces, punctuation and underscores separate words; apostrophes inside a word are
    dropped ("it's" → "its"). Mask characters inside a word are kept (see `MASK_CHARACTERS`), at its ends dropped.
    """
    words: Final[list[str]] = []
    for match in _TOKEN.finditer(normalize_characters(text)):
        word = match.group().replace("'", "").replace("’", "").strip(MASK_CHARACTERS)
        if word:
            words.append(word)
    return words


def normalize_symbols(text: str) -> str:
    """For terms without any letters (e.g. an emoji): the text as it is compared with them."""
    return unicodedata.normalize("NFKC", text).casefold()


def is_masked(word: str) -> bool:
    return any(character in MASK_CHARACTERS for character in word)


def squeeze(word: str) -> str:
    """The word with repeated letters collapsed ("fuuuck" → "fuck")."""
    return re.sub(r"(.)\1+", r"\1", word)
