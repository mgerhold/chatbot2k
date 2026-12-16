"""The implementations of `Effects`: for real, or recorded for a preview."""

from collections.abc import Awaitable
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final
from typing import Optional
from typing import final
from typing import override

from chatbot2k.scripting_engine.environment import Effects
from chatbot2k.scripting_engine.environment import TtsSayOutcome
from chatbot2k.scripting_engine.environment import check_chat_message_limit
from chatbot2k.scripting_engine.stores import BasicPersistentStore
from chatbot2k.scripting_engine.stores import StoreKey
from chatbot2k.scripting_engine.types.value import Value
from chatbot2k.tts.player import TtsError
from chatbot2k.tts.player import TtsPlayer
from chatbot2k.tts.types import TtsLanguage
from chatbot2k.tts.types import TtsOutcome


@final
class LiveEffects(Effects):
    """Executes the effects: sends chat messages and reads texts out on the overlay."""

    def __init__(
        self,
        *,
        send_chat_message: Callable[[str], Awaitable[None]],
        tts_player: TtsPlayer,
    ) -> None:
        self._send_chat_message: Final = send_chat_message
        self._tts_player: Final = tts_player
        self._messages_sent = 0

    @override
    async def send_chat_message(self, text: str) -> None:
        check_chat_message_limit(self._messages_sent)
        self._messages_sent += 1
        await self._send_chat_message(text)

    @override
    async def say(self, text: str, language: Optional[TtsLanguage]) -> TtsSayOutcome:
        try:
            request: Final = self._tts_player.enqueue(text, language=language)
        except TtsError:
            return TtsSayOutcome.REJECTED
        match await request.wait():
            case TtsOutcome.PLAYED:
                return TtsSayOutcome.PLAYED
            case TtsOutcome.FAILED:
                return TtsSayOutcome.FAILED


@final
@dataclass(frozen=True)
class ChatMessageEffect:
    text: str


@final
@dataclass(frozen=True)
class TtsEffect:
    text: str
    language: Optional[TtsLanguage]
    # What `tts_say()` returned to the script.
    outcome: TtsSayOutcome


type RecordedEffect = ChatMessageEffect | TtsEffect


@final
class PreviewEffects(Effects):
    """
    Records the effects instead of executing them, e.g. for testing a reward script in the admin
    interface. `tts_say()` returns `tts_outcome` immediately, so both branches of a script can be tried.
    """

    def __init__(self, *, tts_outcome: TtsSayOutcome = TtsSayOutcome.PLAYED) -> None:
        self._tts_outcome: Final = tts_outcome
        self.recorded: Final[list[RecordedEffect]] = []

    @override
    async def send_chat_message(self, text: str) -> None:
        check_chat_message_limit(sum(isinstance(effect, ChatMessageEffect) for effect in self.recorded))
        self.recorded.append(ChatMessageEffect(text=text))

    @override
    async def say(self, text: str, language: Optional[TtsLanguage]) -> TtsSayOutcome:
        self.recorded.append(TtsEffect(text=text, language=language, outcome=self._tts_outcome))
        return self._tts_outcome


@final
class PreviewPersistentStore(BasicPersistentStore):
    """Reads from another store, but keeps all writes in memory, so a preview doesn't change anything."""

    def __init__(self, base: BasicPersistentStore) -> None:
        self._base: Final = base
        self._original: Final[dict[StoreKey, Value]] = {}
        self._written: Final[dict[StoreKey, Value]] = {}

    @override
    def read_values(self, keys: set[StoreKey]) -> dict[StoreKey, Value]:
        from_base: Final = self._base.read_values(keys - self._written.keys())
        for key, value in from_base.items():
            self._original.setdefault(key, value)
        return from_base | {key: value for key, value in self._written.items() if key in keys}

    @override
    def store_values(self, values: dict[StoreKey, Value]) -> None:
        self._written.update(values)

    def changes(self) -> dict[StoreKey, tuple[Optional[Value], Value]]:
        """The stores whose values the script changed: (value before, value after)."""
        return {
            key: (self._original.get(key), value)
            for key, value in self._written.items()
            if self._original.get(key) != value
        }
