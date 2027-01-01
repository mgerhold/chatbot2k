"""The app uses American English (#682): no British spellings of a few common words in the templates, the frontend, the
Python code (its texts, comments and docstrings) and the README."""

import re
from pathlib import Path
from typing import Final

_ROOT: Final = Path(__file__).resolve().parents[2]
_SOURCES: Final = (
    ("templates", "**/*.html"),
    ("frontend", "**/*.js"),
    ("frontend", "**/*.css"),
    ("src/chatbot2k", "**/*.py"),
    (".", "README.md"),
)
_WORDS: Final = (
    "centre[sd]?",
    "colour(s|ed)?",
    "behaviours?",
    "licence[sd]?",
    "organis(e|ed|es|ing|ation)",
    "favourites?",
    "analys(e|ed|es|ing)",
    "initialis(e|ed|es|ing|ation)",
    "recognis(e|ed|es|ing)",
    "customis(e|ed|es|ing)",
    "honour(s|ed)?",
    "grey",
    "fulfil",
)
_BRITISH: Final = re.compile(rf"\b({'|'.join(_WORDS)})\b", re.IGNORECASE)
# Names that other code gives: Blockly's theme option for a color is `colour`.
_ALLOWED: Final = re.compile(r"\bcolour: |`colour`")


def test_there_are_no_british_spellings() -> None:
    found: Final[list[str]] = []
    for directory, pattern in _SOURCES:
        for path in sorted((_ROOT / directory).glob(pattern)):
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                match = _BRITISH.search(_ALLOWED.sub("", line))
                if match is not None:
                    found.append(f"{path.relative_to(_ROOT)}:{number}: {match.group(0)}")
    assert found == [], "British spellings (use American English):\n" + "\n".join(found)
