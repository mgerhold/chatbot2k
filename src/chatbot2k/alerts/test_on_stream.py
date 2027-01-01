"""Test on stream (#349, A9): the operation `test_on_stream` plays an alert on the real overlay for a fake event.

Decided on #349 (decision 24 of 2026-12-27):

- it plays the draft (the default) or the published version, generated **in memory** like the preview
  (`alerts.preview`), so the published alert keeps playing what it played;
- the overlay, the sounds and TTS are real (the bot's live effects);
- chat and Discord messages are **sent for real**, like a real event would (decided on #684, 2027-01-01, reversing
  decision 6 for test on stream; the editor's canvas preview still only records them);
- stored values don't change, and nothing goes into the Event Log (`Origin.TEST_ON_STREAM`, a fake event that isn't
  recorded);
- there is no confirmation dialog.

The run takes as long as the alert does (real time, not the preview's virtual clock), and it shares the one slot of
the script editors' test runs (`exclusive_test_run`). It doesn't wait for the alert's lane: it plays at once, like
the script editors' on-stream tests.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from typing import Final
from typing import Optional
from typing import final
from typing import override
from uuid import uuid4

from chatbot2k.alerts.codegen import generate
from chatbot2k.alerts.document import AlertDocument
from chatbot2k.alerts.operations import OperationError
from chatbot2k.alerts.operations import StreamTestArguments
from chatbot2k.alerts.preview import compile_generated
from chatbot2k.alerts.publish import AlertPublisher
from chatbot2k.app_state import AppState
from chatbot2k.database.tables import StageAlert
from chatbot2k.fake_events import FakeEventError
from chatbot2k.fake_events import make_fake_event
from chatbot2k.fake_redeems import FAKE_REDEEM_MAX_WAITING_SECONDS
from chatbot2k.moderation.reviews import ReviewDecision
from chatbot2k.script_runs.effects import DiscordMessage
from chatbot2k.script_runs.effects import DiscordSendOutcome
from chatbot2k.script_runs.effects import Effects
from chatbot2k.script_runs.effects import TtsSayOutcome
from chatbot2k.script_runs.effects import check_chat_message_limit
from chatbot2k.script_runs.preview_effects import ChatMessageEffect
from chatbot2k.script_runs.preview_effects import DiscordMessageEffect
from chatbot2k.script_runs.preview_effects import PrepareSpeechEffect
from chatbot2k.script_runs.preview_effects import RecordedEffect
from chatbot2k.script_runs.preview_effects import TtsEffect
from chatbot2k.script_test_runs import TestRunBusyError
from chatbot2k.script_test_runs import exclusive_test_run
from chatbot2k.scripting.builtins.host import Origin
from chatbot2k.scripting.runtime.runs import ChatTargets
from chatbot2k.scripting.runtime.runs import EventStart
from chatbot2k.scripting.runtime.runs import run_v3_script
from chatbot2k.stage.scenes import PreparedSpeech
from chatbot2k.stage.script_effects import OverlayShowEffect
from chatbot2k.stage.script_effects import RecordingStageEffects
from chatbot2k.stage.script_effects import SoundEffect
from chatbot2k.stage.script_effects import StageEffect
from chatbot2k.stage.script_effects import StageEffects
from chatbot2k.tts.player import TtsRequestInfo
from chatbot2k.tts.types import TtsLanguage

# Why a test on stream can't run while the bot's main loop hasn't started (it has the live effects).
NEEDS_THE_BOT: Final = "The bot isn't running, so nothing can play on stream. Try again in a moment."

type LiveEffects = Callable[[TtsRequestInfo], Effects]


@final
class StreamTestEffects(Effects):
    """The effects of a test on stream: the overlay, sounds, TTS, chat and Discord messages go to `live` (the bot's
    real effects) and are recorded (chat and Discord messages with the limit of a real run)."""

    def __init__(self, live: Effects) -> None:
        self._live: Final = live
        self.recorded: Final[list[RecordedEffect]] = []
        self._stage: Final = RecordingStageEffects(live.stage, self._record_stage_effect)

    def _record_stage_effect(self, effect: StageEffect) -> None:
        self.recorded.append(effect)

    def _messages_sent(self) -> int:
        return sum(isinstance(effect, ChatMessageEffect | DiscordMessageEffect) for effect in self.recorded)

    @property
    @override
    def stage(self) -> StageEffects:
        return self._stage

    @override
    async def send_chat_message(self, text: str) -> None:
        check_chat_message_limit(self._messages_sent())
        await self._live.send_chat_message(text)
        self.recorded.append(ChatMessageEffect(text=text))

    @override
    async def send_chat_reply(self, text: str) -> None:
        check_chat_message_limit(self._messages_sent())
        await self._live.send_chat_reply(text)
        self.recorded.append(ChatMessageEffect(text=text, is_reply=True))

    @override
    async def send_discord_message(self, message: DiscordMessage) -> DiscordSendOutcome:
        check_chat_message_limit(self._messages_sent())
        outcome: Final = await self._live.send_discord_message(message)
        self.recorded.append(DiscordMessageEffect(message=message, outcome=outcome))
        return outcome

    @override
    async def say(self, text: str, language: Optional[TtsLanguage]) -> TtsSayOutcome:
        outcome: Final = await self._live.say(text, language)
        self.recorded.append(TtsEffect(text=text, language=language, outcome=outcome))
        return outcome

    @override
    async def skip_say(self, text: str, language: Optional[TtsLanguage], outcome: TtsSayOutcome, reason: str) -> None:
        await self._live.skip_say(text, language, outcome, reason)
        self.recorded.append(TtsEffect(text=text, language=language, outcome=outcome, reason=reason))

    @override
    async def prepare_speech(self, text: str, language: Optional[TtsLanguage]) -> PreparedSpeech:
        speech: Final = await self._live.prepare_speech(text, language)
        self.recorded.append(
            PrepareSpeechEffect(
                text=text, language=language, ready=speech.ready, length_ms=speech.length_ms, reason=speech.reason
            )
        )
        return speech

    @override
    async def request_review(self, text: str) -> ReviewDecision:
        # Generated scripts never ask a moderator; a test has no one to ask.
        del text
        return ReviewDecision.REFUSED


@final
@dataclass(frozen=True, kw_only=True)
class StreamTestResult:
    """What a test on stream did. `variant`: the ID of the variant whose scene showed (`None`: none showed);
    `is_overlay_connected`: whether an overlay was connected to show it; `chat`/`discord`: the messages that were sent
    (`discord`: channel, text and `discord.send`'s outcome); `error`: the run's error, if it failed."""

    source: str
    revision: Optional[int]
    variant: Optional[str]
    is_overlay_connected: bool
    shown: tuple[str, ...] = ()
    sounds: tuple[str, ...] = ()
    tts: tuple[tuple[str, str], ...] = ()
    chat: tuple[str, ...] = ()
    discord: tuple[tuple[str, str, str], ...] = ()
    error: Optional[str] = None
    error_line: Optional[int] = None
    log: tuple[str, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "revision": self.revision,
            "variant": self.variant,
            "is_overlay_connected": self.is_overlay_connected,
            "shown": list(self.shown),
            "sounds": list(self.sounds),
            "tts": [{"text": text, "outcome": outcome} for text, outcome in self.tts],
            "chat": list(self.chat),
            "discord": [
                {"channel": channel, "text": text, "outcome": outcome} for channel, text, outcome in self.discord
            ],
            "error": self.error,
            "error_line": self.error_line,
            "log": list(self.log),
        }


@final
class AlertStreamTester:
    """Runs the tests on stream of alerts (`AlertService.test_on_stream` calls it). `live_effects`: the bot's real
    effects for a run (`None`: the running bot's, `EventScriptHandler.live_effects_for`; refused while it isn't
    running)."""

    def __init__(self, app_state: AppState, *, live_effects: Optional[LiveEffects] = None) -> None:
        self._app_state: Final = app_state
        self._live_effects: Final = live_effects
        self._publisher: Final = AlertPublisher(app_state)

    def _live(self) -> LiveEffects:
        if self._live_effects is not None:
            return self._live_effects
        handler: Final = self._app_state.event_script_handler
        if handler is None:
            raise OperationError(NEEDS_THE_BOT)
        return handler.live_effects_for

    async def test_on_stream(
        self, row: StageAlert, document: AlertDocument, revision: Optional[int], args: StreamTestArguments
    ) -> StreamTestResult:
        """Plays `document` (the draft at `revision`, or the published version) on stream for the fake event. Raises
        `OperationError`."""
        app_state: Final = self._app_state
        live: Final = self._live()
        names: Final = self._publisher.template_names(row, document)
        generated: Final = generate(document, names)
        templates: Final = {template.name: template for template in generated.templates}
        script: Final = compile_generated(
            app_state, self._publisher.script_name(row, document), generated.source, document, [*templates]
        )
        try:
            event: Final = make_fake_event(
                document.event, args.event, broadcaster_login=app_state.config.twitch_channel
            )
        except FakeEventError as error:
            raise OperationError(*error.errors) from None
        effects: Final = StreamTestEffects(
            live(
                TtsRequestInfo(
                    redemption_id=f"test-{uuid4()}",
                    user_display_name="Anonymous" if event.user is None else event.user.display_name,
                    reward_title=f"{document.name} (test)",
                )
            )
        )
        is_connected: Final = effects.stage.is_overlay_connected()
        try:
            async with exclusive_test_run():
                result = await run_v3_script(
                    app_state,
                    script,
                    EventStart(event=event),
                    targets=ChatTargets(send=effects.send_chat_message, reply=effects.send_chat_reply),
                    effects=effects,
                    origin=Origin.TEST_ON_STREAM,
                    max_waiting_seconds=FAKE_REDEEM_MAX_WAITING_SECONDS,
                    count_effects=lambda: len(effects.recorded),
                    templates=templates,
                )
        except TestRunBusyError as busy:
            raise OperationError(str(busy)) from None
        if not result.ran:
            raise OperationError(result.refused or "The alert's script didn't run.")
        recorded: Final = effects.recorded
        variants: Final = {name: variant for variant, name in names.items()}
        shown: Final = [effect.template for effect in recorded if isinstance(effect, OverlayShowEffect)]
        played: Final = [variants[template] for template in shown if template in variants]
        return StreamTestResult(
            source=args.source,
            revision=revision,
            variant=played[0] if played else None,
            is_overlay_connected=is_connected,
            shown=tuple(shown),
            sounds=tuple(effect.asset for effect in recorded if isinstance(effect, SoundEffect)),
            tts=tuple(
                (effect.text, effect.outcome.value)
                if isinstance(effect, TtsEffect)
                else (effect.text, TtsSayOutcome.PLAYED.value if effect.ready else TtsSayOutcome.SKIPPED.value)
                for effect in recorded
                if isinstance(effect, TtsEffect | PrepareSpeechEffect)
            ),
            chat=tuple(effect.text for effect in recorded if isinstance(effect, ChatMessageEffect)),
            discord=tuple(
                (effect.message.channel, effect.message.text, effect.outcome.value)
                for effect in recorded
                if isinstance(effect, DiscordMessageEffect)
            ),
            error=result.error,
            error_line=result.error_line,
            log=result.log,
        )
