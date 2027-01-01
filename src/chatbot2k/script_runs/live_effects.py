"""`LiveEffects`: the effects of a script run, executed for real."""

from collections.abc import Awaitable
from collections.abc import Callable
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
from chatbot2k.script_runs.effects import speech_of
from chatbot2k.script_runs.effects import unready_speech
from chatbot2k.script_runs.errors import ExecutionError
from chatbot2k.stage.scenes import PreparedSpeech
from chatbot2k.stage.script_effects import StageEffects
from chatbot2k.tts.player import TtsError
from chatbot2k.tts.player import TtsPlayer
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
        # Answers the message that started the run (`chat.reply` of the new language). `None`: like a chat message.
        send_chat_reply: Optional[Callable[[str], Awaitable[None]]] = None,
    ) -> None:
        self._send_chat_message: Final = send_chat_message
        self._tts_player: Final = tts_player
        self._request_review: Final = request_review
        self._tts_info: Final = tts_info
        self._stage: Final = stage
        self._send_discord_message: Final = send_discord_message
        self._send_chat_reply: Final = send_chat_reply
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
    async def send_chat_reply(self, text: str) -> None:
        if self._send_chat_reply is None:
            await self.send_chat_message(text)
            return
        check_chat_message_limit(self._messages_sent)
        self._messages_sent += 1
        await self._send_chat_reply(text)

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
    async def prepare_speech(self, text: str, language: Optional[TtsLanguage]) -> PreparedSpeech:
        if not self._tts_player.is_enabled:
            return unready_speech(text, "TTS is off.")
        try:
            preview: Final = await self._tts_player.prepare(text, language=language)
        except TtsError as error:
            return unready_speech(text, str(error))
        return speech_of(text, preview, self._tts_player.pause_between_chunks_ms)

    @override
    async def request_review(self, text: str) -> ReviewDecision:
        if self._request_review is None:
            raise ExecutionError("Asking a moderator is only available in reward scripts.")
        return await self._request_review(text)
