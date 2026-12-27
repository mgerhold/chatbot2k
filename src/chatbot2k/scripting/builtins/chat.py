"""`chat.*` (spec §6.3.1): sending, replying and waiting for chat messages with the #335 rules (see
`chatbot2k.scripting.runtime.chat_waits`)."""

from collections.abc import Awaitable
from collections.abc import Callable
from typing import Final
from typing import Optional

from chatbot2k.script_runs.effects import MAX_CHAT_MESSAGES_PER_RUN
from chatbot2k.script_runs.effects import ChatMessageLimitError
from chatbot2k.scripting.builtins.host import host_of
from chatbot2k.scripting.builtins.host import waiting
from chatbot2k.scripting.builtins.users import chat_user_value
from chatbot2k.scripting.catalogue.records import BUILTIN_RECORDS
from chatbot2k.scripting.runtime import regexes
from chatbot2k.scripting.runtime.chat_waits import MAX_CHAT_PATTERN_LENGTH
from chatbot2k.scripting.runtime.chat_waits import MAX_CHAT_WAIT_MS
from chatbot2k.scripting.runtime.chat_waits import pattern_too_long_message
from chatbot2k.scripting.runtime.chat_waits import plain_matcher
from chatbot2k.scripting.runtime.errors import ScriptFailure
from chatbot2k.scripting.runtime.run import Native
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.values import NONE
from chatbot2k.scripting.runtime.values import Duration
from chatbot2k.scripting.runtime.values import RecordValue
from chatbot2k.scripting.runtime.values import Timestamp
from chatbot2k.scripting.runtime.values import duration_text
from chatbot2k.scripting.runtime.values import record_class
from chatbot2k.types.chat_message import ChatMessage

CHAT_LIMIT_MESSAGE: Final = (
    f"A run may send at most {MAX_CHAT_MESSAGES_PER_RUN} messages "
    + "(`chat.send`, `chat.reply` and `discord.send` together)."
)


def chat_message_value(message: ChatMessage, time_ms: int) -> Optional[RecordValue]:
    """The `ChatMessage` record of a message in a chat (`None` if the chat doesn't say who sent it)."""
    user: Final = None if message.sender is None else chat_user_value(message.sender, message.sender_permission_level)
    if user is None:
        return None
    return record_class(BUILTIN_RECORDS["ChatMessage"])((user, message.text, Timestamp(time_ms)))


async def within_limit[T](send: Callable[[], Awaitable[T]]) -> T:
    """Sends a chat or Discord message; beyond the limit of the run tree, the run fails."""
    try:
        return await send()
    except ChatMessageLimitError:
        raise ScriptFailure(CHAT_LIMIT_MESSAGE) from None


async def _send(run: Run, text: str) -> None:
    effects: Final = host_of(run).effects
    await within_limit(lambda: effects.send_chat_message(text))


async def _reply(run: Run, text: str) -> None:
    effects: Final = host_of(run).effects
    await within_limit(lambda: effects.send_chat_reply(text))


async def _wait_for(  # noqa: PLR0913
    run: Run, name: str, pattern: str, timeout: Duration, sender: object, *, regex: bool, collect: bool
) -> list[RecordValue]:
    if len(pattern) > MAX_CHAT_PATTERN_LENGTH:
        raise ScriptFailure(pattern_too_long_message(len(pattern)))
    if timeout.ms > MAX_CHAT_WAIT_MS:
        raise ScriptFailure(
            f"`{name}` can wait at most {duration_text(MAX_CHAT_WAIT_MS)}, not {duration_text(timeout.ms)}."
        )
    error: Final = regexes.compile_error(pattern) if regex else None
    if error is not None:
        raise ScriptFailure(regexes.invalid_message(pattern, error))
    text_matches: Final[Callable[[str], bool]] = (
        (lambda text: regexes.search(pattern, text, ignore_case=True)) if regex else plain_matcher(pattern)
    )

    def matches(message: RecordValue) -> bool:
        return (sender is NONE or message[0] == sender) and text_matches(str(message[1]))

    description: Final = f"`{name}` for “{pattern}” ({duration_text(max(timeout.ms, 0))})"
    async with waiting(run):
        return await host_of(run).wait_for_chat(matches, timeout.ms, collect=collect, description=description)


def _waiting(name: str, *, regex: bool) -> Native:
    async def wait(run: Run, pattern: str, timeout: Duration, sender: object) -> object:
        found: Final = await _wait_for(run, name, pattern, timeout, sender, regex=regex, collect=False)
        return found[0] if found else NONE

    return wait


def _collecting(name: str, *, regex: bool) -> Native:
    async def collect(run: Run, pattern: str, timeout: Duration, sender: object) -> tuple[RecordValue, ...]:
        found: Final = await _wait_for(run, name, pattern, timeout, sender, regex=regex, collect=True)
        run.count(len(found))
        return tuple(found)

    return collect


FUNCTIONS: Final[dict[str, Native]] = {
    "chat.send": _send,
    "chat.reply": _reply,
    "chat.wait": _waiting("chat.wait", regex=False),
    "chat.collect": _collecting("chat.collect", regex=False),
    "chat.wait_regex": _waiting("chat.wait_regex", regex=True),
    "chat.collect_regex": _collecting("chat.collect_regex", regex=True),
}
