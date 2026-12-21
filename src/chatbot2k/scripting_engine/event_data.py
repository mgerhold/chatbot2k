"""The data of a Twitch event as event scripts see it (#340): `'event_type'()`, `'event_user'()` and
`'event_field'(name)`.

The language has no records yet (#332). Once it has, `event()` returns one built-in record type `TwitchEvent` with the
fields below (decided in #327), so the names are chosen for that record already: every event has every field, and the
fields that don't apply to its kind hold empty values (`''`, `0`, `false`). Until then, `'event_field'` returns them as
text, like every built-in function does: numbers as whole numbers (`$'event_field'('months')` turns them into numbers),
and `true`/`false` for yes/no fields.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.moderation.cleaning import clean_text
from chatbot2k.twitch_events.cheermotes import DEFAULT_CHEERMOTE_PREFIXES
from chatbot2k.twitch_events.cheermotes import strip_cheermotes
from chatbot2k.twitch_events.models import CheerEvent
from chatbot2k.twitch_events.models import FollowEvent
from chatbot2k.twitch_events.models import GiftSubsEvent
from chatbot2k.twitch_events.models import HypeTrainBeginEvent
from chatbot2k.twitch_events.models import HypeTrainEndEvent
from chatbot2k.twitch_events.models import HypeTrainEvent
from chatbot2k.twitch_events.models import HypeTrainProgressEvent
from chatbot2k.twitch_events.models import RaidEvent
from chatbot2k.twitch_events.models import ResubMessageEvent
from chatbot2k.twitch_events.models import StreamOfflineEvent
from chatbot2k.twitch_events.models import StreamOnlineEvent
from chatbot2k.twitch_events.models import SubscribeEvent
from chatbot2k.twitch_events.models import TwitchEvent
from chatbot2k.twitch_events.models import TwitchEventKind

type EventFieldValue = str | int | bool


@final
@dataclass(frozen=True)
class EventField:
    """A field of every event: its empty value (which also gives its type), the kinds of events that fill it, and what
    it means (for the documentation)."""

    empty: EventFieldValue
    kinds: frozenset[TwitchEventKind]
    description: str


_ALL: Final = frozenset(TwitchEventKind)
_SUBS: Final = frozenset({TwitchEventKind.SUBSCRIBE, TwitchEventKind.RESUB_MESSAGE, TwitchEventKind.GIFT_SUBS})
_HYPE_TRAINS: Final = frozenset(
    {TwitchEventKind.HYPE_TRAIN_BEGIN, TwitchEventKind.HYPE_TRAIN_PROGRESS, TwitchEventKind.HYPE_TRAIN_END}
)
_WITH_USER: Final = frozenset(
    {
        TwitchEventKind.FOLLOW,
        TwitchEventKind.SUBSCRIBE,
        TwitchEventKind.RESUB_MESSAGE,
        TwitchEventKind.GIFT_SUBS,
        TwitchEventKind.CHEER,
        TwitchEventKind.RAID,
    }
)


def _kinds(*kinds: TwitchEventKind) -> frozenset[TwitchEventKind]:
    return frozenset(kinds)


# Every field, in the order the documentation lists them.
EVENT_FIELDS: Final[dict[str, EventField]] = {
    "kind": EventField("", _ALL, "The kind of event, e.g. 'follow' (the same as 'event_type'())"),
    "timestamp": EventField(0, _ALL, "When Twitch sent the event (Unix timestamp, like 'timestamp'())"),
    "user": EventField(
        "", _WITH_USER, "The viewer's display name (the raiding broadcaster for raids; empty if anonymous)"
    ),
    "user_login": EventField("", _WITH_USER, "The viewer's login (lowercase)"),
    "user_id": EventField("", _WITH_USER, "The viewer's Twitch user ID"),
    "is_anonymous": EventField(
        False, _kinds(TwitchEventKind.GIFT_SUBS, TwitchEventKind.CHEER), "Whether the gift or cheer is anonymous"
    ),
    "amount": EventField(
        0,
        _kinds(TwitchEventKind.RESUB_MESSAGE, TwitchEventKind.GIFT_SUBS, TwitchEventKind.CHEER, TwitchEventKind.RAID),
        "The event's main number: months (resubs), gifted subs, bits or raiders",
    ),
    "tier": EventField(0, _SUBS, "The sub tier: 1, 2 or 3 (Prime subs are tier 1)"),
    "is_gift": EventField(False, _kinds(TwitchEventKind.SUBSCRIBE), "Whether the sub was gifted"),
    "message": EventField(
        "",
        _kinds(TwitchEventKind.RESUB_MESSAGE, TwitchEventKind.CHEER),
        "The viewer's text, without links and noise, and without the cheermotes of cheers (e.g. 'Cheer100'); may be "
        + "empty",
    ),
    "message_raw": EventField(
        "", _kinds(TwitchEventKind.RESUB_MESSAGE, TwitchEventKind.CHEER), "The viewer's text as they wrote it"
    ),
    "months": EventField(0, _kinds(TwitchEventKind.RESUB_MESSAGE), "Months subscribed in total"),
    "streak_months": EventField(
        0, _kinds(TwitchEventKind.RESUB_MESSAGE), "Months subscribed in a row (0 if the viewer doesn't share it)"
    ),
    "duration_months": EventField(
        0, _kinds(TwitchEventKind.RESUB_MESSAGE), "Months paid for at once (e.g. 3 for a 3-month sub)"
    ),
    "gift_count": EventField(0, _kinds(TwitchEventKind.GIFT_SUBS), "How many subs were gifted"),
    "cumulative_gift_count": EventField(
        0,
        _kinds(TwitchEventKind.GIFT_SUBS),
        "How many subs the viewer gifted in the channel so far (0 if anonymous or not shared)",
    ),
    "bits": EventField(0, _kinds(TwitchEventKind.CHEER), "The bits cheered"),
    "viewers": EventField(0, _kinds(TwitchEventKind.RAID), "The raiders"),
    "level": EventField(0, _HYPE_TRAINS, "The hype train's level"),
    "points": EventField(0, _HYPE_TRAINS, "The hype train's points in total"),
    "progress": EventField(
        0,
        _kinds(TwitchEventKind.HYPE_TRAIN_BEGIN, TwitchEventKind.HYPE_TRAIN_PROGRESS),
        "The points at the current level",
    ),
    "goal": EventField(
        0,
        _kinds(TwitchEventKind.HYPE_TRAIN_BEGIN, TwitchEventKind.HYPE_TRAIN_PROGRESS),
        "The points needed for the next level",
    ),
    "all_time_high_level": EventField(
        0, _kinds(TwitchEventKind.HYPE_TRAIN_BEGIN), "The highest level a hype train of the channel ever reached"
    ),
    "all_time_high_points": EventField(
        0, _kinds(TwitchEventKind.HYPE_TRAIN_BEGIN), "The most points a hype train of the channel ever had"
    ),
    "train_type": EventField("", _HYPE_TRAINS, "'regular', 'golden_kappa' or 'treasure'"),
    "is_shared_train": EventField(False, _HYPE_TRAINS, "Whether the hype train is shared with other channels"),
    "started_at": EventField(
        0,
        _HYPE_TRAINS | _kinds(TwitchEventKind.STREAM_ONLINE),
        "When the hype train or the stream started (Unix timestamp)",
    ),
    "expires_at": EventField(
        0,
        _kinds(TwitchEventKind.HYPE_TRAIN_BEGIN, TwitchEventKind.HYPE_TRAIN_PROGRESS),
        "When the hype train ends unless it gets more points (Unix timestamp)",
    ),
    "ended_at": EventField(0, _kinds(TwitchEventKind.HYPE_TRAIN_END), "When the hype train ended (Unix timestamp)"),
    "cooldown_ends_at": EventField(
        0, _kinds(TwitchEventKind.HYPE_TRAIN_END), "When the next hype train can start (Unix timestamp)"
    ),
    "stream_type": EventField(
        "",
        _kinds(TwitchEventKind.STREAM_ONLINE),
        "'live', 'playlist', 'watch_party', 'premiere' or 'rerun'",
    ),
}


def _unix(timestamp: datetime) -> int:
    return int(timestamp.timestamp())


def _message_fields(message: str, *, cheermote_prefixes: Optional[frozenset[str]] = None) -> dict[str, EventFieldValue]:
    # Like a reward's text with the default settings: links and noise (long runs of digits or symbols) are removed.
    # 'tts_say' checks every text against the blocked terms anyway, whatever the script makes of it. For cheers, the
    # cheermotes ("Cheer100") are removed as well, so TTS doesn't read them out.
    cleaned: Final = message if cheermote_prefixes is None else strip_cheermotes(message, cheermote_prefixes)
    return {"message": clean_text(cleaned), "message_raw": message}


def _hype_train_fields(event: HypeTrainEvent) -> dict[str, EventFieldValue]:
    return {
        "level": event.level,
        "points": event.total,
        "train_type": event.train_type,
        "is_shared_train": event.is_shared_train,
        "started_at": _unix(event.started_at),
    }


def _kind_fields(event: TwitchEvent, cheermote_prefixes: frozenset[str]) -> dict[str, EventFieldValue]:
    """The fields that only some kinds of events have."""
    match event:
        case SubscribeEvent():
            return {"tier": event.tier, "is_gift": event.is_gift}
        case ResubMessageEvent():
            return {
                "tier": event.tier,
                **_message_fields(event.message),
                "months": event.cumulative_months,
                "amount": event.cumulative_months,
                "streak_months": event.streak_months or 0,
                "duration_months": event.duration_months,
            }
        case GiftSubsEvent():
            return {
                "tier": event.tier,
                "is_anonymous": event.is_anonymous,
                "gift_count": event.total,
                "amount": event.total,
                "cumulative_gift_count": event.cumulative_total or 0,
            }
        case CheerEvent():
            return {
                "is_anonymous": event.is_anonymous,
                **_message_fields(event.message, cheermote_prefixes=cheermote_prefixes),
                "bits": event.bits,
                "amount": event.bits,
            }
        case RaidEvent():
            return {"viewers": event.viewers, "amount": event.viewers}
        case HypeTrainBeginEvent():
            return {
                **_hype_train_fields(event),
                "progress": event.progress,
                "goal": event.goal,
                "expires_at": _unix(event.expires_at),
                "all_time_high_level": event.all_time_high_level,
                "all_time_high_points": event.all_time_high_total,
            }
        case HypeTrainProgressEvent():
            return {
                **_hype_train_fields(event),
                "progress": event.progress,
                "goal": event.goal,
                "expires_at": _unix(event.expires_at),
            }
        case HypeTrainEndEvent():
            return {
                **_hype_train_fields(event),
                "ended_at": _unix(event.ended_at),
                "cooldown_ends_at": _unix(event.cooldown_ends_at),
            }
        case StreamOnlineEvent():
            return {"stream_type": event.stream_type, "started_at": _unix(event.started_at)}
        case FollowEvent() | StreamOfflineEvent():
            return {}
        case _:
            return {}


def event_fields(
    event: TwitchEvent, *, cheermote_prefixes: frozenset[str] = DEFAULT_CHEERMOTE_PREFIXES
) -> dict[str, EventFieldValue]:
    """Every field of `EVENT_FIELDS` for the event, with the empty value where the field doesn't apply.
    `cheermote_prefixes` are the cheermotes removed from the `message` of cheers (see `CheermotePrefixes`)."""
    user: Final = event.user
    values: Final[dict[str, EventFieldValue]] = {name: field.empty for name, field in EVENT_FIELDS.items()}
    values.update(
        {
            "kind": event.kind.value,
            "timestamp": _unix(event.timestamp),
            "user": "" if user is None else user.display_name,
            "user_login": "" if user is None else user.login,
            "user_id": "" if user is None else user.user_id,
        }
    )
    kind_fields: Final = _kind_fields(event, cheermote_prefixes)
    unknown: Final = kind_fields.keys() - EVENT_FIELDS.keys()
    if unknown:
        raise AssertionError(f"Fields missing from EVENT_FIELDS: {sorted(unknown)}")
    values.update(kind_fields)
    return values


def format_field(value: EventFieldValue) -> str:
    """A field's value as built-in functions return it: text as it is, numbers as whole numbers, `true`/`false`."""
    match value:
        case bool():
            return "true" if value else "false"
        case int():
            return str(value)
        case str():
            return value


@final
class EventContext:
    """The event an event script runs for (also for the scripts it calls)."""

    def __init__(self, event: TwitchEvent, *, cheermote_prefixes: frozenset[str] = DEFAULT_CHEERMOTE_PREFIXES) -> None:
        self.event: Final = event
        self.fields: Final = event_fields(event, cheermote_prefixes=cheermote_prefixes)
