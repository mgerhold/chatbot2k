"""Cleaning up texts from viewers before they are read out.

Emotes stay in the text: viewers may want them read out. What is removed is what sounds bad read out by a computer
voice: links (which could also carry offensive names) and noise like long runs of digits or symbols. The overlay can
show a version that is closer to what the viewer typed (#315): only links removed.
"""

import re
from typing import Final

from chatbot2k.utils.urls import remove_urls

# Longer runs of digits are noise (e.g. "1111111111"); years and amounts stay.
_LONG_NUMBER: Final = re.compile(r"\d[\d ,.]{6,}\d")
# Runs of 4 or more of the same punctuation mark ("!!!!!") become one.
_REPEATED_PUNCTUATION: Final = re.compile(r"([!?.,;:])\1{3,}")
# Runs of 4 or more symbols that aren't letters, digits, spaces or punctuation (e.g. "#*~#*~"). Emoji are kept.
_SYMBOL_RUN: Final = re.compile(r"[^\w\s!?.,;:'\"()\-\u2600-\u27bf\U0001f000-\U0001faff\ufe0f\u200d]{4,}")
_WHITESPACE: Final = re.compile(r"\s+")


def remove_links(text: str) -> str:
    return remove_urls(text)


def remove_noise(text: str) -> str:
    text = _LONG_NUMBER.sub(" ", text)
    text = _REPEATED_PUNCTUATION.sub(r"\1", text)
    text = _SYMBOL_RUN.sub(" ", text)
    return text


def clean_text(text: str, *, links: bool = True, noise: bool = True) -> str:
    """The text with links and/or noise removed, and its whitespace normalized."""
    if links:
        text = remove_links(text)
    if noise:
        text = remove_noise(text)
    return _WHITESPACE.sub(" ", text).strip()
