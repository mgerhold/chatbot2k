"""The implementations of `Effects`: for real, or recorded for a preview."""

from collections.abc import Awaitable
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final
from typing import Optional
from typing import final
from typing import override

from chatbot2k.moderation.reviews import ReviewDecision
from chatbot2k.scripting_engine.environment import DiscordMessage
from chatbot2k.scripting_engine.environment import DiscordSendOutcome
from chatbot2k.scripting_engine.environment import Effects
from chatbot2k.scripting_engine.environment import TtsSayOutcome
from chatbot2k.scripting_engine.environment import check_chat_message_limit
from chatbot2k.scripting_engine.stores import BasicPersistentStore
from chatbot2k.scripting_engine.stores import StoreKey
from chatbot2k.scripting_engine.types.execution_error import ExecutionError
from chatbot2k.scripting_engine.types.value import Value
from chatbot2k.stage.script_effects import PreviewStageEffects
from chatbot2k.stage.script_effects import StageEffect
from chatbot2k.stage.script_effects import StageEffects
from chatbot2k.tts.player import TtsError
from chatbot2k.tts.player import TtsPlayer
from chatbot2k.tts.player import TtsPreview
from chatbot2k.tts.player import TtsRequestInfo
from chatbot2k.tts.types import TtsLanguage
from chatbot2k.tts.types import TtsOutcome


@final
class LiveEffects(Effects):
    """Executes the effects: sends chat messages, posts to Discord and reads texts out on the overlay."""

    def __init__(
        self,
        *,
        send_chat_message: Callable[[str], Awaitable[None]],
        tts_player: TtsPlayer,
        # Only for reward scripts, which can ask moderators about a redemption.
        request_review: Optional[Callable[[str], Awaitable[ReviewDecision]]] = None,
        # Where the texts read out come from (the redemption), for the moderators' view of the queue.
        tts_info: Optional[TtsRequestInfo] = None,
        # The overlay (`chatbot2k.stage.script_effects.LiveStageEffects`, one per run). Without it, the overlay
        # functions aren't available.
        stage: Optional[StageEffects] = None,
        # Posts a text to a Discord channel (by ID; whether mentions may ping) and returns whether it worked (see
        # `chatbot2k.discord_messages.discord_sender`). `None`: posting to Discord always fails.
        send_discord_message: Optional[Callable[[int, str, bool], Awaitable[bool]]] = None,
    ) -> None:
        self._send_chat_message: Final = send_chat_message
        self._tts_player: Final = tts_player
        self._request_review: Final = request_review
        self._tts_info: Final = tts_info
        self._stage: Final = stage
        self._send_discord_message: Final = send_discord_message
        # Chat and Discord messages share the limit.
        self._messages_sent = 0

    @property
    @override
    def stage(self) -> StageEffects:
        return super().stage if self._stage is None else self._stage

    @override
    async def send_chat_message(self, text: str) -> None:
        check_chat_message_limit(self._messages_sent)
        self._messages_sent += 1
        await self._send_chat_message(text)

    @override
    async def send_discord_message(self, message: DiscordMessage) -> DiscordSendOutcome:
        check_chat_message_limit(self._messages_sent)
        self._messages_sent += 1
        problem: Final = message.problem()
        if problem is not None:
            return problem
        if self._send_discord_message is None or message.channel_id is None:
            return DiscordSendOutcome.FAILED
        sent: Final = await self._send_discord_message(message.channel_id, message.text, message.allow_pings)
        return DiscordSendOutcome.SENT if sent else DiscordSendOutcome.FAILED

    @override
    async def say(self, text: str, language: Optional[TtsLanguage]) -> TtsSayOutcome:
        try:
            request: Final = self._tts_player.enqueue(text, language=language, info=self._tts_info)
        except TtsError:
            return TtsSayOutcome.REJECTED
        match await request.wait():
            case TtsOutcome.PLAYED:
                return TtsSayOutcome.PLAYED
            case TtsOutcome.FAILED:
                return TtsSayOutcome.FAILED
            case TtsOutcome.SKIPPED:
                return TtsSayOutcome.SKIPPED

    @override
    async def skip_say(self, text: str, language: Optional[TtsLanguage], outcome: TtsSayOutcome, reason: str) -> None:
        # Nothing happens on stream; the script gets the outcome.
        pass

    @override
    async def request_review(self, text: str) -> ReviewDecision:
        if self._request_review is None:
            raise ExecutionError("Asking a moderator is only available in reward scripts.")
        return await self._request_review(text)


@final
@dataclass(frozen=True)
class ChatMessageEffect:
    text: str


@final
@dataclass(frozen=True)
class DiscordMessageEffect:
    message: DiscordMessage
    # What `discord_send()` returned to the script.
    outcome: DiscordSendOutcome


@final
@dataclass(frozen=True)
class TtsEffect:
    text: str
    # The language the script asked for (`None`: detected).
    language: Optional[TtsLanguage]
    # What `tts_say()` returned to the script.
    outcome: TtsSayOutcome
    # How the text was synthesized, if it was (see `PreviewEffects`).
    preview: Optional[TtsPreview] = None
    # Why it wasn't read out, e.g. the blocked terms found.
    reason: Optional[str] = None


@final
@dataclass(frozen=True)
class ReviewEffect:
    text: str
    # What `moderator_review()` returned to the script.
    decision: ReviewDecision


type RecordedEffect = ChatMessageEffect | DiscordMessageEffect | TtsEffect | ReviewEffect | StageEffect


@final
class PreviewEffects(Effects):
    """
    Records the effects instead of executing them, e.g. for testing a reward script in the admin interface.
    `moderator_review()` returns `review_decision` immediately, so all branches of a script can be tried.

    With a `tts_player`, `tts_say()` really synthesizes the text (see `TtsPlayer.preview`), but doesn't read it out on
    stream; without one, it returns `tts_outcome` immediately.

    The overlay functions record what would show and play (`chatbot2k.stage.script_effects.PreviewStageEffects`), and
    `'overlay_connected'()` returns `is_overlay_connected`.

    `discord_send()` returns 'sent' for a configured channel without posting anything (or 'unknown_channel', or
    'failed' for an empty text).
    """

    def __init__(
        self,
        *,
        tts_outcome: TtsSayOutcome = TtsSayOutcome.PLAYED,
        review_decision: ReviewDecision = ReviewDecision.ALLOWED,
        tts_player: Optional[TtsPlayer] = None,
        is_overlay_connected: bool = True,
    ) -> None:
        self._tts_outcome: Final = tts_outcome
        self._review_decision: Final = review_decision
        self._tts_player: Final = tts_player
        self.recorded: Final[list[RecordedEffect]] = []
        self._stage: Final = PreviewStageEffects(self._record_stage_effect, is_overlay_connected=is_overlay_connected)

    def _record_stage_effect(self, effect: StageEffect) -> None:
        self.recorded.append(effect)

    @property
    @override
    def stage(self) -> StageEffects:
        return self._stage

    def _messages_sent(self) -> int:
        return sum(isinstance(effect, ChatMessageEffect | DiscordMessageEffect) for effect in self.recorded)

    @override
    async def send_chat_message(self, text: str) -> None:
        check_chat_message_limit(self._messages_sent())
        self.recorded.append(ChatMessageEffect(text=text))

    @override
    async def send_discord_message(self, message: DiscordMessage) -> DiscordSendOutcome:
        check_chat_message_limit(self._messages_sent())
        outcome: Final = message.problem() or DiscordSendOutcome.SENT
        self.recorded.append(DiscordMessageEffect(message=message, outcome=outcome))
        return outcome

    @override
    async def say(self, text: str, language: Optional[TtsLanguage]) -> TtsSayOutcome:
        if self._tts_player is None:
            self.recorded.append(TtsEffect(text=text, language=language, outcome=self._tts_outcome))
            return self._tts_outcome
        try:
            preview: Final = await self._tts_player.preview(text, language=language)
        except TtsError as e:
            self.recorded.append(TtsEffect(text=text, language=language, outcome=TtsSayOutcome.REJECTED, reason=str(e)))
            return TtsSayOutcome.REJECTED
        outcome: Final = TtsSayOutcome.FAILED if preview.failed else TtsSayOutcome.PLAYED
        self.recorded.append(TtsEffect(text=text, language=language, outcome=outcome, preview=preview))
        return outcome

    @override
    async def skip_say(self, text: str, language: Optional[TtsLanguage], outcome: TtsSayOutcome, reason: str) -> None:
        self.recorded.append(TtsEffect(text=text, language=language, outcome=outcome, reason=reason))

    @override
    async def request_review(self, text: str) -> ReviewDecision:
        self.recorded.append(ReviewEffect(text=text, decision=self._review_decision))
        return self._review_decision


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
