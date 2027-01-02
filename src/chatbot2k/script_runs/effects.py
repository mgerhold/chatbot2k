"""The interface for the effects of a script run (`Effects`), i.e. every action with an effect outside the script, and
the outcomes it returns."""

from abc import ABC
from abc import abstractmethod
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING
from typing import Final
from typing import Optional
from typing import final
from typing import override
from uuid import uuid4

from chatbot2k.moderation.reviews import ReviewDecision
from chatbot2k.script_runs.errors import ExecutionError
from chatbot2k.stage.scenes import PreparedSpeech
from chatbot2k.stage.scenes import SpeechAudio
from chatbot2k.stage.script_effects import StageEffects
from chatbot2k.stage.script_effects import UnavailableStageEffects
from chatbot2k.tts.types import TtsLanguage

if TYPE_CHECKING:
    from chatbot2k.database.engine import Database
    from chatbot2k.tts.player import TtsPreview

# How many messages one script run may send with 'chat_send' and 'discord_send' (together), so that a loop can't flood
# the chat or Discord.
MAX_CHAT_MESSAGES_PER_RUN: Final = 5
# Discord doesn't accept longer messages: 'discord_send' cuts longer texts (see `DiscordMessage.of`).
MAX_DISCORD_MESSAGE_LENGTH: Final = 2000


@final
class ChatMessageLimitError(ExecutionError):
    """A script run tried to send more chat and Discord messages than `MAX_CHAT_MESSAGES_PER_RUN`."""


def check_chat_message_limit(messages_sent: int) -> None:
    """Raises if a script run that already sent `messages_sent` messages (chat and Discord) may not send another one."""
    if messages_sent >= MAX_CHAT_MESSAGES_PER_RUN:
        raise ChatMessageLimitError(
            f"A script may send at most {MAX_CHAT_MESSAGES_PER_RUN} chat messages ('chat_send' and 'discord_send' "
            + "together)."
        )


@final
class TtsSayOutcome(StrEnum):
    """What `tts_say()` returns to the script."""

    PLAYED = "played"
    # Synthesis failed (possibly after some sentences were played).
    FAILED = "failed"
    # Not queued at all: empty or too long text, or too many texts waiting.
    REJECTED = "rejected"
    # Skipped on the TTS queue page, possibly after some sentences were played, or TTS is off ('!tts off').
    SKIPPED = "skipped"
    # Not queued, since the text contains a blocked term (see `chatbot2k.moderation`).
    BLOCKED = "blocked"
    # Not queued, since the text may contain a blocked term. The script can ask a moderator ('moderator_review').
    UNCERTAIN = "uncertain"


@final
class DiscordSendOutcome(StrEnum):
    """What `discord_send()` returns to the script."""

    SENT = "sent"
    # No channel with that name is configured in the admin area (Discord Channels).
    UNKNOWN_CHANNEL = "unknown_channel"
    # Not posted: Discord isn't connected, the bot can't post in the channel, or the text is empty.
    FAILED = "failed"


@final
@dataclass(frozen=True)
class DiscordMessage:
    """A message a script posts to Discord with 'discord_send'."""

    # The channel's name as configured in the admin area (as the script wrote it, in lowercase).
    channel: str
    # The Discord channel it stands for; `None` if no channel has that name.
    channel_id: Optional[int]
    # The text as it is posted: cut to `MAX_DISCORD_MESSAGE_LENGTH` characters.
    text: str
    is_truncated: bool = False
    # Whether @everyone, @here and role mentions ping (the channel's setting in the admin area). Users never do.
    allow_pings: bool = False

    @classmethod
    def of(cls, channel: str, channel_id: Optional[int], text: str, *, allow_pings: bool = False) -> "DiscordMessage":
        if len(text) <= MAX_DISCORD_MESSAGE_LENGTH:
            return cls(channel=channel, channel_id=channel_id, text=text, allow_pings=allow_pings)
        return cls(
            channel=channel,
            channel_id=channel_id,
            text=text[: MAX_DISCORD_MESSAGE_LENGTH - 1] + "…",
            is_truncated=True,
            allow_pings=allow_pings,
        )

    @classmethod
    def for_channel(cls, database: "Database", channel: str, text: str) -> "DiscordMessage":
        """The message for the channel a script names (as configured on the Discord Channels page; case and surrounding
        spaces don't matter)."""
        name: Final = channel.strip().lower()
        configured: Final = database.get_discord_script_channel(name) if name else None
        return cls.of(
            name,
            None if configured is None else configured.discord_channel_id,
            text,
            allow_pings=configured is not None and configured.allow_pings,
        )

    def problem(self) -> Optional[DiscordSendOutcome]:
        """Why the message can't be posted at all, whoever posts it."""
        if self.channel_id is None:
            return DiscordSendOutcome.UNKNOWN_CHANNEL
        if not self.text.strip():
            # Discord doesn't accept empty messages.
            return DiscordSendOutcome.FAILED
        return None


class Effects(ABC):
    """Every action of a script with an effect outside the script goes through here."""

    @abstractmethod
    async def send_chat_message(self, text: str) -> None: ...

    async def send_chat_reply(self, text: str) -> None:
        """Answers the message that started the run (the new language's `chat.reply`), in its chat. Same limit as
        `send_chat_message`; by default, it is sent like one."""
        await self.send_chat_message(text)

    @abstractmethod
    async def say(self, text: str, language: Optional[TtsLanguage]) -> TtsSayOutcome:
        """Reads the text out and returns once it has been played (or failed)."""

    @abstractmethod
    async def skip_say(self, text: str, language: Optional[TtsLanguage], outcome: TtsSayOutcome, reason: str) -> None:
        """`tts_say()` doesn't read the text out, since it contains (or may contain) a blocked term: `reason`."""

    @abstractmethod
    async def request_review(self, text: str) -> ReviewDecision:
        """Asks a moderator whether the text may be used, and waits for the decision."""

    async def prepare_speech(self, text: str, language: Optional[TtsLanguage]) -> PreparedSpeech:
        """Synthesizes a text (already moderated) to be played as part of a scene (`tts.prepare`, #683), and returns
        it with its length. Not abstract, so that effects without TTS needn't implement it."""
        raise ExecutionError("Text-to-speech is not available here.")

    async def send_discord_message(self, message: DiscordMessage) -> DiscordSendOutcome:
        """Posts the message to Discord ('discord_send'). Counts against the same limit as `send_chat_message`. Not
        abstract, so that effects that don't post to Discord needn't implement it."""
        raise ExecutionError("Posting to Discord is not available here.")

    @property
    def stage(self) -> StageEffects:
        """The overlay (#347): elements and sounds. Not available unless an implementation provides it."""
        return _UNAVAILABLE_STAGE

    async def end_run(self) -> None:
        """The script run has ended (also if it failed): e.g. its elements on the overlay leave."""
        await self.stage.end_run()


_UNAVAILABLE_STAGE: Final = UnavailableStageEffects()


@final
class UnavailableEffects(Effects):
    """For code that must not have effects, e.g. the initial values of stores."""

    @override
    async def send_chat_message(self, text: str) -> None:
        raise ExecutionError("Sending chat messages is not available here.")

    @override
    async def say(self, text: str, language: Optional[TtsLanguage]) -> TtsSayOutcome:
        raise ExecutionError("Text-to-speech is not available here.")

    @override
    async def skip_say(self, text: str, language: Optional[TtsLanguage], outcome: TtsSayOutcome, reason: str) -> None:
        raise ExecutionError("Text-to-speech is not available here.")

    @override
    async def request_review(self, text: str) -> ReviewDecision:
        raise ExecutionError("Asking a moderator is not available here.")


def new_speech_id() -> str:
    return f"speech-{uuid4().hex[:16]}"


def unready_speech(text: str, reason: str) -> PreparedSpeech:
    """A speech that won't play (blocked, TTS off, synthesis failed): `reason` says why."""
    return PreparedSpeech(id=new_speech_id(), text=text, ready=False, reason=reason)


def speech_of(text: str, preview: "TtsPreview", pause_ms: int) -> PreparedSpeech:
    """The speech of a synthesized text (`TtsPlayer.prepare`)."""
    if preview.failed or not preview.chunks:
        return unready_speech(text, "The text couldn't be synthesized.")
    return PreparedSpeech(
        id=new_speech_id(),
        text=text,
        ready=True,
        pieces=tuple(
            SpeechAudio(url=chunk.audio_url, duration_ms=round(chunk.duration_seconds * 1000))
            for chunk in preview.chunks
        ),
        pause_ms=pause_ms,
    )
