from collections.abc import Collection
from typing import Final
from typing import Optional

from chatbot2k.utils.regular_expressions import parse_regular_expression


def normalize_command_name(name: str) -> str:
    """The name as it's stored and compared: without surrounding whitespace and the leading "!" (so "!Bonk " and
    "Bonk" are the same command), but with its case kept."""
    return name.strip().removeprefix("!").strip()


def next_free_command_name(name: str, taken_names: Collection[str]) -> str:
    """The first of "name2", "name3", … that isn't taken (case-insensitive). A trailing number is counted up
    instead of appended to, so "bonk2" becomes "bonk3"."""
    taken: Final = {taken_name.lower() for taken_name in taken_names}
    stem: Final = name.rstrip("0123456789") or name
    trailing_digits: Final = name[len(stem) :]
    number = int(trailing_digits) + 1 if trailing_digits and stem != name else 2
    while f"{stem}{number}".lower() in taken:
        number += 1
    return f"{stem}{number}"


def command_name_pattern_error(name: str) -> Optional[str]:
    """Why `name` can't be used as a command trigger, or `None` if it can. Triggers are regular expressions, and one
    that can't be parsed would break loading the command handlers (the bot would stop answering commands)."""
    try:
        parse_regular_expression(name)
    except Exception:  # greenery raises different exceptions for different syntax errors.
        return " ".join(
            (
                f"!{name} isn't a valid regular expression.",
                "Check the brackets, or put a \\ before special characters like ( [ * + ? to use them literally.",
            )
        )
    return None
