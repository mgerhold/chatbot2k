"""The term lists that the admin area can import (see `README.md` in this directory for their source and license).

The lists are made for filtering adult content and contain many words in several languages. Some of their terms are
everyday words in English or German, the languages the bot reads out, and would refund harmless texts. Those are left
out (`_EXCLUDED`), as are short terms of other languages (`_MIN_FOREIGN_TERM_LENGTH`). Common words that are similar
to listed terms are added as "allow" terms, so they never need a moderator (`ALLOWED_WORDS`).

The exclusions were found by checking the 20,000 most frequent English and German words against each list.
"""

import re
from importlib.resources import files
from typing import Final

from chatbot2k.moderation.checks import Term
from chatbot2k.moderation.checks import TermAction
from chatbot2k.moderation.checks import TermMatch

# The languages of the bundled lists, in the order the admin area shows them.
LANGUAGES: Final = {
    "en": "English",
    "de": "German",
    "es": "Spanish",
    "pt": "Portuguese",
    "fr": "French",
    "ru": "Russian",
    "it": "Italian",
    "pl": "Polish",
    "tr": "Turkish",
    "nl": "Dutch",
    "sv": "Swedish",
    "ja": "Japanese",
    "ko": "Korean",
    "zh": "Chinese",
}
# The languages the bot reads out. Lists of other languages leave out short terms, which are often English or German
# words or Twitch emotes (e.g. Dutch "lul" is the emote LUL).
_READ_OUT_LANGUAGES: Final = frozenset({"en", "de"})
_MIN_FOREIGN_TERM_LENGTH: Final = 4

# Terms that aren't imported, because they are (or match) everyday words.
_EXCLUDED: Final[dict[str, frozenset[str]]] = {
    "en": frozenset(
        {
            # Phrases of everyday words ("a big black dog", "the girl on stage", "taste my cake").
            "big black",
            "girl on",
            "hot chick",
            "tied up",
            "taste my",
            "tongue in a",
            "tight white",
            "huge fat",
            "sultry women",
            "wrapping men",
            "dirty pillows",
            "pleasure chest",
            "jelly donut",
            "blonde action",
            "brunette action",
            "how to kill",
            "how to murder",
            "tainted love",
            # Everyday words, also in games ("escort mission", "world domination", "this level sucks").
            "escort",
            "domination",
            "suck",
            "sucks",
            "snatch",
            "twinkie",
            "santorum",
            "xx",
        }
    ),
    "es": frozenset({"Trio"}),
    "fr": frozenset({"bite", "bitte", "péter"}),
    "it": frozenset({"mona", "regina", "zinne"}),
    "ja": frozenset({"3p", "s ＆ m", "sm"}),
    "nl": frozenset({"anita", "hoer", "kont", "nicht"}),
    "pt": frozenset({"cona", "mama", "inferno", "heterosexual", "homosexual"}),
    "sv": frozenset({"hård", "pitt", "satan", "stake"}),
    "tr": frozenset({"sike"}),
    "zh": frozenset({"13."}),
}

# Common English and German words that are similar to listed terms (one vowel more or less, or the term with a common
# ending), but harmless.
ALLOWED_WORDS: Final = (
    "abort",
    "abortion",
    "ashley",
    "banner",
    "banners",
    "baton",
    "batter",
    "battered",
    "batteries",
    "battery",
    "batterie",
    "batterien",
    "becken",
    "bekennen",
    "bisexual",
    "blocks",
    "brats",
    "bänder",
    "cadaver",
    "chase",
    "chases",
    "coke",
    "console",
    "dicke",
    "flames",
    "flicken",
    "geriet",
    "gerieten",
    "getue",
    "goats",
    "gotten",
    "heroin",
    "heroine",
    "hocker",
    "inferno",
    "johnny",
    "klarkommen",
    "knacken",
    "monat",
    "monate",
    "monaten",
    "monats",
    "monde",
    "mondes",
    "mountain",
    "octopus",
    "pedal",
    "pennies",
    "pinch",
    "pinched",
    "putin",
    "puttin",
    "racist",
    "rapping",
    "rücken",
    "salad",
    "salads",
    "seeker",
    "sickening",
    "slope",
    "slopes",
    "spice",
    "spices",
    "spicy",
    "suffered",
    "toter",
    "butter",
    "butters",
    "tyranny",
)

# Scripts that are written without spaces between words: their terms are matched anywhere.
_WITHOUT_SPACES: Final = re.compile(r"[\u0e00-\u0e7f\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\uf900-\ufaff]")


def bundled_terms(language: str) -> list[Term]:
    """The terms of the bundled list of the language (a key of `LANGUAGES`), as the import adds them."""
    if language not in LANGUAGES:
        raise KeyError(language)
    text: Final = files(__package__).joinpath(f"{language}.txt").read_text(encoding="utf-8")
    excluded: Final = _EXCLUDED.get(language, frozenset())
    terms: Final[list[Term]] = []
    for line in text.splitlines():
        term = line.strip()
        if not term or term in excluded:
            continue
        if language not in _READ_OUT_LANGUAGES and len(term) < _MIN_FOREIGN_TERM_LENGTH:
            continue
        match = TermMatch.ANYWHERE if _WITHOUT_SPACES.search(term) else TermMatch.WORD
        terms.append(Term(text=term, match=match, action=TermAction.BLOCK))
    return terms


def allowed_word_terms() -> list[Term]:
    return [Term(text=word, match=TermMatch.WORD, action=TermAction.ALLOW) for word in ALLOWED_WORDS]
