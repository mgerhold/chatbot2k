"""Runs waiting for chat messages (`chat.wait`, `chat.collect` and their regex forms, spec §6.3.1, #335).

The bot hands every chat message from a viewer to `ChatWaits.deliver` (the bot's own messages never), besides its
normal handling, so a matching message still runs commands. Every waiting run sees every message that
arrives after its call. A match runs in `deliver`; a match that fails (a regex that takes too long) fails the waiting
run, never the bot. A waiting run that is cancelled (its lane cleared, shutdown) stops waiting and is forgotten.
"""

import asyncio
import re
from collections.abc import Callable
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting.runtime.errors import ScriptFailure
from chatbot2k.scripting.runtime.values import RecordValue

# #335: patterns are at most this long (literal ones are checked when saving).
MAX_CHAT_PATTERN_LENGTH: Final = 200
# #335: how long one call may wait.
MAX_CHAT_WAIT_MS: Final = 10 * 60 * 1000
# #335: how many runs may wait for chat at the same time.
MAX_CHAT_WAITERS: Final = 50

type Matcher = Callable[[RecordValue], bool]


def pattern_too_long_message(length: int) -> str:
    return f"A chat pattern may be at most {MAX_CHAT_PATTERN_LENGTH} characters long, not {length}."


def plain_matcher(pattern: str) -> Callable[[str], bool]:
    """Whether a message's text matches a plain pattern (#335): case-insensitively, as a whole word or word sequence
    anywhere in the message; a pattern starting with `!` is the first whitespace-separated word (the command name);
    an empty pattern matches every message."""
    words: Final = pattern.split()
    if not words:
        return lambda _text: True
    if pattern.strip().startswith("!"):
        wanted: Final = pattern.strip().casefold()
        return lambda text: bool(text.split()) and text.split()[0].casefold() == wanted
    # Escaped words, so matching takes linear time; whitespace between them may be any whitespace.
    body: Final = r"\s+".join(re.escape(word) for word in words)
    compiled: Final = re.compile(rf"(?<!\w){body}(?!\w)", re.IGNORECASE)
    return lambda text: compiled.search(text) is not None


@final
class _Waiter:
    __slots__ = ("collect", "failure", "found", "matches", "seen_users", "woken")

    def __init__(self, matches: Matcher, *, collect: bool) -> None:
        self.matches: Final = matches
        self.collect: Final = collect
        self.found: Final[list[RecordValue]] = []
        self.seen_users: Final[set[object]] = set()
        self.failure: Optional[ScriptFailure] = None
        self.woken: Final = asyncio.Event()


@final
class ChatWaits:
    """The runs waiting for chat messages, for the whole bot."""

    def __init__(self, *, max_waiters: int = MAX_CHAT_WAITERS) -> None:
        self._max_waiters: Final = max_waiters
        self._waiters: Final[list[_Waiter]] = []

    @property
    def waiting_count(self) -> int:
        return len(self._waiters)

    def deliver(self, message: RecordValue) -> None:
        """A chat message from a viewer arrived (a `ChatMessage` record: user, text, time)."""
        user: Final = message[0]
        for waiter in list(self._waiters):
            if waiter.woken.is_set() or (waiter.collect and user in waiter.seen_users):
                continue
            try:
                matched = waiter.matches(message)
            except ScriptFailure as failure:
                waiter.failure = failure
                waiter.woken.set()
                continue
            if not matched:
                continue
            waiter.found.append(message)
            waiter.seen_users.add(user)
            if not waiter.collect:
                waiter.woken.set()

    async def wait(self, matches: Matcher, timeout_ms: int, *, collect: bool) -> list[RecordValue]:
        """The matching messages from now until the timeout: the first one, or with `collect` the first of each user,
        in arrival order. Fails the run if too many runs wait already or a match failed."""
        if len(self._waiters) >= self._max_waiters:
            raise ScriptFailure(
                f"At most {self._max_waiters} runs can wait for chat messages at the same time; try again later."
            )
        waiter: Final = _Waiter(matches, collect=collect)
        self._waiters.append(waiter)
        try:
            async with asyncio.timeout(max(timeout_ms, 0) / 1000):
                await waiter.woken.wait()
        except TimeoutError:
            pass
        finally:
            self._waiters.remove(waiter)
        if waiter.failure is not None:
            raise waiter.failure
        return list(waiter.found)
