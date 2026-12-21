"""Turns the `event` object of an EventSub notification into one of the event models.

The payloads are described in Twitch's EventSub reference (https://dev.twitch.tv/docs/eventsub/reference/). They are
parsed here rather than with twitchAPI's models, since twitchAPI (4.5.0) only knows the hype train events of version 1,
which Twitch replaced with version 2.
"""

import json
from collections.abc import Callable
from collections.abc import Mapping
from datetime import UTC
from datetime import datetime
from typing import Final
from typing import Optional
from typing import cast
from typing import final

from chatbot2k.twitch_events.models import CheerEvent
from chatbot2k.twitch_events.models import FollowEvent
from chatbot2k.twitch_events.models import GiftSubsEvent
from chatbot2k.twitch_events.models import HypeTrainBeginEvent
from chatbot2k.twitch_events.models import HypeTrainContribution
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


@final
class InvalidEventError(ValueError):
    """The notification isn't one of the supported events, or its payload lacks a field."""


@final
class _Payload:
    """Typed access to the fields of a payload. Raises `InvalidEventError` for missing or mistyped fields."""

    def __init__(self, data: Mapping[str, object]) -> None:
        self._data: Final = data

    def string(self, key: str) -> str:
        value: Final = self._data.get(key)
        if not isinstance(value, str):
            raise InvalidEventError(f"The field “{key}” is missing or not a string.")
        return value

    def optional_string(self, key: str) -> Optional[str]:
        return None if self._data.get(key) is None else self.string(key)

    def integer(self, key: str) -> int:
        value: Final = self._data.get(key)
        if not isinstance(value, int) or isinstance(value, bool):
            raise InvalidEventError(f"The field “{key}” is missing or not an integer.")
        return value

    def optional_integer(self, key: str) -> Optional[int]:
        return None if self._data.get(key) is None else self.integer(key)

    def boolean(self, key: str) -> bool:
        value: Final = self._data.get(key)
        if not isinstance(value, bool):
            raise InvalidEventError(f"The field “{key}” is missing or not a boolean.")
        return value

    def timestamp(self, key: str) -> datetime:
        try:
            return parse_timestamp(self.string(key))
        except ValueError as e:
            raise InvalidEventError(f"The field “{key}” is not a timestamp.") from e

    def object(self, key: str) -> "_Payload":
        value: Final = self._data.get(key)
        if not isinstance(value, Mapping):
            raise InvalidEventError(f"The field “{key}” is missing or not an object.")
        return _Payload(cast(Mapping[str, object], value))

    def objects(self, key: str) -> list["_Payload"]:
        value: Final = self._data.get(key)
        if value is None:
            return []
        if not isinstance(value, list):
            raise InvalidEventError(f"The field “{key}” is not a list.")
        items: Final = cast(list[object], value)
        if not all(isinstance(item, Mapping) for item in items):
            raise InvalidEventError(f"The field “{key}” is not a list of objects.")
        return [_Payload(cast(Mapping[str, object], item)) for item in items]

    def user(self, prefix: str = "") -> TwitchUser:
        """`user_id`, `user_login` and `user_name`, or with a prefix, e.g. `broadcaster_user_id` ("broadcaster_")."""
        return TwitchUser(
            user_id=self.string(f"{prefix}user_id"),
            login=self.string(f"{prefix}user_login"),
            display_name=self.string(f"{prefix}user_name"),
        )

    def optional_user(self, prefix: str = "") -> Optional[TwitchUser]:
        """`None` if the user ID is null (e.g. anonymous gifts and cheers)."""
        return None if self._data.get(f"{prefix}user_id") is None else self.user(prefix)

    def tier(self) -> int:
        tier: Final = self.string("tier")
        match tier:
            case "1000":
                return 1
            case "2000":
                return 2
            case "3000":
                return 3
            case _:
                raise InvalidEventError(f"Unknown sub tier “{tier}”.")


def parse_timestamp(value: str) -> datetime:
    """Twitch's RFC 3339 timestamps, e.g. `2023-07-15T17:16:03.17106713Z` (Python cuts the nanoseconds off)."""
    parsed: Final = datetime.fromisoformat(value)
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


@final
class _Common:
    """The fields every event gets, passed to the parsers of the event kinds."""

    def __init__(self, *, message_id: str, timestamp: datetime, payload: _Payload, raw_payload: str) -> None:
        self.message_id: Final = message_id
        self.timestamp: Final = timestamp
        self.payload: Final = payload
        self.raw_payload: Final = raw_payload

    @property
    def broadcaster(self) -> TwitchUser:
        return self.payload.user("broadcaster_")


def _follow(common: _Common) -> TwitchEvent:
    payload: Final = common.payload
    return FollowEvent(
        message_id=common.message_id,
        timestamp=common.timestamp,
        broadcaster=common.broadcaster,
        user=payload.user(),
        raw_payload=common.raw_payload,
        followed_at=payload.timestamp("followed_at"),
    )


def _subscribe(common: _Common) -> TwitchEvent:
    payload: Final = common.payload
    return SubscribeEvent(
        message_id=common.message_id,
        timestamp=common.timestamp,
        broadcaster=common.broadcaster,
        user=payload.user(),
        raw_payload=common.raw_payload,
        tier=payload.tier(),
        is_gift=payload.boolean("is_gift"),
    )


def _resub_message(common: _Common) -> TwitchEvent:
    payload: Final = common.payload
    return ResubMessageEvent(
        message_id=common.message_id,
        timestamp=common.timestamp,
        broadcaster=common.broadcaster,
        user=payload.user(),
        raw_payload=common.raw_payload,
        tier=payload.tier(),
        message=payload.object("message").optional_string("text") or "",
        cumulative_months=payload.integer("cumulative_months"),
        streak_months=payload.optional_integer("streak_months"),
        duration_months=payload.integer("duration_months"),
    )


def _gift_subs(common: _Common) -> TwitchEvent:
    payload: Final = common.payload
    is_anonymous: Final = payload.boolean("is_anonymous")
    return GiftSubsEvent(
        message_id=common.message_id,
        timestamp=common.timestamp,
        broadcaster=common.broadcaster,
        user=None if is_anonymous else payload.optional_user(),
        raw_payload=common.raw_payload,
        total=payload.integer("total"),
        tier=payload.tier(),
        is_anonymous=is_anonymous,
        cumulative_total=payload.optional_integer("cumulative_total"),
    )


def _cheer(common: _Common) -> TwitchEvent:
    payload: Final = common.payload
    is_anonymous: Final = payload.boolean("is_anonymous")
    return CheerEvent(
        message_id=common.message_id,
        timestamp=common.timestamp,
        broadcaster=common.broadcaster,
        user=None if is_anonymous else payload.optional_user(),
        raw_payload=common.raw_payload,
        bits=payload.integer("bits"),
        message=payload.optional_string("message") or "",
        is_anonymous=is_anonymous,
    )


def _raid(common: _Common) -> TwitchEvent:
    payload: Final = common.payload
    return RaidEvent(
        message_id=common.message_id,
        timestamp=common.timestamp,
        broadcaster=payload.user("to_broadcaster_"),
        user=payload.user("from_broadcaster_"),
        raw_payload=common.raw_payload,
        viewers=payload.integer("viewers"),
    )


def _contributions(payload: _Payload) -> tuple[HypeTrainContribution, ...]:
    return tuple(
        HypeTrainContribution(user=item.user(), type=item.string("type"), total=item.integer("total"))
        for item in payload.objects("top_contributions")
    )


def _hype_train_begin(common: _Common) -> TwitchEvent:
    payload: Final = common.payload
    return HypeTrainBeginEvent(
        message_id=common.message_id,
        timestamp=common.timestamp,
        broadcaster=common.broadcaster,
        raw_payload=common.raw_payload,
        hype_train_id=payload.string("id"),
        level=payload.integer("level"),
        total=payload.integer("total"),
        top_contributions=_contributions(payload),
        started_at=payload.timestamp("started_at"),
        train_type=payload.string("type"),
        is_shared_train=payload.boolean("is_shared_train"),
        progress=payload.integer("progress"),
        goal=payload.integer("goal"),
        expires_at=payload.timestamp("expires_at"),
        all_time_high_level=payload.integer("all_time_high_level"),
        all_time_high_total=payload.integer("all_time_high_total"),
    )


def _hype_train_progress(common: _Common) -> TwitchEvent:
    payload: Final = common.payload
    return HypeTrainProgressEvent(
        message_id=common.message_id,
        timestamp=common.timestamp,
        broadcaster=common.broadcaster,
        raw_payload=common.raw_payload,
        hype_train_id=payload.string("id"),
        level=payload.integer("level"),
        total=payload.integer("total"),
        top_contributions=_contributions(payload),
        started_at=payload.timestamp("started_at"),
        train_type=payload.string("type"),
        is_shared_train=payload.boolean("is_shared_train"),
        progress=payload.integer("progress"),
        goal=payload.integer("goal"),
        expires_at=payload.timestamp("expires_at"),
    )


def _hype_train_end(common: _Common) -> TwitchEvent:
    payload: Final = common.payload
    return HypeTrainEndEvent(
        message_id=common.message_id,
        timestamp=common.timestamp,
        broadcaster=common.broadcaster,
        raw_payload=common.raw_payload,
        hype_train_id=payload.string("id"),
        level=payload.integer("level"),
        total=payload.integer("total"),
        top_contributions=_contributions(payload),
        started_at=payload.timestamp("started_at"),
        train_type=payload.string("type"),
        is_shared_train=payload.boolean("is_shared_train"),
        ended_at=payload.timestamp("ended_at"),
        cooldown_ends_at=payload.timestamp("cooldown_ends_at"),
    )


def _stream_online(common: _Common) -> TwitchEvent:
    payload: Final = common.payload
    return StreamOnlineEvent(
        message_id=common.message_id,
        timestamp=common.timestamp,
        broadcaster=common.broadcaster,
        raw_payload=common.raw_payload,
        stream_id=payload.string("id"),
        stream_type=payload.string("type"),
        started_at=payload.timestamp("started_at"),
    )


def _stream_offline(common: _Common) -> TwitchEvent:
    return StreamOfflineEvent(
        message_id=common.message_id,
        timestamp=common.timestamp,
        broadcaster=common.broadcaster,
        raw_payload=common.raw_payload,
    )


# The parser of each supported subscription type and version.
_PARSERS: Final[Mapping[tuple[str, str], Callable[[_Common], TwitchEvent]]] = {
    ("channel.follow", "2"): _follow,
    ("channel.subscribe", "1"): _subscribe,
    ("channel.subscription.message", "1"): _resub_message,
    ("channel.subscription.gift", "1"): _gift_subs,
    ("channel.cheer", "1"): _cheer,
    ("channel.raid", "1"): _raid,
    ("channel.hype_train.begin", "2"): _hype_train_begin,
    ("channel.hype_train.progress", "2"): _hype_train_progress,
    ("channel.hype_train.end", "2"): _hype_train_end,
    ("stream.online", "1"): _stream_online,
    ("stream.offline", "1"): _stream_offline,
}


# The subscription type and version each kind of event comes from (to parse a stored payload again, see
# `parse_stored_event`).
SUBSCRIPTION_OF_KIND: Final[Mapping[TwitchEventKind, tuple[str, str]]] = {
    TwitchEventKind.FOLLOW: ("channel.follow", "2"),
    TwitchEventKind.SUBSCRIBE: ("channel.subscribe", "1"),
    TwitchEventKind.RESUB_MESSAGE: ("channel.subscription.message", "1"),
    TwitchEventKind.GIFT_SUBS: ("channel.subscription.gift", "1"),
    TwitchEventKind.CHEER: ("channel.cheer", "1"),
    TwitchEventKind.RAID: ("channel.raid", "1"),
    TwitchEventKind.HYPE_TRAIN_BEGIN: ("channel.hype_train.begin", "2"),
    TwitchEventKind.HYPE_TRAIN_PROGRESS: ("channel.hype_train.progress", "2"),
    TwitchEventKind.HYPE_TRAIN_END: ("channel.hype_train.end", "2"),
    TwitchEventKind.STREAM_ONLINE: ("stream.online", "1"),
    TwitchEventKind.STREAM_OFFLINE: ("stream.offline", "1"),
}


def is_supported(subscription_type: str, subscription_version: str) -> bool:
    return (subscription_type, subscription_version) in _PARSERS


def parse_notification(
    *,
    subscription_type: str,
    subscription_version: str,
    message_id: str,
    timestamp: datetime,
    event: Mapping[str, object],
) -> TwitchEvent:
    """The event of an EventSub notification (the `event` object of its body). Raises `InvalidEventError`."""
    parser: Final = _PARSERS.get((subscription_type, subscription_version))
    if parser is None:
        raise InvalidEventError(f"Unsupported subscription type {subscription_type} (version {subscription_version}).")
    return parser(
        _Common(
            message_id=message_id,
            timestamp=timestamp if timestamp.tzinfo is not None else timestamp.replace(tzinfo=UTC),
            payload=_Payload(event),
            raw_payload=json.dumps(event, ensure_ascii=False, default=str),
        )
    )


def parse_stored_event(*, kind: str, message_id: str, timestamp: datetime, raw_payload: str) -> TwitchEvent:
    """The event again from its record in the event log (`TwitchEventRecord`), e.g. to replay it (#343). Hype trains
    come back without their contributors, which aren't stored. Raises `InvalidEventError`."""
    try:
        subscription: Final = SUBSCRIPTION_OF_KIND[TwitchEventKind(kind)]
    except ValueError as e:
        raise InvalidEventError(f"Unknown kind of event “{kind}”.") from e
    try:
        payload: Final[object] = json.loads(raw_payload)
    except ValueError as e:
        raise InvalidEventError("The stored payload isn't JSON.") from e
    if not isinstance(payload, Mapping):
        raise InvalidEventError("The stored payload isn't an object.")
    return parse_notification(
        subscription_type=subscription[0],
        subscription_version=subscription[1],
        message_id=message_id,
        timestamp=timestamp,
        event=cast(Mapping[str, object], payload),
    )
