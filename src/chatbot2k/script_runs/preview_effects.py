"""`PreviewEffects`: the effects of a script run, recorded instead of executed (e.g. for a test run in the admin
interface)."""

from dataclasses import dataclass
from typing import Final
from typing import Optional
from typing import final
from typing import override

from chatbot2k.moderation.reviews import ReviewDecision
from chatbot2k.script_runs.effects import DiscordMessage
from chatbot2k.script_runs.effects import DiscordSendOutcome
from chatbot2k.script_runs.effects import Effects
from chatbot2k.script_runs.effects import TtsSayOutcome
from chatbot2k.script_runs.effects import check_chat_message_limit
from chatbot2k.stage.script_effects import PreviewStageEffects
from chatbot2k.stage.script_effects import StageEffect
from chatbot2k.stage.script_effects import StageEffects
from chatbot2k.tts.player import TtsError
from chatbot2k.tts.player import TtsPlayer
from chatbot2k.tts.player import TtsPreview
from chatbot2k.tts.types import TtsLanguage


@final
@dataclass(frozen=True)
class ChatMessageEffect:
    text: str
    # Whether it answers the message that started the run (`chat.reply` of the new language).
    is_reply: bool = False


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
    async def send_chat_reply(self, text: str) -> None:
        check_chat_message_limit(self._messages_sent())
        self.recorded.append(ChatMessageEffect(text=text, is_reply=True))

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
