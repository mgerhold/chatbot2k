"""Regular expressions of scripts (decided 2026-12-27, #491): matched with the third-party `regex` package and a
per-match timeout, so a pattern with catastrophic backtracking (e.g. `(a|aa)+$` against viewer text) can't freeze the
bot. Python's `re` can't be interrupted, and the step budget doesn't cover a single match.

Used by `s.matches(…)` and the save-time check of regex literals; `chat.wait_regex`/`chat.collect_regex` (PR 13)
match with `search()` too, so the check and every match accept the same syntax.
"""

from typing import Final
from typing import Optional

import regex

from chatbot2k.scripting.runtime.errors import ScriptFailure

# How long one match may take, in seconds.
MATCH_TIMEOUT_SECONDS: Final = 0.05


def compile_error(pattern: str) -> Optional[str]:
    """Why `pattern` isn't a valid regular expression, or `None` if it is."""
    try:
        regex.compile(pattern)
    except regex.error as error:
        return str(error)
    return None


def invalid_message(pattern: str, error: str) -> str:
    return f"`{pattern}` isn't a valid regular expression: {error}"


def timeout_message(timeout_seconds: float) -> str:
    return f"The pattern took too long to match (over {round(timeout_seconds * 1000)} ms) and was stopped."


def search(pattern: str, text: str, *, ignore_case: bool = False, timeout_seconds: Optional[float] = None) -> bool:
    """Whether `pattern` matches somewhere in `text` (like `re.search`). An invalid pattern or a match that takes longer
    than the timeout (default: `MATCH_TIMEOUT_SECONDS`) fails the run."""
    timeout: Final = MATCH_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
    try:
        return regex.search(pattern, text, regex.IGNORECASE if ignore_case else 0, timeout=timeout) is not None
    except regex.error as error:
        raise ScriptFailure(invalid_message(pattern, str(error))) from None
    except TimeoutError:
        raise ScriptFailure(timeout_message(timeout)) from None
