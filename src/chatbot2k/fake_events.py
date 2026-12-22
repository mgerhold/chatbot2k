"""Fake Twitch events (#343): the broadcaster tries an event script in the editor without waiting for a real follow,
sub or raid.

A fake event is an event model like the real ones (`make_fake_event`), built from the fields the broadcaster enters
(`FAKE_EVENT_FIELDS`: only the fields of the chosen kind, with defaults). The script runs for it as for a real event
(`run_fake_event`), in one of two modes:

- **Preview**: nothing happens on stream or in the chat (`PreviewEffects`). Texts are synthesized for the broadcaster
  to listen to, and the effects are listed.
- **On stream**: chat messages are sent, Discord messages are posted and texts are read out for real (the handler's
  `LiveEffects`), e.g. to check an alert in OBS. The effects are listed as they happened.

In both modes, stored values stay as they are (the changes are only listed), and the run isn't recorded in the Event
Log: the log holds the channel's real events (they count in the daily statistics and on the viewers' privacy pages).
The result is a timeline (`TimelineEntry`, like a fake redeem's). The alert editor (#349) can preview alerts the same
way.
"""

import asyncio
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from enum import StrEnum
from typing import Final
from typing import Optional
from typing import final
from typing import override
from uuid import uuid4

from chatbot2k.app_state import AppState
from chatbot2k.command_handlers.loader import make_script_caller
from chatbot2k.command_handlers.script_command_handler import script_max_steps
from chatbot2k.command_handlers.script_command_handler import script_timeout_seconds
from chatbot2k.database.engine import ScriptStoreData
from chatbot2k.event_log import describe
from chatbot2k.event_log import record_of_event
from chatbot2k.fake_redeems import FAKE_REDEEM_MAX_WAITING_SECONDS
from chatbot2k.fake_redeems import EntryKind
from chatbot2k.fake_redeems import StartingStores
from chatbot2k.fake_redeems import StoreChange
from chatbot2k.fake_redeems import TimelineEntry
from chatbot2k.fake_redeems import Tone
from chatbot2k.fake_redeems import discord_entry
from chatbot2k.fake_redeems import effect_entry
from chatbot2k.fake_redeems import store_label
from chatbot2k.moderation.reviews import ReviewDecision
from chatbot2k.scripting_engine.compiler import CompiledScript
from chatbot2k.scripting_engine.effects import ChatMessageEffect
from chatbot2k.scripting_engine.effects import DiscordMessageEffect
from chatbot2k.scripting_engine.effects import PreviewEffects
from chatbot2k.scripting_engine.effects import PreviewPersistentStore
from chatbot2k.scripting_engine.effects import RecordedEffect
from chatbot2k.scripting_engine.effects import TtsEffect
from chatbot2k.scripting_engine.environment import DiscordMessage
from chatbot2k.scripting_engine.environment import DiscordSendOutcome
from chatbot2k.scripting_engine.environment import Effects
from chatbot2k.scripting_engine.environment import TtsSayOutcome
from chatbot2k.scripting_engine.runner import run_event_script
from chatbot2k.stage.script_effects import OverlayShowEffect
from chatbot2k.stage.script_effects import OverlayWaitEffect
from chatbot2k.stage.script_effects import RecordingStageEffects
from chatbot2k.stage.script_effects import SoundEffect
from chatbot2k.stage.script_effects import StageEffect
from chatbot2k.stage.script_effects import StageEffects
from chatbot2k.tts.types import TtsLanguage
from chatbot2k.twitch_events.models import CheerEvent
from chatbot2k.twitch_events.models import FollowEvent
from chatbot2k.twitch_events.models import GiftSubsEvent
from chatbot2k.twitch_events.models import HypeTrainBeginEvent
from chatbot2k.twitch_events.models import HypeTrainEndEvent
from chatbot2k.twitch_events.models import HypeTrainProgressEvent
from chatbot2k.twitch_events.models import RaidEvent
from chatbot2k.twitch_events.models import ResubMessageEvent
from chatbot2k.twitch_events.models import StreamOfflineEvent
from chatbot2k.twitch_events.models import StreamOnlineEvent
from chatbot2k.twitch_events.models import SubscribeEvent
from chatbot2k.twitch_events.models import TwitchEvent
from chatbot2k.twitch_events.models import TwitchEventKind
from chatbot2k.twitch_events.models import TwitchUser

# The longest viewer name and message a fake event accepts (Twitch's limits: 25 characters, 500 for chat messages).
MAX_FAKE_USER_LENGTH: Final = 25
MAX_FAKE_MESSAGE_LENGTH: Final = 500
# The largest number a field accepts.
_MAX_NUMBER: Final = 10_000_000
# The user ID of fake viewers and of the broadcaster in fake events.
FAKE_USER_ID: Final = "fake"

# Only one fake event at a time: synthesizing texts costs CPU, which the texts read out on stream need.
_running: Final = asyncio.Lock()


@final
class FakeEventMode(StrEnum):
    # Nothing happens on stream or in the chat; the effects are listed.
    PREVIEW = "preview"
    # Chat messages and texts read out happen for real.
    ON_STREAM = "on_stream"


@final
class FieldInput(StrEnum):
    TEXT = "text"
    TEXTAREA = "textarea"
    NUMBER = "number"
    CHECKBOX = "checkbox"
    CHOICE = "choice"


@final
@dataclass(frozen=True)
class FakeEventField:
    """A field the broadcaster fills in for a fake event. `name` is the field's name in event scripts
    (`'event_field'(name)`, see `EVENT_FIELDS`)."""

    name: str
    label: str
    input: FieldInput
    # As the form sends it: "on" checks a checkbox, "" leaves it unchecked.
    default: str
    help: Optional[str] = None
    choices: tuple[tuple[str, str], ...] = ()
    minimum: int = 0
    # An empty number field means `None` (e.g. a streak the viewer doesn't share).
    optional: bool = False


@final
class FakeEventError(Exception):
    """The entered fields can't make an event. `errors` are the messages, one per problem."""

    def __init__(self, errors: list[str]) -> None:
        super().__init__(" ".join(errors))
        self.errors: Final = errors


@final
class FakeEventBusyError(Exception):
    pass


_TIERS: Final = (("1", "Tier 1"), ("2", "Tier 2"), ("3", "Tier 3"))
_TRAIN_TYPES: Final = (("regular", "Regular"), ("golden_kappa", "Golden Kappa"), ("treasure", "Treasure"))
_STREAM_TYPES: Final = (
    ("live", "Live"),
    ("playlist", "Playlist"),
    ("watch_party", "Watch party"),
    ("premiere", "Premiere"),
    ("rerun", "Rerun"),
)

_USER: Final = FakeEventField("user", "Viewer", FieldInput.TEXT, "TestViewer")
_ANONYMOUS: Final = FakeEventField(
    "is_anonymous", "Anonymous", FieldInput.CHECKBOX, "", help="'event_user'() is empty then."
)
_TIER: Final = FakeEventField("tier", "Tier", FieldInput.CHOICE, "1", choices=_TIERS)
_MESSAGE: Final = FakeEventField(
    "message",
    "Viewer's text",
    FieldInput.TEXTAREA,
    "",
    help="'tts_say' checks it against the blocked terms, like a real one.",
)
_LEVEL: Final = FakeEventField("level", "Level", FieldInput.NUMBER, "2", minimum=1)
_POINTS: Final = FakeEventField("points", "Points in total", FieldInput.NUMBER, "1500")
_PROGRESS: Final = FakeEventField("progress", "Points at this level", FieldInput.NUMBER, "300")
_GOAL: Final = FakeEventField("goal", "Points for the next level", FieldInput.NUMBER, "1800", minimum=1)
_TRAIN_TYPE: Final = FakeEventField(
    "train_type", "Kind of hype train", FieldInput.CHOICE, "regular", choices=_TRAIN_TYPES
)
_SHARED: Final = FakeEventField("is_shared_train", "Shared with other channels", FieldInput.CHECKBOX, "")

# The fields of each kind of event, in the order the editor shows them. The other fields of an event (e.g. the
# timestamps) get sensible values: now, or a few minutes from now.
FAKE_EVENT_FIELDS: Final[Mapping[TwitchEventKind, tuple[FakeEventField, ...]]] = {
    TwitchEventKind.FOLLOW: (_USER,),
    TwitchEventKind.SUBSCRIBE: (
        _USER,
        _TIER,
        FakeEventField("is_gift", "Gifted", FieldInput.CHECKBOX, "", help="Someone gifted the sub to the viewer."),
    ),
    TwitchEventKind.RESUB_MESSAGE: (
        _USER,
        _TIER,
        FakeEventField("months", "Months in total", FieldInput.NUMBER, "12", minimum=1),
        FakeEventField(
            "streak_months",
            "Months in a row",
            FieldInput.NUMBER,
            "12",
            optional=True,
            help="Leave empty if the viewer doesn't share it.",
        ),
        FakeEventField("duration_months", "Months paid for at once", FieldInput.NUMBER, "1", minimum=1),
        FakeEventField(
            "message",
            "Viewer's text",
            FieldInput.TEXTAREA,
            "Love the stream!",
            help=_MESSAGE.help,
        ),
    ),
    TwitchEventKind.GIFT_SUBS: (
        _USER,
        _ANONYMOUS,
        _TIER,
        FakeEventField("gift_count", "Gifted subs", FieldInput.NUMBER, "5", minimum=1),
        FakeEventField(
            "cumulative_gift_count",
            "Gifted in the channel so far",
            FieldInput.NUMBER,
            "",
            optional=True,
            help="Leave empty if the viewer doesn't share it.",
        ),
    ),
    TwitchEventKind.CHEER: (
        _USER,
        _ANONYMOUS,
        FakeEventField("bits", "Bits", FieldInput.NUMBER, "100", minimum=1),
        FakeEventField("message", "Viewer's text", FieldInput.TEXTAREA, "Cheer100 Great stream!", help=_MESSAGE.help),
    ),
    TwitchEventKind.RAID: (
        FakeEventField("user", "Raiding channel", FieldInput.TEXT, "TestRaider"),
        FakeEventField("viewers", "Raiders", FieldInput.NUMBER, "25", minimum=1),
    ),
    TwitchEventKind.HYPE_TRAIN_BEGIN: (
        FakeEventField("level", "Level", FieldInput.NUMBER, "1", minimum=1),
        FakeEventField("points", "Points in total", FieldInput.NUMBER, "300"),
        FakeEventField("progress", "Points at this level", FieldInput.NUMBER, "300"),
        FakeEventField("goal", "Points for the next level", FieldInput.NUMBER, "1600", minimum=1),
        FakeEventField("all_time_high_level", "Highest level ever", FieldInput.NUMBER, "3", minimum=1),
        FakeEventField("all_time_high_points", "Most points ever", FieldInput.NUMBER, "5000"),
        _TRAIN_TYPE,
        _SHARED,
    ),
    TwitchEventKind.HYPE_TRAIN_PROGRESS: (_LEVEL, _POINTS, _PROGRESS, _GOAL, _TRAIN_TYPE, _SHARED),
    TwitchEventKind.HYPE_TRAIN_END: (
        FakeEventField("level", "Level", FieldInput.NUMBER, "3", minimum=1),
        FakeEventField("points", "Points in total", FieldInput.NUMBER, "5000"),
        _TRAIN_TYPE,
        _SHARED,
    ),
    TwitchEventKind.STREAM_ONLINE: (
        FakeEventField("stream_type", "Kind of stream", FieldInput.CHOICE, "live", choices=_STREAM_TYPES),
    ),
    TwitchEventKind.STREAM_OFFLINE: (),
}


def fake_event_defaults(kind: TwitchEventKind) -> dict[str, str]:
    """The fields of a fake event of the kind as the editor shows them first."""
    return {field.name: field.default for field in FAKE_EVENT_FIELDS[kind]}


@final
class _Values:
    """Reads the entered fields of one kind of event, and collects the problems."""

    def __init__(self, kind: TwitchEventKind, values: Mapping[str, str]) -> None:
        self._fields: Final = {field.name: field for field in FAKE_EVENT_FIELDS[kind]}
        self._values: Final = values
        self.errors: Final[list[str]] = []

    def _field(self, name: str) -> FakeEventField:
        return self._fields[name]

    def text(self, name: str, *, max_length: int) -> str:
        field: Final = self._field(name)
        text: Final = self._values.get(name, "").replace("\r\n", "\n").strip()
        if len(text) > max_length:
            self.errors.append(f"{field.label}: use at most {max_length:,} characters.")
        return text

    def user(self, name: str = "user") -> TwitchUser:
        field: Final = self._field(name)
        display_name: Final = " ".join(self.text(name, max_length=MAX_FAKE_USER_LENGTH).split()) or field.default
        return TwitchUser(user_id=FAKE_USER_ID, login=display_name.lower(), display_name=display_name)

    def checkbox(self, name: str) -> bool:
        return bool(self._values.get(name))

    def choice(self, name: str) -> str:
        field: Final = self._field(name)
        value: Final = self._values.get(name, "") or field.default
        if value not in {choice for choice, _ in field.choices}:
            self.errors.append(f"{field.label}: choose one of the options.")
            return field.default
        return value

    def optional_number(self, name: str) -> Optional[int]:
        field: Final = self._field(name)
        # Not sent at all (unlike an emptied field): the default.
        text: Final = self._values.get(name, field.default).strip()
        if not text:
            if field.optional:
                return None
            self.errors.append(f"{field.label}: enter a number.")
            return field.minimum
        try:
            number: Final = int(text)
        except ValueError:
            self.errors.append(f"{field.label}: enter a whole number.")
            return field.minimum
        if not field.minimum <= number <= _MAX_NUMBER:
            self.errors.append(f"{field.label}: enter a number from {field.minimum:,} to {_MAX_NUMBER:,}.")
            return field.minimum
        return number

    def number(self, name: str) -> int:
        number: Final = self.optional_number(name)
        return self._field(name).minimum if number is None else number


def make_fake_event(
    kind: TwitchEventKind,
    values: Mapping[str, str],
    *,
    broadcaster_login: str,
    now: Optional[datetime] = None,
) -> TwitchEvent:
    """A fake event of the kind with the entered fields (`FAKE_EVENT_FIELDS`, as the form sends them; missing fields
    are empty, unchecked or the default choice). Its message ID starts with "fake-". Raises `FakeEventError`."""
    at: Final = now or datetime.now(UTC)
    read: Final = _Values(kind, values)
    message_id: Final = f"fake-{uuid4()}"
    broadcaster: Final = TwitchUser(
        user_id=FAKE_USER_ID, login=broadcaster_login.lower(), display_name=broadcaster_login
    )
    event: TwitchEvent
    match kind:
        case TwitchEventKind.FOLLOW:
            event = FollowEvent(
                message_id=message_id, timestamp=at, broadcaster=broadcaster, user=read.user(), followed_at=at
            )
        case TwitchEventKind.SUBSCRIBE:
            event = SubscribeEvent(
                message_id=message_id,
                timestamp=at,
                broadcaster=broadcaster,
                user=read.user(),
                tier=int(read.choice("tier")),
                is_gift=read.checkbox("is_gift"),
            )
        case TwitchEventKind.RESUB_MESSAGE:
            event = ResubMessageEvent(
                message_id=message_id,
                timestamp=at,
                broadcaster=broadcaster,
                user=read.user(),
                tier=int(read.choice("tier")),
                message=read.text("message", max_length=MAX_FAKE_MESSAGE_LENGTH),
                cumulative_months=read.number("months"),
                streak_months=read.optional_number("streak_months"),
                duration_months=read.number("duration_months"),
            )
        case TwitchEventKind.GIFT_SUBS:
            is_anonymous = read.checkbox("is_anonymous")
            user = read.user()
            event = GiftSubsEvent(
                message_id=message_id,
                timestamp=at,
                broadcaster=broadcaster,
                user=None if is_anonymous else user,
                total=read.number("gift_count"),
                tier=int(read.choice("tier")),
                is_anonymous=is_anonymous,
                cumulative_total=None if is_anonymous else read.optional_number("cumulative_gift_count"),
            )
        case TwitchEventKind.CHEER:
            is_anonymous = read.checkbox("is_anonymous")
            user = read.user()
            event = CheerEvent(
                message_id=message_id,
                timestamp=at,
                broadcaster=broadcaster,
                user=None if is_anonymous else user,
                bits=read.number("bits"),
                message=read.text("message", max_length=MAX_FAKE_MESSAGE_LENGTH),
                is_anonymous=is_anonymous,
            )
        case TwitchEventKind.RAID:
            event = RaidEvent(
                message_id=message_id,
                timestamp=at,
                broadcaster=broadcaster,
                user=read.user(),
                viewers=read.number("viewers"),
            )
        case TwitchEventKind.HYPE_TRAIN_BEGIN:
            event = HypeTrainBeginEvent(
                message_id=message_id,
                timestamp=at,
                broadcaster=broadcaster,
                hype_train_id=f"fake-{uuid4()}",
                level=read.number("level"),
                total=read.number("points"),
                top_contributions=(),
                started_at=at,
                train_type=read.choice("train_type"),
                is_shared_train=read.checkbox("is_shared_train"),
                progress=read.number("progress"),
                goal=read.number("goal"),
                expires_at=at + timedelta(minutes=5),
                all_time_high_level=read.number("all_time_high_level"),
                all_time_high_total=read.number("all_time_high_points"),
            )
        case TwitchEventKind.HYPE_TRAIN_PROGRESS:
            event = HypeTrainProgressEvent(
                message_id=message_id,
                timestamp=at,
                broadcaster=broadcaster,
                hype_train_id=f"fake-{uuid4()}",
                level=read.number("level"),
                total=read.number("points"),
                top_contributions=(),
                started_at=at - timedelta(minutes=3),
                train_type=read.choice("train_type"),
                is_shared_train=read.checkbox("is_shared_train"),
                progress=read.number("progress"),
                goal=read.number("goal"),
                expires_at=at + timedelta(minutes=5),
            )
        case TwitchEventKind.HYPE_TRAIN_END:
            event = HypeTrainEndEvent(
                message_id=message_id,
                timestamp=at,
                broadcaster=broadcaster,
                hype_train_id=f"fake-{uuid4()}",
                level=read.number("level"),
                total=read.number("points"),
                top_contributions=(),
                started_at=at - timedelta(minutes=10),
                train_type=read.choice("train_type"),
                is_shared_train=read.checkbox("is_shared_train"),
                ended_at=at,
                cooldown_ends_at=at + timedelta(hours=1),
            )
        case TwitchEventKind.STREAM_ONLINE:
            event = StreamOnlineEvent(
                message_id=message_id,
                timestamp=at,
                broadcaster=broadcaster,
                stream_id=f"fake-{uuid4()}",
                stream_type=read.choice("stream_type"),
                started_at=at,
            )
        case TwitchEventKind.STREAM_OFFLINE:
            event = StreamOfflineEvent(message_id=message_id, timestamp=at, broadcaster=broadcaster)
    if read.errors:
        raise FakeEventError(read.errors)
    return event


@final
class RecordingEffects(Effects):
    """Executes the effects with `effects` (e.g. `LiveEffects`) and records them, to list what happened on stream."""

    def __init__(self, effects: Effects) -> None:
        self._effects: Final = effects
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
        return await self._effects.request_review(text)


async def run_fake_event(
    app_state: AppState,
    *,
    compiled: CompiledScript,
    stores: Sequence[ScriptStoreData],
    event: TwitchEvent,
    live_effects: Optional[Effects] = None,
) -> list[TimelineEntry]:
    """Runs the compiled event script for the fake event and returns what happened. `stores` are the values of the
    script's own stores to start from; they don't change. With `live_effects`, the effects happen for real (on
    stream); without, it is a preview. Raises `FakeEventBusyError` if another fake event is running."""
    if _running.locked():
        raise FakeEventBusyError("Another test is running. Try again in a moment.")
    async with _running:
        return await _run(app_state, compiled=compiled, stores=stores, event=event, live_effects=live_effects)


async def _run(
    app_state: AppState,
    *,
    compiled: CompiledScript,
    stores: Sequence[ScriptStoreData],
    event: TwitchEvent,
    live_effects: Optional[Effects],
) -> list[TimelineEntry]:
    record: Final = record_of_event(event)
    on_stream: Final = live_effects is not None
    timeline: Final = [
        TimelineEntry(
            EntryKind.EVENT,
            describe(record),
            text=record.user_message or None,
            detail="A fake event, on stream: chat messages are sent, Discord messages are posted and texts are read "
            + "out for real."
            if on_stream
            else "A fake event: nothing happens on stream or in the chat.",
        )
    ]
    effects: Final = (
        RecordingEffects(live_effects) if live_effects is not None else PreviewEffects(tts_player=app_state.tts_player)
    )
    persistent_store: Final = PreviewPersistentStore(StartingStores(compiled, stores, app_state))
    result: Final = await run_event_script(
        compiled.script,
        event=event,
        effects=effects,
        persistent_store=persistent_store,
        call_script=make_script_caller(app_state),
        app_state=app_state,
        timeout_seconds=script_timeout_seconds(app_state.database),
        max_waiting_seconds=FAKE_REDEEM_MAX_WAITING_SECONDS,
        max_steps=script_max_steps(app_state.database),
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
                        before=None if before is None else before.to_string(),
                        after=after.to_string(),
                    )
                    for key, (before, after) in changes.items()
                ),
            )
        )
    if result.output:
        timeline.append(
            TimelineEntry(
                EntryKind.OUTPUT,
                "The script prints",
                text=result.output,
                detail="Not sent to the chat. For real events, the Event Log shows it.",
            )
        )
    if result.error is not None:
        where: Final = "" if result.error_line is None else f" (line {result.error_line})"
        timeline.append(
            TimelineEntry(EntryKind.ERROR, f"The script failed{where}", text=result.error, tone=Tone.DANGER)
        )
    else:
        timeline.append(TimelineEntry(EntryKind.FINISHED, "The script finished", tone=Tone.SUCCESS))
    return timeline


def live_effect_entry(effect: RecordedEffect) -> TimelineEntry:
    """How an effect that happened for real shows up in the timeline."""
    match effect:
        case ChatMessageEffect(text=text):
            return TimelineEntry(EntryKind.CHAT_MESSAGE, "The script sent a chat message", text=text)
        case DiscordMessageEffect():
            return discord_entry(effect, on_stream=True)
        case TtsEffect(text=text, outcome=outcome, reason=None):
            returned: Final = f"'tts_say' returned '{outcome.value}'."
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
        case OverlayShowEffect(handle=handle, template=template, text=text):
            return TimelineEntry(
                EntryKind.OVERLAY,
                f"Shown on the overlay: the template '{template}'",
                text=text or None,
                detail=f"Handle: {handle}.",
            )
        case OverlayWaitEffect(handle=handle, seconds=seconds):
            return TimelineEntry(EntryKind.OVERLAY, f"The script waited {seconds:.1f} s for {handle}")
        case SoundEffect(asset=asset):
            return TimelineEntry(EntryKind.SOUND, f"Played on the overlay: the sound '{asset}'")
        case _:
            # Texts with (maybe) a blocked term, which aren't read out in either mode; elements that leave.
            return effect_entry(effect)
