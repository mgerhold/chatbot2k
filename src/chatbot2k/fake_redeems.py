"""Fake redeems (#302): the broadcaster tries a reward script in the editor and sees what would happen.

A fake redeem takes the same steps as a real one (`chatbot2k.redemptions`): the checks of the viewer's text, then
the script. It runs in one of two modes:

- **Preview**: the script runs with `PreviewEffects`: chat messages are only recorded, texts are synthesized (and can
  be played in the browser) but not read out on stream.
- **On stream** (#467): the script's effects happen for real (`RecordingEffects` with the bot's `LiveEffects`): chat
  messages are sent, Discord messages are posted, texts are read out and the overlay shows and plays.

In both modes, nothing happens on Twitch (there is no real redemption to fulfill or refund, and moderators aren't
asked: the broadcaster chooses what they would decide), the bot's own messages about the redemption (held, refunded)
aren't sent, the stores' new values stay in memory, and the redemption isn't recorded. The result is a timeline of
what happened, or would have happened.
"""

import asyncio
import json
from collections.abc import Callable
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final
from typing import Optional
from typing import assert_never
from typing import final
from typing import override
from uuid import uuid4

from pydantic import TypeAdapter

from chatbot2k.app_state import AppState
from chatbot2k.command_handlers.loader import make_script_caller
from chatbot2k.command_handlers.script_command_handler import script_max_steps
from chatbot2k.command_handlers.script_command_handler import script_timeout_seconds
from chatbot2k.database.engine import ScriptStoreData
from chatbot2k.moderation.input_check import InputVerdict
from chatbot2k.moderation.input_check import TextChecks
from chatbot2k.moderation.input_check import check_input
from chatbot2k.moderation.reviews import REVIEWS_PATH
from chatbot2k.moderation.reviews import ReviewDecision
from chatbot2k.redemptions import REASON_BLOCKED
from chatbot2k.redemptions import REASON_FAILED
from chatbot2k.redemptions import REASON_NOT_REVIEWED
from chatbot2k.redemptions import REASON_REFUSED
from chatbot2k.redemptions import REASON_TTS_OFF
from chatbot2k.redemptions import held_message
from chatbot2k.redemptions import reason_too_long
from chatbot2k.redemptions import refund_message
from chatbot2k.script_runs.effects import MAX_DISCORD_MESSAGE_LENGTH
from chatbot2k.script_runs.effects import DiscordMessage
from chatbot2k.script_runs.effects import DiscordSendOutcome
from chatbot2k.script_runs.effects import Effects
from chatbot2k.script_runs.effects import TtsSayOutcome
from chatbot2k.script_runs.preview_effects import ChatMessageEffect
from chatbot2k.script_runs.preview_effects import DiscordMessageEffect
from chatbot2k.script_runs.preview_effects import PreviewEffects
from chatbot2k.script_runs.preview_effects import RecordedEffect
from chatbot2k.script_runs.preview_effects import ReviewEffect
from chatbot2k.script_runs.preview_effects import TtsEffect
from chatbot2k.script_runs.redemptions import Redemption
from chatbot2k.script_runs.redemptions import RedemptionDecision
from chatbot2k.script_runs.redemptions import RedemptionDecisionKind
from chatbot2k.script_runs.stores import BasicPersistentStore
from chatbot2k.script_runs.stores import PreviewPersistentStore
from chatbot2k.script_runs.stores import StoreKey
from chatbot2k.scripting_engine.compiler import CompiledScript
from chatbot2k.scripting_engine.database_persistent_store import DatabasePersistentStore
from chatbot2k.scripting_engine.runner import run_reward_script
from chatbot2k.scripting_engine.types.value import Value
from chatbot2k.stage.animations import Animation
from chatbot2k.stage.animations import AnimationPreset
from chatbot2k.stage.script_effects import OverlayHideEffect
from chatbot2k.stage.script_effects import OverlayPersistEffect
from chatbot2k.stage.script_effects import OverlayShowEffect
from chatbot2k.stage.script_effects import OverlayWaitEffect
from chatbot2k.stage.script_effects import RecordingStageEffects
from chatbot2k.stage.script_effects import SoundEffect
from chatbot2k.stage.script_effects import StageEffect
from chatbot2k.stage.script_effects import StageEffects
from chatbot2k.stage.script_effects import StageWarningEffect
from chatbot2k.translation_key import TranslationKey
from chatbot2k.tts.player import TtsRequestInfo
from chatbot2k.tts.types import TtsLanguage
from chatbot2k.utils.public_url import get_public_base_url

# Waiting for effects (synthesizing the texts) may take this long in a fake redeem, instead of the minutes a real
# redemption may wait for the TTS queue.
FAKE_REDEEM_MAX_WAITING_SECONDS: Final = 2 * 60
MAX_FAKE_USER_LENGTH: Final = 25
# What a test run on stream says about itself (#343, #467).
ON_STREAM_DETAIL: Final = (
    "On stream: chat messages are sent, Discord messages are posted, texts are read out and the overlay shows and "
    + "plays for real."
)

# Only one fake redeem at a time: synthesizing texts costs CPU, which the texts read out on stream need.
_running: Final = asyncio.Lock()

_VALUE_ADAPTER: Final = TypeAdapter[Value](Value)
_LANGUAGE_NAMES: Final = {TtsLanguage.ENGLISH: "English", TtsLanguage.GERMAN: "German"}
_REVIEW_DECISION_LABELS: Final = {
    ReviewDecision.ALLOWED: "A moderator allowed the text.",
    ReviewDecision.REFUSED: "A moderator refused the text.",
    ReviewDecision.TIMEOUT: "No moderator decided within 10 minutes.",
    ReviewDecision.WITHDRAWN: "TTS was turned off while the text waited.",
}


@final
class FakeRedeemBusyError(Exception):
    pass


@final
class EntryKind(StrEnum):
    REDEEMED = "redeemed"
    # A test run of a chat command script (see `chatbot2k.command_scripts`): the command as sent.
    COMMAND = "command"
    # A fake Twitch event for an event script (see `chatbot2k.fake_events`): what happened.
    EVENT = "event"
    TEXT_CHECK = "text_check"
    HELD = "held"
    CHAT_MESSAGE = "chat_message"
    # A message to Discord ('discord_send').
    DISCORD_MESSAGE = "discord_message"
    TTS = "tts"
    MODERATOR_REVIEW = "moderator_review"
    # The overlay functions (#347): elements shown, hidden, waited for, made persistent.
    OVERLAY = "overlay"
    SOUND = "sound"
    STORE_CHANGES = "store_changes"
    # What an event script printed (event scripts don't send it to the chat).
    OUTPUT = "output"
    # An event script ran without an error.
    FINISHED = "finished"
    ERROR = "error"
    FULFILLED = "fulfilled"
    REFUNDED = "refunded"
    # Test runs of new-language scripts (`chatbot2k.script_test_runs`): a fake chat message for a chat pattern, a call
    # by another script (also calls the script makes), `log` lines, waits a preview skipped, spawned runs, signals,
    # and a run that didn't start (the permission setting, or arguments that don't fit).
    CHAT = "chat"
    CALL = "call"
    LOG = "log"
    WAIT = "wait"
    SPAWNED = "spawned"
    SIGNAL = "signal"
    REFUSED = "refused"


@final
class Tone(StrEnum):
    NEUTRAL = "neutral"
    SUCCESS = "success"
    WARNING = "warning"
    DANGER = "danger"


@final
@dataclass(frozen=True)
class AudioChunk:
    text: str
    url: str
    duration_seconds: float


@final
@dataclass(frozen=True)
class StoreChange:
    name: str
    # `None`: the store had no value before.
    before: Optional[str]
    after: str


@final
@dataclass(frozen=True)
class TimelineEntry:
    kind: EntryKind
    title: str
    # A text from the redemption or the script (shown as a quote).
    text: Optional[str] = None
    detail: Optional[str] = None
    tone: Tone = Tone.NEUTRAL
    audio: tuple[AudioChunk, ...] = ()
    store_changes: tuple[StoreChange, ...] = ()


@final
@dataclass(frozen=True)
class FakeRedeem:
    """What the broadcaster enters for a fake redeem: who redeems, their text and what a moderator would decide."""

    user_display_name: str
    user_input: str
    review_decision: ReviewDecision


async def run_fake_redeem(
    app_state: AppState,
    *,
    compiled: CompiledScript,
    stores: Sequence[ScriptStoreData],
    checks: TextChecks,
    reward_title: str,
    cost: int,
    twitch_reward_id: Optional[str],
    redeem: FakeRedeem,
    live_effects: Optional[Callable[[TtsRequestInfo], Effects]] = None,
) -> list[TimelineEntry]:
    """
    Runs the compiled reward script for a fake redeem and returns what would have happened. `stores` are the
    values of the reward script's own stores to start from. With `live_effects` (the bot's real effects, for where
    the texts read out come from), the script's effects happen for real (on stream, #467); without, it is a preview.
    Raises `FakeRedeemBusyError` if another fake redeem is running.
    """
    if _running.locked():
        raise FakeRedeemBusyError("Another fake redeem is running. Try again in a moment.")
    async with _running:
        return await _run(
            app_state,
            compiled=compiled,
            stores=stores,
            checks=checks,
            reward_title=reward_title,
            cost=cost,
            twitch_reward_id=twitch_reward_id,
            redeem=redeem,
            live_effects=live_effects,
        )


@final
@dataclass(frozen=True)
class CheckedText:
    """The viewer's text of a fake redeem after the checks (the script runs with it)."""

    cleaned: str
    raw: str
    approved_texts: tuple[str, ...]  # Texts a moderator allowed (as chosen for the test).


@final
class RedeemTimeline:
    """The parts of a fake redeem's timeline that don't depend on the scripting language: the redemption, the checks
    of the viewer's text (they may end the redemption before the script runs), and the decision with the bot's
    messages about it. Fake redeems of new-language scripts use it too (`chatbot2k.script_test_runs`)."""

    def __init__(
        self, app_state: AppState, *, redeem: FakeRedeem, reward_title: str, cost: int, on_stream: bool
    ) -> None:
        self._app_state: Final = app_state
        self._redeem: Final = redeem
        self._reward_title: Final = reward_title
        self._on_stream: Final = on_stream
        self.entries: Final[list[TimelineEntry]] = [
            TimelineEntry(
                EntryKind.REDEEMED,
                f"{redeem.user_display_name} redeems “{reward_title}” ({cost:,} points)",
                text=redeem.user_input or None,
                detail=f"A test. {ON_STREAM_DETAIL} {_NOT_ON_TWITCH}" if on_stream else None,
            )
        ]
        # The bot's own messages about the redemption: on stream, they aren't sent (nothing was redeemed on Twitch).
        self._bot_tells: Final = "The bot would tell the chat" if on_stream else "The bot tells the chat"
        self._bot_tells_detail: Final = "Not sent: this test isn't a real redemption." if on_stream else None

    def refunded(self, reason: str, detail: Optional[str] = None) -> list[TimelineEntry]:
        """Ends the timeline with the refund and the bot's message about it."""
        template: Final = self._app_state.translations_manager.get_translation(
            TranslationKey.REWARD_REDEMPTION_REFUNDED
        )
        user: Final = self._redeem.user_display_name
        message: Final = refund_message(template, user=user.lower(), reward=self._reward_title, reason=reason)
        self.entries.append(
            TimelineEntry(
                EntryKind.REFUNDED,
                "Would be refunded on Twitch" if self._on_stream else "Refunded",
                text=reason,
                detail=detail,
                tone=Tone.WARNING,
            )
        )
        self.entries.append(
            TimelineEntry(EntryKind.CHAT_MESSAGE, self._bot_tells, text=message, detail=self._bot_tells_detail)
        )
        return self.entries

    def check_text(self, checks: TextChecks, *, input_help: str) -> Optional[CheckedText]:
        """Checks the viewer's text as for a real redemption and adds what happened; `None` if the redemption ends
        here (refunded: the script doesn't run). `input_help`: how the script gets the cleaned and the raw text."""
        redeem: Final = self._redeem
        timeline: Final = self.entries
        checked: Final = check_input(self._app_state.database, checks, redeem.user_input)
        approved_texts: tuple[str, ...] = ()
        if redeem.user_input:
            if checked.cleaned != checked.raw:
                timeline.append(
                    TimelineEntry(EntryKind.TEXT_CHECK, "Text cleaned up", text=checked.cleaned, detail=input_help)
                )
            match checked.verdict:
                case InputVerdict.TOO_LONG:
                    self.refunded(reason_too_long(checks.max_input_length or 0), "The script doesn't run.")
                    return None
                case InputVerdict.BLOCKED:
                    timeline.append(
                        TimelineEntry(EntryKind.TEXT_CHECK, "Blocked term found", detail=checked.hits, tone=Tone.DANGER)
                    )
                    self.refunded(REASON_BLOCKED, "The script doesn't run.")
                    return None
                case InputVerdict.UNCERTAIN:
                    template = self._app_state.translations_manager.get_translation(
                        TranslationKey.REWARD_REDEMPTION_HELD
                    )
                    timeline.append(
                        TimelineEntry(
                            EntryKind.HELD,
                            "Would wait for a moderator" if self._on_stream else "Waits for a moderator",
                            detail=f"The text may contain a blocked term: {checked.hits}",
                            tone=Tone.WARNING,
                        )
                    )
                    timeline.append(
                        TimelineEntry(
                            EntryKind.CHAT_MESSAGE,
                            self._bot_tells,
                            detail=self._bot_tells_detail,
                            text=held_message(
                                template,
                                broadcaster=self._app_state.config.twitch_channel,
                                user=redeem.user_display_name,
                                reward=self._reward_title,
                                url=get_public_base_url(self._app_state.config) + REVIEWS_PATH,
                            ),
                        )
                    )
                    timeline.append(_review_entry("Moderator decides", redeem.review_decision))
                    match redeem.review_decision:
                        case ReviewDecision.ALLOWED:
                            approved_texts = (checked.raw, checked.cleaned)
                        case ReviewDecision.REFUSED:
                            self.refunded(REASON_REFUSED, "The script doesn't run.")
                            return None
                        case ReviewDecision.TIMEOUT:
                            self.refunded(REASON_NOT_REVIEWED, "The script doesn't run.")
                            return None
                        case ReviewDecision.WITHDRAWN:
                            self.refunded(REASON_TTS_OFF, "The script doesn't run.")
                            return None
                case InputVerdict.ALLOWED:
                    timeline.append(
                        TimelineEntry(EntryKind.TEXT_CHECK, "No blocked terms found", tone=Tone.SUCCESS)
                        if checks.check_terms
                        else TimelineEntry(
                            EntryKind.TEXT_CHECK,
                            "Not checked for blocked terms",
                            detail="The check is off for this reward. tts.say still checks the text it reads out.",
                        )
                    )
        return CheckedText(cleaned=checked.cleaned, raw=checked.raw, approved_texts=approved_texts)

    def decided(self, decision: Optional[RedemptionDecision], *, missing: str) -> list[TimelineEntry]:
        """Ends the timeline with the script's decision (`None`: refunded; `missing` says why there is none)."""
        if decision is None:
            return self.refunded(REASON_FAILED, missing)
        match decision.kind:
            case RedemptionDecisionKind.FULFILL:
                self.entries.append(
                    TimelineEntry(
                        EntryKind.FULFILLED, "Would be fulfilled on Twitch", detail=_NOT_ON_TWITCH, tone=Tone.SUCCESS
                    )
                    if self._on_stream
                    else TimelineEntry(EntryKind.FULFILLED, "Fulfilled", tone=Tone.SUCCESS)
                )
                return self.entries
            case RedemptionDecisionKind.REFUND:
                return self.refunded(decision.reason or REASON_FAILED, "The script refunded the redemption.")


async def _run(
    app_state: AppState,
    *,
    compiled: CompiledScript,
    stores: Sequence[ScriptStoreData],
    checks: TextChecks,
    reward_title: str,
    cost: int,
    twitch_reward_id: Optional[str],
    redeem: FakeRedeem,
    live_effects: Optional[Callable[[TtsRequestInfo], Effects]],
) -> list[TimelineEntry]:
    user: Final = redeem.user_display_name
    on_stream: Final = live_effects is not None
    redeemed: Final = RedeemTimeline(
        app_state, redeem=redeem, reward_title=reward_title, cost=cost, on_stream=on_stream
    )
    timeline: Final = redeemed.entries
    checked: Final = redeemed.check_text(
        checks,
        input_help="The script gets this text as redemption.input; redemption.input_raw has the text as entered.",
    )
    if checked is None:
        return timeline

    redemption_id: Final = f"fake-{uuid4()}"
    effects: Final = (
        PreviewEffects(review_decision=redeem.review_decision, tts_player=app_state.tts_player)
        if live_effects is None
        else RecordingEffects(
            live_effects(
                TtsRequestInfo(
                    redemption_id=redemption_id, user_display_name=user, reward_title=f"{reward_title} (test)"
                )
            ),
            review_decision=redeem.review_decision,
        )
    )
    persistent_store: Final = PreviewPersistentStore(StartingStores(compiled, stores, app_state))
    result: Final = await run_reward_script(
        compiled.script,
        redemption=Redemption(
            redemption_id=redemption_id,
            reward_id=twitch_reward_id or "fake",
            reward_title=reward_title,
            cost=cost,
            user_id="fake",
            user_login=user.lower(),
            user_display_name=user,
            user_input=checked.cleaned,
            user_input_raw=checked.raw,
        ),
        effects=effects,
        persistent_store=persistent_store,
        call_script=make_script_caller(app_state),
        app_state=app_state,
        timeout_seconds=script_timeout_seconds(app_state.database),
        max_steps=script_max_steps(app_state.database),
        max_waiting_seconds=FAKE_REDEEM_MAX_WAITING_SECONDS,
        approved_texts=list(checked.approved_texts),
    )
    timeline.extend(live_effect_entry(effect) if on_stream else effect_entry(effect) for effect in effects.recorded)

    changes: Final = persistent_store.changes()
    if changes:
        timeline.append(
            TimelineEntry(
                EntryKind.STORE_CHANGES,
                "Stored values change",
                detail="Only in this test: the stored values stay as they are.",
                store_changes=tuple(
                    StoreChange(
                        name=store_label(key, compiled),
                        before=None if before is None else _shown(before),
                        after=_shown(after),
                    )
                    for key, (before, after) in changes.items()
                ),
            )
        )
    if result.error is not None:
        where: Final = "" if result.error_line is None else f" (line {result.error_line})"
        timeline.append(
            TimelineEntry(EntryKind.ERROR, f"The script failed{where}", text=result.error, tone=Tone.DANGER)
        )
    return redeemed.decided(result.decision, missing="The script didn't fulfill or refund the redemption.")


def effect_entry(effect: RecordedEffect) -> TimelineEntry:
    """How an effect of the script shows up in the timeline. Every kind of effect needs one (see the tests)."""
    match effect:
        case ChatMessageEffect(text=text, is_reply=is_reply):
            title: Final = "The script answers" if is_reply else "The script sends a chat message"
            return TimelineEntry(EntryKind.CHAT_MESSAGE, title, text=text)
        case DiscordMessageEffect():
            return discord_entry(effect, on_stream=False)
        case TtsEffect():
            return _tts_entry(effect)
        case ReviewEffect(text=text, decision=decision):
            return _review_entry("The script asks a moderator", decision, text=text)
        case OverlayShowEffect():
            layer: Final = "its default layer" if effect.layer_name is None else f"the layer “{effect.layer_name}”"
            return TimelineEntry(
                EntryKind.OVERLAY,
                f"The overlay shows the template '{effect.template}'",
                text=effect.shown_text or None,
                detail=f"Enters with {_animation_label(effect.enter)}, on {layer}. Handle: {effect.handle}. "
                + _ONLY_HERE,
            )
        case OverlayHideEffect(handle=handle, exit=exit, found=found, at_end=at_end):
            if not found:
                return TimelineEntry(
                    EntryKind.OVERLAY,
                    f"Nothing to hide: {handle} doesn't show",
                    detail="'overlay_hide' returns 'false'.",
                )
            how: Final = "the template's exit animation" if exit is None else _animation_label(exit)
            ended: Final = " (the script has ended)" if at_end else ""
            return TimelineEntry(EntryKind.OVERLAY, f"{handle} leaves the overlay{ended}", detail=f"With {how}.")
        case OverlayWaitEffect(handle=handle, seconds=seconds):
            return TimelineEntry(
                EntryKind.OVERLAY,
                f"The script waits for {handle}",
                detail=f"On stream: {seconds:.1f} s (its enter animation and how long it shows). Here: no waiting.",
            )
        case OverlayPersistEffect(handle=handle, found=found):
            return TimelineEntry(
                EntryKind.OVERLAY,
                f"{handle} stays after the script" if found else f"Nothing to keep: {handle} doesn't show",
                detail="Until a script hides it or it's removed on the Stage page." if found else None,
            )
        case SoundEffect(asset=asset):
            return TimelineEntry(EntryKind.SOUND, f"The overlay plays the sound '{asset}'", detail=_ONLY_HERE)
        case StageWarningEffect(message=message):
            return TimelineEntry(
                EntryKind.OVERLAY,
                "Warning: an asset is missing",
                detail=message + " Upload it on the Assets page, or change the script.",
                tone=Tone.WARNING,
            )
        case _:
            assert_never(effect)


_ONLY_HERE: Final = "Only here: nothing shows or plays on stream."
_NOT_ON_TWITCH: Final = "Nothing happens on Twitch: there is no real redemption to fulfill or refund."


def _animation_label(animation: Animation) -> str:
    if animation.preset == AnimationPreset.NONE:
        return "no animation"
    return f"'{animation.preset.value}' ({animation.duration_ms} ms)"


def discord_entry(effect: DiscordMessageEffect, *, on_stream: bool) -> TimelineEntry:
    """How a message to Discord shows up in the timeline: in a preview (nothing is posted) or `on_stream` (for real)."""
    message: Final = effect.message
    channel: Final = f"#{message.channel}"
    returned: Final = f"'discord_send' {'returned' if on_stream else 'returns'} '{effect.outcome.value}'."
    truncated: Final = (
        f"The text is cut to {MAX_DISCORD_MESSAGE_LENGTH:,} characters, Discord's limit. "
        if message.is_truncated
        else ""
    ) + ("@everyone, @here and role mentions ping in this channel. " if message.allow_pings else "")
    match effect.outcome:
        case DiscordSendOutcome.SENT:
            if on_stream:
                return TimelineEntry(
                    EntryKind.DISCORD_MESSAGE,
                    f"Posted to Discord {channel}",
                    text=message.text,
                    detail=truncated + returned,
                )
            return TimelineEntry(
                EntryKind.DISCORD_MESSAGE,
                f"Would post to Discord {channel}",
                text=message.text,
                detail=f"{truncated}Only here: nothing is posted to Discord. {returned}",
            )
        case DiscordSendOutcome.UNKNOWN_CHANNEL:
            return TimelineEntry(
                EntryKind.DISCORD_MESSAGE,
                f"Not posted to Discord: no channel named '{message.channel}'",
                text=message.text,
                detail=f"Add the channel in the admin area under Discord Channels. {returned}",
                tone=Tone.WARNING,
            )
        case DiscordSendOutcome.FAILED:
            reason: Final = (
                "The text is empty."
                if not message.text.strip()
                else "Discord isn't connected, or the bot can't post in the channel."
            )
            return TimelineEntry(
                EntryKind.DISCORD_MESSAGE,
                f"Not posted to Discord {channel}",
                text=message.text or None,
                detail=f"{reason} {returned}",
                tone=Tone.WARNING,
            )


def _tts_entry(effect: TtsEffect) -> TimelineEntry:
    returned: Final = f"tts.say returns TtsResult::{effect.outcome.value.capitalize()}."
    preview: Final = effect.preview
    if preview is None:
        match effect.outcome:
            case TtsSayOutcome.BLOCKED:
                title = "Not read out: blocked term"
            case TtsSayOutcome.UNCERTAIN:
                title = "Not read out: may contain a blocked term"
            case _:
                title = "Not read out"
        reason: Final = "" if effect.reason is None else f"{effect.reason}. "
        return TimelineEntry(EntryKind.TTS, title, text=effect.text, detail=reason + returned, tone=Tone.WARNING)
    language: Final = _LANGUAGE_NAMES[preview.language] + (" (detected)" if preview.is_language_detected else "")
    parts: Final = len(preview.chunk_texts)
    split: Final = "" if parts == 1 else f", in {parts} parts"
    failed: Final = " Synthesizing failed, so the rest isn't read out." if preview.failed else ""
    return TimelineEntry(
        EntryKind.TTS,
        "Read out" if not preview.failed else "Read out partly",
        text=effect.text,
        detail=f"{language}{split}.{failed} Only here: nothing is read out on stream. {returned}",
        tone=Tone.WARNING if preview.failed else Tone.NEUTRAL,
        audio=tuple(
            AudioChunk(text=chunk.text, url=chunk.audio_url, duration_seconds=chunk.duration_seconds)
            for chunk in preview.chunks
        ),
    )


def _review_entry(title: str, decision: ReviewDecision, *, text: Optional[str] = None) -> TimelineEntry:
    return TimelineEntry(
        EntryKind.MODERATOR_REVIEW,
        title,
        text=text,
        detail=f"{_REVIEW_DECISION_LABELS[decision]} (as chosen for this test)",
        tone=Tone.SUCCESS if decision == ReviewDecision.ALLOWED else Tone.WARNING,
    )


def store_label(key: StoreKey, compiled: CompiledScript) -> str:
    """How a changed store is named in the timeline: other scripts' stores with their script's name."""
    return key.store_name if key.script_name == compiled.script.name else f"{key.script_name}: {key.store_name}"


def _shown(value: Value) -> str:
    return value.to_string()


@final
class StartingStores(BasicPersistentStore[Value]):
    """The values a fake redeem (or a test run of a command) starts from: the script's own stores from `stores`, the
    other scripts' stores from the database. Never written to (`PreviewPersistentStore` keeps the writes)."""

    def __init__(self, compiled: CompiledScript, stores: Sequence[ScriptStoreData], app_state: AppState) -> None:
        self._name: Final = compiled.script.name
        self._own: Final = {
            store.store_name: _VALUE_ADAPTER.validate_python(json.loads(store.value_json)) for store in stores
        }
        self._others: Final = DatabasePersistentStore(app_state.database)

    @override
    def read_values(self, keys: set[StoreKey]) -> dict[StoreKey, Value]:
        own: Final = {key for key in keys if key.script_name == self._name}
        result: Final = self._others.read_values(keys - own)
        for key in own:
            if key.store_name in self._own:
                result[key] = self._own[key.store_name]
        return result

    @override
    def store_values(self, values: dict[StoreKey, Value]) -> None:
        raise AssertionError("A fake redeem must not change stored values.")


@final
class RecordingEffects(Effects):
    """Executes the effects with `effects` (e.g. `LiveEffects`) and records them, to list what happened on stream. With
    a `review_decision`, `moderator_review()` returns it right away instead of asking a moderator (a test run of a
    reward script on stream, #467: there is no real redemption to review)."""

    def __init__(self, effects: Effects, *, review_decision: Optional[ReviewDecision] = None) -> None:
        self._effects: Final = effects
        self._review_decision: Final = review_decision
        self.recorded: Final[list[RecordedEffect]] = []
        self._stage: Final = RecordingStageEffects(effects.stage, self._record_stage_effect)

    def _record_stage_effect(self, effect: StageEffect) -> None:
        self.recorded.append(effect)

    @property
    @override
    def stage(self) -> StageEffects:
        return self._stage

    @override
    async def send_chat_message(self, text: str) -> None:
        await self._effects.send_chat_message(text)
        self.recorded.append(ChatMessageEffect(text=text))

    @override
    async def send_discord_message(self, message: DiscordMessage) -> DiscordSendOutcome:
        outcome: Final = await self._effects.send_discord_message(message)
        self.recorded.append(DiscordMessageEffect(message=message, outcome=outcome))
        return outcome

    @override
    async def say(self, text: str, language: Optional[TtsLanguage]) -> TtsSayOutcome:
        outcome: Final = await self._effects.say(text, language)
        self.recorded.append(TtsEffect(text=text, language=language, outcome=outcome))
        return outcome

    @override
    async def skip_say(self, text: str, language: Optional[TtsLanguage], outcome: TtsSayOutcome, reason: str) -> None:
        await self._effects.skip_say(text, language, outcome, reason)
        self.recorded.append(TtsEffect(text=text, language=language, outcome=outcome, reason=reason))

    @override
    async def request_review(self, text: str) -> ReviewDecision:
        if self._review_decision is None:
            return await self._effects.request_review(text)
        self.recorded.append(ReviewEffect(text=text, decision=self._review_decision))
        return self._review_decision


def live_effect_entry(effect: RecordedEffect) -> TimelineEntry:
    """How an effect that happened for real shows up in the timeline."""
    match effect:
        case ChatMessageEffect(text=text):
            return TimelineEntry(EntryKind.CHAT_MESSAGE, "The script sent a chat message", text=text)
        case DiscordMessageEffect():
            return discord_entry(effect, on_stream=True)
        case TtsEffect(text=text, outcome=outcome, reason=None):
            returned: Final = f"tts.say returned TtsResult::{outcome.value.capitalize()}."
            match outcome:
                case TtsSayOutcome.PLAYED:
                    return TimelineEntry(EntryKind.TTS, "Read out on stream", text=text, detail=returned)
                case TtsSayOutcome.REJECTED:
                    title = "Not read out: empty or too long text, or too many texts waiting"
                case TtsSayOutcome.SKIPPED:
                    title = "Not read out completely: skipped, or TTS is off"
                case TtsSayOutcome.FAILED:
                    title = "Not read out completely: synthesizing failed"
                case _:
                    title = "Not read out"
            return TimelineEntry(EntryKind.TTS, title, text=text, detail=returned, tone=Tone.WARNING)
        case OverlayShowEffect(handle=handle, template=template):
            return TimelineEntry(
                EntryKind.OVERLAY,
                f"Shown on the overlay: the template '{template}'",
                text=effect.shown_text or None,
                detail=f"Handle: {handle}.",
            )
        case OverlayWaitEffect(handle=handle, seconds=seconds):
            return TimelineEntry(EntryKind.OVERLAY, f"The script waited {seconds:.1f} s for {handle}")
        case SoundEffect(asset=asset):
            return TimelineEntry(EntryKind.SOUND, f"Played on the overlay: the sound '{asset}'")
        case _:
            # Texts with (maybe) a blocked term, which aren't read out in either mode; elements that leave.
            return effect_entry(effect)
