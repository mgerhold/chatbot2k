"""Removes the parts of a Discord message that readers don't see as plain prose (#503)."""

import re
from typing import Final
from typing import Optional

# These follow the rules of Discord's Markdown parser (based on simple-markdown), so that an unclosed or unbalanced
# marker stays literal text, like Discord renders it.

# A fenced code block, with an optional language tag. Its content needs at least one character that isn't a newline.
_CODE_BLOCK: Final = re.compile(r"```(?:[a-z0-9_+\-.#]+?\n)?\n*[^\n][\s\S]*?\n*```", re.IGNORECASE)
# Inline code: a run of backticks, closed by a run of the same length. The content doesn't end with a backtick.
_INLINE_CODE: Final = re.compile(r"(`+)[\s\S]*?[^`]\1(?!`)")
# A backslash escapes any character that is neither a letter, a digit nor whitespace.
_ESCAPE: Final = re.compile(r"\\([^0-9A-Za-z\s])")

_SPOILER_MARKER: Final = "||"
# What a hidden part is replaced with, so that the text around it doesn't run together into one word.
_REPLACEMENT: Final = " "


def _match_code(text: str, position: int) -> Optional[re.Match[str]]:
    return _CODE_BLOCK.match(text, position) or _INLINE_CODE.match(text, position)


def _find_spoiler_end(text: str, content_start: int) -> Optional[int]:
    """
    Returns where the closing `||` of a spoiler whose content starts at `content_start` begins, or `None` if the
    spoiler isn't closed. The content isn't empty; code inside it and escaped characters don't close it.
    """
    position = content_start
    while position < len(text):
        if _ESCAPE.match(text, position) is not None:
            position += 2
            continue
        if position > content_start and text.startswith(_SPOILER_MARKER, position):
            return position
        code = _match_code(text, position) if text[position] == "`" else None
        position = code.end() if code is not None else position + 1
    return None


def strip_discord_hidden_text(text: str) -> str:
    """
    Replaces spoilers (`||…||`), inline code (`` `…` ``, ``` ``…`` ```) and code blocks (```` ```…``` ````) with a
    space, and unescapes escaped characters (`\\|` becomes `|`). Unclosed markers stay as they are.
    """
    result: Final[list[str]] = []
    position = 0
    while position < len(text):
        escape = _ESCAPE.match(text, position)
        if escape is not None:
            result.append(escape.group(1))
            position = escape.end()
            continue
        if text[position] == "`":
            code = _match_code(text, position)
            if code is not None:
                result.append(_REPLACEMENT)
                position = code.end()
                continue
        if text.startswith(_SPOILER_MARKER, position):
            spoiler_end = _find_spoiler_end(text, position + len(_SPOILER_MARKER))
            if spoiler_end is not None:
                result.append(_REPLACEMENT)
                position = spoiler_end + len(_SPOILER_MARKER)
                continue
        result.append(text[position])
        position += 1
    return "".join(result)
