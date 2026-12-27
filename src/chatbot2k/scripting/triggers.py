"""`Trigger` values and their payloads (spec §5.2, §5.3): what the engine passes to `main`'s `Trigger` parameter.

A script's `Trigger` enum has one variant per enabled trigger kind (`catalogue.triggers.trigger_enum`); a value is
built with that very enum (the compiled `match` tells variants apart by it). Each variant carries one payload record:

- `CommandCall` from a chat command (`command_call_value`), `ChatMessage` from a chat message (`chat_message_value`
  of `builtins.chat`), `Redemption` from a channel point redemption (`redemption_value`), `ScriptCall` for a called run
  (`script_call_value`), and one record per Twitch event kind (`event_value`, from the dispatcher's models of
  `twitch_events.models`). `Daemon` has none.

`User` values: from a chat message (`builtins.users.sender_value`: the level from the chat's badges and roles, VIPs
included), from a Twitch identity of an event or a redemption (`twitch_user_value`: the broadcaster is recognised,
everyone else is `Level::Regular`, since events don't carry badges).
"""

from collections.abc import Mapping
from datetime import datetime
from typing import Final
from typing import Optional

from chatbot2k.moderation.cleaning import clean_text
from chatbot2k.script_runs.redemptions import Redemption
from chatbot2k.scripting.builtins.host import Platform
from chatbot2k.scripting.builtins.parse import variant_named
from chatbot2k.scripting.builtins.users import user_value
from chatbot2k.scripting.catalogue.records import BUILTIN_ENUMS
from chatbot2k.scripting.catalogue.records import BUILTIN_RECORDS
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.runtime.values import EnumValue
from chatbot2k.scripting.runtime.values import RecordValue
from chatbot2k.scripting.runtime.values import Timestamp
from chatbot2k.scripting.runtime.values import UserValue
from chatbot2k.scripting.runtime.values import optional_value
from chatbot2k.scripting.runtime.values import record_class
from chatbot2k.scripting.runtime.values import variant_value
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
from chatbot2k.twitch_events.models import TwitchUser


def trigger_value(trigger: EnumType, kind: TriggerKind, payload: Optional[RecordValue] = None) -> EnumValue:
    """The value of the script's `Trigger` enum for a run started by `kind` (`payload`: its record; none for
    `Daemon`). Raises `ValueError` if the script has no trigger of that kind."""
    if trigger.variant(kind.variant_name) is None:
        raise ValueError(f"the script has no trigger of the kind `{kind.value}`")
    if (payload is None) != (kind.payload is None):
        raise ValueError(f"a `{kind.variant_name}` trigger {'carries' if kind.payload else 'has no'} payload")
    return variant_value(trigger, kind.variant_name, () if payload is None else (payload,))


def record_value(record: str, **fields: object) -> RecordValue:
    """A value of the built-in record `record`, by field name (every field must be given)."""
    type_: Final = BUILTIN_RECORDS[record]
    names: Final = [field.name for field in type_.fields]
    if set(names) != fields.keys():
        raise ValueError(f"`{record}` has the fields {names}, not {sorted(fields)}")
    return record_class(type_)(tuple(fields[name] for name in names))


def timestamp(time: datetime) -> Timestamp:
    return Timestamp(round(time.timestamp() * 1000))


def twitch_user_value(user: TwitchUser, *, is_broadcaster: bool = False) -> UserValue:
    """The `User` of a Twitch identity of an event or a redemption: `Level::Broadcaster` for the broadcaster,
    otherwise `Level::Regular` (events and redemptions carry no badges)."""
    level: Final = "Broadcaster" if is_broadcaster else "Regular"
    return user_value(Platform.TWITCH, user.user_id, user.login, user.display_name, level)


# --- Payloads of the non-event trigger kinds ---


def command_call_value(*, name: str, user: UserValue, text: str, arguments: str, time_ms: int) -> RecordValue:
    """`CommandCall`: `name` without `!` (lowercased here), `text` the whole message, `arguments` the text after the
    command name as sent."""
    return record_value(
        "CommandCall",
        name=name.removeprefix("!").lower(),
        user=user,
        text=text,
        arguments=arguments,
        time=Timestamp(time_ms),
    )


def script_call_value(*, script: str, caller: Optional[UserValue]) -> RecordValue:
    """`ScriptCall`: the calling script's name and the caller of its run tree."""
    return record_value("ScriptCall", script=script, caller=optional_value(caller))


def redemption_value(redemption: Redemption, *, redeemed_at: datetime, broadcaster_login: str) -> RecordValue:
    """`Redemption`: `input` is the text cleaned as the reward's settings say, `input_raw` as entered.
    `broadcaster_login` is the channel's login, to recognise the broadcaster."""
    user: Final = TwitchUser(
        user_id=redemption.user_id, login=redemption.user_login, display_name=redemption.user_display_name
    )
    return record_value(
        "Redemption",
        user=twitch_user_value(user, is_broadcaster=user.login.lower() == broadcaster_login.lower()),
        reward=redemption.reward_title,
        cost=redemption.cost,
        input=redemption.user_input,
        input_raw=redemption.user_input_raw or redemption.user_input,
        time=timestamp(redeemed_at),
    )


# --- Event records (§5.3, from `event_data.py`'s fields) ---

_HYPE_TRAIN_TYPES: Final = BUILTIN_ENUMS["HypeTrainType"]
_STREAM_TYPES: Final = BUILTIN_ENUMS["StreamType"]


def _enum_of(enum: EnumType, text: str, default: str) -> EnumValue:
    """Twitch's snake_case value as a variant (`golden_kappa` → `GoldenKappa`); an unknown one gives `default`."""
    found: Final = variant_named(enum, text)
    return found if found is not None else variant_value(enum, default)


def _message(message: str, cheermote_prefixes: Optional[frozenset[str]] = None) -> dict[str, object]:
    # Like `event_data.py`: links and noise removed, and the cheermotes of cheers ("Cheer100").
    cleaned: Final = message if cheermote_prefixes is None else strip_cheermotes(message, cheermote_prefixes)
    return {"message": clean_text(cleaned), "message_raw": message}


def _hype_train(event: HypeTrainEvent) -> dict[str, object]:
    return {
        "level": event.level,
        "points": event.total,
        "train_type": _enum_of(_HYPE_TRAIN_TYPES, event.train_type, "Regular"),
        "is_shared_train": event.is_shared_train,
        "started_at": timestamp(event.started_at),
    }


def _event_fields(event: TwitchEvent, user: object, cheermote_prefixes: frozenset[str]) -> Mapping[str, object]:
    """The fields of the event's record, without `time`."""
    match event:
        case FollowEvent():
            return {"user": user}
        case SubscribeEvent():
            return {"user": user, "tier": event.tier, "is_gift": event.is_gift}
        case ResubMessageEvent():
            return {
                "user": user,
                "tier": event.tier,
                **_message(event.message),
                "months": event.cumulative_months,
                "streak_months": optional_value(event.streak_months),
                "duration_months": event.duration_months,
            }
        case GiftSubsEvent():
            return {
                "user": optional_value(user),
                "tier": event.tier,
                "gift_count": event.total,
                "cumulative_gift_count": optional_value(event.cumulative_total),
                "recipients": (),  # Planned with #341.
            }
        case CheerEvent():
            return {"user": optional_value(user), "bits": event.bits, **_message(event.message, cheermote_prefixes)}
        case RaidEvent():
            return {"user": user, "viewers": event.viewers}
        case HypeTrainBeginEvent():
            return {
                **_hype_train(event),
                "progress": event.progress,
                "goal": event.goal,
                "expires_at": timestamp(event.expires_at),
                "all_time_high_level": event.all_time_high_level,
                "all_time_high_points": event.all_time_high_total,
            }
        case HypeTrainProgressEvent():
            return {
                **_hype_train(event),
                "progress": event.progress,
                "goal": event.goal,
                "expires_at": timestamp(event.expires_at),
            }
        case HypeTrainEndEvent():
            return {
                **_hype_train(event),
                "ended_at": timestamp(event.ended_at),
                "cooldown_ends_at": timestamp(event.cooldown_ends_at),
            }
        case StreamOnlineEvent():
            return {
                "stream_type": _enum_of(_STREAM_TYPES, event.stream_type, "Live"),
                "started_at": timestamp(event.started_at),
            }
        case StreamOfflineEvent():
            return {}
        case _:
            raise ValueError(f"no record for the event kind `{event.kind.value}`")


def event_value(
    event: TwitchEvent, *, cheermote_prefixes: frozenset[str] = DEFAULT_CHEERMOTE_PREFIXES
) -> tuple[TriggerKind, RecordValue]:
    """The trigger kind of a Twitch event and its record (`FollowEvent`, …). `time` is when Twitch sent the event;
    `user` is `none` for anonymous gifts and cheers. `cheermote_prefixes` are removed from the `message` of cheers."""
    kind: Final = TriggerKind.for_event(event.kind)
    payload: Final = kind.payload
    if payload is None:
        raise AssertionError("every event kind has a record")
    user: Final = (
        None
        if event.user is None
        else twitch_user_value(event.user, is_broadcaster=event.user.user_id == event.broadcaster.user_id)
    )
    fields: Final = {**_event_fields(event, user, cheermote_prefixes), "time": timestamp(event.timestamp)}
    return kind, record_value(payload[1], **fields)
