"""One model per Twitch event kind, as the dispatcher passes them on.

Every event has Twitch's message ID (unique per event: Twitch sends a notification again with the same ID if it isn't
sure it arrived), Twitch's timestamp of the message (to recognize late events), the broadcaster, the viewer who caused
it (if any) and the raw `event` object of the notification as JSON (e.g. for the event log).
"""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import ClassVar
from typing import Optional
from typing import final


@final
class TwitchEventKind(StrEnum):
    FOLLOW = "follow"
    SUBSCRIBE = "subscribe"
    RESUB_MESSAGE = "resub_message"
    GIFT_SUBS = "gift_subs"
    CHEER = "cheer"
    RAID = "raid"
    HYPE_TRAIN_BEGIN = "hype_train_begin"
    HYPE_TRAIN_PROGRESS = "hype_train_progress"
    HYPE_TRAIN_END = "hype_train_end"
    STREAM_ONLINE = "stream_online"
    STREAM_OFFLINE = "stream_offline"


@final
@dataclass(frozen=True, kw_only=True)
class TwitchUser:
    user_id: str
    login: str
    display_name: str


@dataclass(frozen=True, kw_only=True)
class TwitchEvent:
    """The fields every event has. Subscribe to this class to get every event."""

    kind: ClassVar[TwitchEventKind]

    # Twitch's message ID: the same for repeated deliveries of the event.
    message_id: str
    # When Twitch sent the notification (UTC).
    timestamp: datetime
    broadcaster: TwitchUser
    # The viewer (or broadcaster, for raids) who caused the event. `None` for anonymous gifts and cheers, and for
    # events without one (hype trains, stream online/offline).
    user: Optional[TwitchUser] = None
    # The notification's `event` object, as Twitch sent it (JSON).
    raw_payload: str = "{}"


@final
@dataclass(frozen=True, kw_only=True)
class FollowEvent(TwitchEvent):
    """`channel.follow`: `user` followed the channel."""

    kind: ClassVar[TwitchEventKind] = TwitchEventKind.FOLLOW

    followed_at: datetime


@final
@dataclass(frozen=True, kw_only=True)
class SubscribeEvent(TwitchEvent):
    """`channel.subscribe`: `user` subscribed (not a resub). A gift bomb sends one of these per recipient, with
    `is_gift`, in addition to the `GiftSubsEvent`."""

    kind: ClassVar[TwitchEventKind] = TwitchEventKind.SUBSCRIBE

    # 1, 2 or 3 (Prime subs are tier 1).
    tier: int
    is_gift: bool


@final
@dataclass(frozen=True, kw_only=True)
class ResubMessageEvent(TwitchEvent):
    """`channel.subscription.message`: `user` shared their resub in the chat, maybe with a message."""

    kind: ClassVar[TwitchEventKind] = TwitchEventKind.RESUB_MESSAGE

    tier: int
    # The viewer's text (may be empty).
    message: str
    # Months subscribed in total.
    cumulative_months: int
    # Months in a row; `None` if the viewer doesn't share it.
    streak_months: Optional[int]
    # Months the viewer paid for at once (e.g. 3 for a 3-month sub).
    duration_months: int


@final
@dataclass(frozen=True, kw_only=True)
class GiftSubsEvent(TwitchEvent):
    """`channel.subscription.gift`: `user` gave `total` subs (`user` is `None` if anonymous)."""

    kind: ClassVar[TwitchEventKind] = TwitchEventKind.GIFT_SUBS

    total: int
    tier: int
    is_anonymous: bool
    # How many subs the gifter gave in the channel so far; `None` if anonymous or not shared.
    cumulative_total: Optional[int]


@final
@dataclass(frozen=True, kw_only=True)
class CheerEvent(TwitchEvent):
    """`channel.cheer`: `user` cheered `bits` (`user` is `None` if anonymous)."""

    kind: ClassVar[TwitchEventKind] = TwitchEventKind.CHEER

    bits: int
    message: str
    is_anonymous: bool


@final
@dataclass(frozen=True, kw_only=True)
class RaidEvent(TwitchEvent):
    """`channel.raid` to the broadcaster: the broadcaster `user` raided the channel with `viewers` viewers."""

    kind: ClassVar[TwitchEventKind] = TwitchEventKind.RAID

    viewers: int


@final
@dataclass(frozen=True, kw_only=True)
class HypeTrainContribution:
    user: TwitchUser
    # "bits", "subscription" or "other".
    type: str
    # Bits, or 500/1000/2500 per tier 1/2/3 sub.
    total: int


@dataclass(frozen=True, kw_only=True)
class HypeTrainEvent(TwitchEvent):
    """The fields of every hype train event. Subscribe to this class to get begin, progress and end."""

    hype_train_id: str
    level: int
    # Points contributed in total.
    total: int
    top_contributions: tuple[HypeTrainContribution, ...]
    started_at: datetime
    # "regular", "golden_kappa" or "treasure".
    train_type: str
    is_shared_train: bool


@final
@dataclass(frozen=True, kw_only=True)
class HypeTrainBeginEvent(HypeTrainEvent):
    kind: ClassVar[TwitchEventKind] = TwitchEventKind.HYPE_TRAIN_BEGIN

    # Points at the current level, and needed for the next one.
    progress: int
    goal: int
    expires_at: datetime
    all_time_high_level: int
    all_time_high_total: int


@final
@dataclass(frozen=True, kw_only=True)
class HypeTrainProgressEvent(HypeTrainEvent):
    kind: ClassVar[TwitchEventKind] = TwitchEventKind.HYPE_TRAIN_PROGRESS

    progress: int
    goal: int
    expires_at: datetime


@final
@dataclass(frozen=True, kw_only=True)
class HypeTrainEndEvent(HypeTrainEvent):
    kind: ClassVar[TwitchEventKind] = TwitchEventKind.HYPE_TRAIN_END

    ended_at: datetime
    cooldown_ends_at: datetime


@final
@dataclass(frozen=True, kw_only=True)
class StreamOnlineEvent(TwitchEvent):
    """`stream.online` of the broadcaster's own channel."""

    kind: ClassVar[TwitchEventKind] = TwitchEventKind.STREAM_ONLINE

    stream_id: str
    # "live", "playlist", "watch_party", "premiere" or "rerun".
    stream_type: str
    started_at: datetime


@final
@dataclass(frozen=True, kw_only=True)
class StreamOfflineEvent(TwitchEvent):
    """`stream.offline` of the broadcaster's own channel."""

    kind: ClassVar[TwitchEventKind] = TwitchEventKind.STREAM_OFFLINE
