"""The stream summary (#363): what happened in the current stream, or in the last one while no stream is live. For the
planned v3 built-in `stream.summary()`, the overlay at the end of the stream (#364) and the Discord post (#367).

`stream_summary` builds it on request from what is stored already; nothing is stored for it:

- **The stream** (start, end, chat messages, top chatters) comes from the chat activity (#366,
  `chatbot2k.chat_activity`), which follows the streams from `stream.online` to `stream.offline` (`TwitchStream`).
- **Follows, subs, gifts, cheers, raids and hype trains** come from the event log (#339, `TwitchEventRecord`): the
  events from the stream's start to its end (both included; to now while it is live), as Twitch timestamped the
  notifications. Events the event log deleted (after `EVENT_RETENTION_DAYS`, or a viewer's on the privacy page) are
  missing, as are the top chatters whose counts are deleted.
- **Redemptions** come from the event log too (`REDEMPTION_KIND`): every channel point redemption of any reward, also
  of rewards the bot doesn't manage. Refunded ones count as well: Twitch tells about refunds in another notification,
  which the bot doesn't subscribe to. Redemptions the bot missed (e.g. while it was down) are missing.

The lists are in event order (of each entry's first event) and aggregated per viewer as the records' comments say. The
records mirror the v3 records `StreamSummary`, `SubEntry`, `GiftEntry`, `CheerEntry`, `RaidEntry`, `RedemptionEntry`
and `HypeTrain` (decided in #363); `top_chatters` uses `ChatterCount` of the chat activity.
"""

import logging
from collections.abc import Callable
from collections.abc import Iterable
from dataclasses import dataclass
from dataclasses import replace
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.chat_activity import ChatActivity
from chatbot2k.chat_activity import ChatterCount
from chatbot2k.database.engine import Database
from chatbot2k.database.tables import TwitchEventRecord
from chatbot2k.event_log import REDEMPTION_KIND
from chatbot2k.event_log import redemption_reward
from chatbot2k.twitch_events.models import CheerEvent
from chatbot2k.twitch_events.models import FollowEvent
from chatbot2k.twitch_events.models import GiftSubsEvent
from chatbot2k.twitch_events.models import HypeTrainEndEvent
from chatbot2k.twitch_events.models import RaidEvent
from chatbot2k.twitch_events.models import ResubMessageEvent
from chatbot2k.twitch_events.models import SubscribeEvent
from chatbot2k.twitch_events.models import TwitchEvent
from chatbot2k.twitch_events.models import TwitchEventKind
from chatbot2k.twitch_events.models import TwitchUser
from chatbot2k.twitch_events.parsing import InvalidEventError
from chatbot2k.twitch_events.parsing import parse_stored_event

logger: Final = logging.getLogger(__name__)

# How many top chatters the summary lists.
TOP_CHATTERS_COUNT: Final = 10

# The kinds of events the summary is made of.
_SUMMARY_KINDS: Final = (
    TwitchEventKind.FOLLOW,
    TwitchEventKind.SUBSCRIBE,
    TwitchEventKind.RESUB_MESSAGE,
    TwitchEventKind.GIFT_SUBS,
    TwitchEventKind.CHEER,
    TwitchEventKind.RAID,
    TwitchEventKind.HYPE_TRAIN_END,
    REDEMPTION_KIND,
)


@final
@dataclass(frozen=True, kw_only=True)
class SubEntry:
    """A new sub or a resub. One per viewer: the first in the stream."""

    user: TwitchUser
    # 1, 2 or 3 (Prime subs are tier 1).
    tier: int
    # Months subscribed in total, for resubs (as the viewer shared it in the chat); `None` for new subs.
    months: Optional[int]
    # Whether someone gifted the sub (each recipient of gift subs).
    gifted: bool


@final
@dataclass(frozen=True, kw_only=True)
class GiftEntry:
    """Gifted subs: one per gifter and tier, with the subs of all their gifts in the stream added up. The anonymous
    gifts of a tier are one entry without a user."""

    user: Optional[TwitchUser]
    count: int
    tier: int


@final
@dataclass(frozen=True, kw_only=True)
class CheerEntry:
    """Cheers: one per viewer, with the bits of all their cheers in the stream added up. The anonymous cheers are one
    entry without a user."""

    user: Optional[TwitchUser]
    bits: int


@final
@dataclass(frozen=True, kw_only=True)
class RaidEntry:
    """An incoming raid: one per raid (not added up, a channel raiding twice brought its viewers twice)."""

    # The raiding broadcaster.
    user: TwitchUser
    viewers: int


@final
@dataclass(frozen=True, kw_only=True)
class RedemptionEntry:
    """The redemptions of a reward (no names): one per reward, by its Twitch ID, with its latest title."""

    reward: str
    count: int


@final
@dataclass(frozen=True, kw_only=True)
class HypeTrain:
    """A hype train that ended during the stream."""

    level: int
    # Points contributed in total.
    total: int


@final
@dataclass(frozen=True, kw_only=True)
class StreamSummary:
    """What happened in a stream (the v3 record `StreamSummary`)."""

    started: datetime
    # `None` while the stream is live.
    ended: Optional[datetime]
    # Up to now while the stream is live.
    duration: timedelta
    # The chat messages of all viewers (#366).
    messages: int
    followers: tuple[TwitchUser, ...]
    subs: tuple[SubEntry, ...]
    gifts: tuple[GiftEntry, ...]
    cheers: tuple[CheerEntry, ...]
    # All bits cheered.
    bits: int
    raids: tuple[RaidEntry, ...]
    redemptions: tuple[RedemptionEntry, ...]
    hype_trains: tuple[HypeTrain, ...]
    # The viewers with the most messages, the most first (at most `TOP_CHATTERS_COUNT`).
    top_chatters: tuple[ChatterCount, ...]


def stream_summary(
    *,
    database: Database,
    chat_activity: ChatActivity,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Optional[StreamSummary]:
    """The summary of the current stream, or of the last one while no stream is live. `None` before the first
    stream."""
    stream: Final = chat_activity.current_or_last_stream()
    if stream is None:
        return None
    started: Final = stream.started_at.astimezone(UTC)
    ended: Final = None if stream.ended_at is None else stream.ended_at.astimezone(UTC)
    until: Final = ended if ended is not None else max(now().astimezone(UTC), started)
    records: Final = database.get_twitch_events_between(since=started, until=until, kinds=_SUMMARY_KINDS)
    events: Final = _events(record for record in records if record.kind != REDEMPTION_KIND)
    cheers: Final = _cheers(event for event in events if isinstance(event, CheerEvent))
    return StreamSummary(
        started=started,
        ended=ended,
        duration=until - started,
        messages=stream.messages,
        followers=_followers(event for event in events if isinstance(event, FollowEvent)),
        subs=_subs(event for event in events if isinstance(event, SubscribeEvent | ResubMessageEvent)),
        gifts=_gifts(event for event in events if isinstance(event, GiftSubsEvent)),
        cheers=cheers,
        bits=sum(cheer.bits for cheer in cheers),
        raids=tuple(
            RaidEntry(user=event.user, viewers=event.viewers)
            for event in events
            if isinstance(event, RaidEvent) and event.user is not None
        ),
        redemptions=_redemptions(record for record in records if record.kind == REDEMPTION_KIND),
        hype_trains=_hype_trains(event for event in events if isinstance(event, HypeTrainEndEvent)),
        top_chatters=tuple(chat_activity.top_chatters(TOP_CHATTERS_COUNT)),
    )


def _events(records: Iterable[TwitchEventRecord]) -> list[TwitchEvent]:
    """The recorded events, read again from their stored payloads. Events that can't be read are left out."""
    events: Final[list[TwitchEvent]] = []
    for record in records:
        try:
            events.append(
                parse_stored_event(
                    kind=record.kind,
                    message_id=record.message_id,
                    timestamp=record.occurred_at.replace(tzinfo=record.occurred_at.tzinfo or UTC),
                    raw_payload=record.raw_payload,
                )
            )
        except InvalidEventError as e:
            logger.warning(f"Leaving the Twitch event {record.message_id} out of the stream summary: {e}")
    return events


def _followers(events: Iterable[FollowEvent]) -> tuple[TwitchUser, ...]:
    """One per viewer (following again after unfollowing doesn't count twice)."""
    followers: Final[dict[str, TwitchUser]] = {}
    for event in events:
        if event.user is not None:
            followers.setdefault(event.user.user_id, event.user)
    return tuple(followers.values())


def _subs(events: Iterable[SubscribeEvent | ResubMessageEvent]) -> tuple[SubEntry, ...]:
    subs: Final[dict[str, SubEntry]] = {}
    for event in events:
        if event.user is None:
            continue
        match event:
            case SubscribeEvent():
                entry = SubEntry(user=event.user, tier=event.tier, months=None, gifted=event.is_gift)
            case ResubMessageEvent():
                entry = SubEntry(user=event.user, tier=event.tier, months=event.cumulative_months, gifted=False)
        subs.setdefault(event.user.user_id, entry)
    return tuple(subs.values())


def _gifts(events: Iterable[GiftSubsEvent]) -> tuple[GiftEntry, ...]:
    # By gifter (`None`: anonymous) and tier.
    gifts: Final[dict[tuple[Optional[str], int], GiftEntry]] = {}
    for event in events:
        user = None if event.is_anonymous else event.user
        key = (None if user is None else user.user_id, event.tier)
        entry = gifts.get(key)
        gifts[key] = (
            GiftEntry(user=user, count=event.total, tier=event.tier)
            if entry is None
            else replace(entry, user=user, count=entry.count + event.total)
        )
    return tuple(gifts.values())


def _cheers(events: Iterable[CheerEvent]) -> tuple[CheerEntry, ...]:
    # By cheerer (`None`: anonymous).
    cheers: Final[dict[Optional[str], CheerEntry]] = {}
    for event in events:
        user = None if event.is_anonymous else event.user
        key = None if user is None else user.user_id
        entry = cheers.get(key)
        cheers[key] = (
            CheerEntry(user=user, bits=event.bits)
            if entry is None
            else replace(entry, user=user, bits=entry.bits + event.bits)
        )
    return tuple(cheers.values())


def _redemptions(records: Iterable[TwitchEventRecord]) -> tuple[RedemptionEntry, ...]:
    # By the reward's Twitch ID.
    entries: Final[dict[str, RedemptionEntry]] = {}
    for record in records:
        reward = redemption_reward(record)
        if reward is None:
            logger.warning(f"Leaving the redemption {record.message_id} out of the stream summary: no reward.")
            continue
        reward_id, title = reward
        entry = entries.get(reward_id)
        entries[reward_id] = RedemptionEntry(reward=title, count=1 if entry is None else entry.count + 1)
    return tuple(entries.values())


def _hype_trains(events: Iterable[HypeTrainEndEvent]) -> tuple[HypeTrain, ...]:
    """One per hype train (by its ID)."""
    trains: Final[dict[str, HypeTrain]] = {}
    for event in events:
        trains.setdefault(event.hype_train_id, HypeTrain(level=event.level, total=event.total))
    return tuple(trains.values())
