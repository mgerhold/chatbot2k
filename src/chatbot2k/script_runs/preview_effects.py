"""`PreviewEffects`: the effects of a script run, recorded instead of executed (e.g. for a test run in the admin
interface), each with its time on the run's virtual clock (`chatbot2k.script_runs.virtual_time`, #349)."""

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
from chatbot2k.script_runs.effects import new_speech_id
from chatbot2k.script_runs.effects import speech_of
from chatbot2k.script_runs.effects import unready_speech
from chatbot2k.script_runs.virtual_time import advance
from chatbot2k.script_runs.virtual_time import virtual_now_ms
from chatbot2k.stage.scenes import PreparedSpeech
from chatbot2k.stage.scenes import SpeechAudio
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
class PrepareSpeechEffect:
    """A text prepared for a scene (`tts.prepare`, #683): synthesized, not read out yet."""

    text: str
    language: Optional[TtsLanguage]
    ready: bool
    length_ms: int
    reason: str = ""


@final
@dataclass(frozen=True)
class ReviewEffect:
    text: str
    # What `moderator_review()` returned to the script.
    decision: ReviewDecision


type RecordedEffect = (
    ChatMessageEffect | DiscordMessageEffect | TtsEffect | PrepareSpeechEffect | ReviewEffect | StageEffect
)

# Without a TTS player (tests), a prepared text lasts this long per character.
FAKE_SPEECH_MS_PER_CHARACTER: Final = 50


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

    Every effect is recorded with the time it happened at on the run's virtual clock (`times`, ms; 0 without a clock,
    see `chatbot2k.script_runs.virtual_time`), and a synthesized text advances the clock by its length, as a live
    `tts.say` waits until it's read out. `seed` gives the elements' seeds (`None`: new ones each time).
    """

    def __init__(
        self,
        *,
        tts_outcome: TtsSayOutcome = TtsSayOutcome.PLAYED,
        review_decision: ReviewDecision = ReviewDecision.ALLOWED,
        tts_player: Optional[TtsPlayer] = None,
        is_overlay_connected: bool = True,
        seed: Optional[int] = None,
    ) -> None:
        self._tts_outcome: Final = tts_outcome
        self._review_decision: Final = review_decision
        self._tts_player: Final = tts_player
        self.recorded: Final[list[RecordedEffect]] = []
        self.times: Final[list[int]] = []  # When each of `recorded` happened (virtual time, ms).
        self._stage: Final = PreviewStageEffects(self._record, is_overlay_connected=is_overlay_connected, seed=seed)

    def _record(self, effect: RecordedEffect) -> None:
        self.recorded.append(effect)
        self.times.append(virtual_now_ms())

    def timed(self) -> list[tuple[int, RecordedEffect]]:
        """The recorded effects with their times, in the order they were recorded."""
        return list(zip(self.times, self.recorded, strict=True))

    @property
    @override
    def stage(self) -> StageEffects:
        return self._stage

    def _messages_sent(self) -> int:
        return sum(isinstance(effect, ChatMessageEffect | DiscordMessageEffect) for effect in self.recorded)

    @override
    async def send_chat_message(self, text: str) -> None:
        check_chat_message_limit(self._messages_sent())
        self._record(ChatMessageEffect(text=text))

    @override
    async def send_chat_reply(self, text: str) -> None:
        check_chat_message_limit(self._messages_sent())
        self._record(ChatMessageEffect(text=text, is_reply=True))

    @override
    async def send_discord_message(self, message: DiscordMessage) -> DiscordSendOutcome:
        check_chat_message_limit(self._messages_sent())
        outcome: Final = message.problem() or DiscordSendOutcome.SENT
        self._record(DiscordMessageEffect(message=message, outcome=outcome))
        return outcome

    @override
    async def say(self, text: str, language: Optional[TtsLanguage]) -> TtsSayOutcome:
        if self._tts_player is None:
            self._record(TtsEffect(text=text, language=language, outcome=self._tts_outcome))
            return self._tts_outcome
        try:
            preview: Final = await self._tts_player.preview(text, language=language)
        except TtsError as e:
            self._record(TtsEffect(text=text, language=language, outcome=TtsSayOutcome.REJECTED, reason=str(e)))
            return TtsSayOutcome.REJECTED
        outcome: Final = TtsSayOutcome.FAILED if preview.failed else TtsSayOutcome.PLAYED
        self._record(TtsEffect(text=text, language=language, outcome=outcome, preview=preview))
        # A live run waits until it has been read out.
        advance(sum(chunk.duration_seconds for chunk in preview.chunks) * 1000)
        return outcome

    @override
    async def skip_say(self, text: str, language: Optional[TtsLanguage], outcome: TtsSayOutcome, reason: str) -> None:
        self._record(TtsEffect(text=text, language=language, outcome=outcome, reason=reason))

    @override
    async def request_review(self, text: str) -> ReviewDecision:
        self._record(ReviewEffect(text=text, decision=self._review_decision))
        return self._review_decision

    @override
    async def prepare_speech(self, text: str, language: Optional[TtsLanguage]) -> PreparedSpeech:
        """Synthesizes the text (cached per text and language, `TtsPlayer.prepare`), without waiting on the virtual
        clock: a live run prepares it before the scene starts. Without a TTS player, the speech has a made-up length
        (`FAKE_SPEECH_MS_PER_CHARACTER`) and no audio, unless `tts_outcome` says it fails."""
        speech: PreparedSpeech
        if self._tts_player is None:
            if self._tts_outcome is TtsSayOutcome.PLAYED:
                length = len(text) * FAKE_SPEECH_MS_PER_CHARACTER
                speech = PreparedSpeech(
                    id=new_speech_id(), text=text, ready=True, pieces=(SpeechAudio(url="", duration_ms=length),)
                )
            else:
                speech = unready_speech(text, f"TTS: {self._tts_outcome.value}")
        else:
            try:
                preview = await self._tts_player.prepare(text, language=language)
                speech = speech_of(text, preview, self._tts_player.pause_between_chunks_ms)
            except TtsError as error:
                speech = unready_speech(text, str(error))
        self._record(
            PrepareSpeechEffect(
                text=text, language=language, ready=speech.ready, length_ms=speech.length_ms, reason=speech.reason
            )
        )
        return speech
