"""Tests for `chatbot2k.stream_summary`: the summary of the current or last stream (#363), from the event log, the
recorded redemptions and the chat activity."""

from collections.abc import Iterator
from collections.abc import Mapping
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from pathlib import Path
from typing import Final
from typing import Optional

import pytest
from sqlmodel import SQLModel

from chatbot2k.chat_activity import ChatActivity
from chatbot2k.chat_activity import Chatter
from chatbot2k.chat_activity import ChatterCount
from chatbot2k.database.engine import Database
from chatbot2k.database.tables import RewardRedemption
from chatbot2k.database.tables import TwitchEventRecord
from chatbot2k.event_log import EventLog
from chatbot2k.event_log import record_of_event
from chatbot2k.stream_summary import TOP_CHATTERS_COUNT
from chatbot2k.stream_summary import CheerEntry
from chatbot2k.stream_summary import GiftEntry
from chatbot2k.stream_summary import HypeTrain
from chatbot2k.stream_summary import RaidEntry
from chatbot2k.stream_summary import RedemptionEntry
from chatbot2k.stream_summary import StreamSummary
from chatbot2k.stream_summary import SubEntry
from chatbot2k.stream_summary import stream_summary
from chatbot2k.twitch_events.models import StreamOfflineEvent
from chatbot2k.twitch_events.models import StreamOnlineEvent
from chatbot2k.twitch_events.models import TwitchEventKind
from chatbot2k.twitch_events.models import TwitchUser
from chatbot2k.twitch_events.parsing import parse_notification
from chatbot2k.utils.changes import ChangeSignal
from test.fake_redemption_notifications import redemption_notification

_START: Final = datetime(2026, 12, 26, 18, 0, tzinfo=UTC)
_BROADCASTER: Final = TwitchUser(user_id="1", login="broadcaster", display_name="Broadcaster")
_ALICE: Final = TwitchUser(user_id="10", login="alice", display_name="Alice")
_BOB: Final = TwitchUser(user_id="11", login="bob", display_name="bob")
_CAROL: Final = TwitchUser(user_id="12", login="carol", display_name="Carol")
_RAIDER: Final = TwitchUser(user_id="20", login="raider", display_name="Raider")


class _Clock:
    def __init__(self) -> None:
        self.now = _START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: float) -> None:
        self.now += timedelta(**kwargs)


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield database


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


@pytest.fixture
def activity(database: Database, clock: _Clock) -> ChatActivity:
    return ChatActivity(database=database, now=clock)


def _summary(database: Database, activity: ChatActivity, clock: _Clock) -> StreamSummary:
    summary: Final = stream_summary(database=database, chat_activity=activity, now=clock)
    assert summary is not None
    return summary


# Building events as Twitch sends them, and recording them as the event log does.


def _user_fields(user: Optional[TwitchUser], prefix: str = "") -> dict[str, object]:
    return {
        f"{prefix}user_id": None if user is None else user.user_id,
        f"{prefix}user_login": None if user is None else user.login,
        f"{prefix}user_name": None if user is None else user.display_name,
    }


_SUBSCRIPTIONS: Final = {
    TwitchEventKind.FOLLOW: ("channel.follow", "2"),
    TwitchEventKind.SUBSCRIBE: ("channel.subscribe", "1"),
    TwitchEventKind.RESUB_MESSAGE: ("channel.subscription.message", "1"),
    TwitchEventKind.GIFT_SUBS: ("channel.subscription.gift", "1"),
    TwitchEventKind.CHEER: ("channel.cheer", "1"),
    TwitchEventKind.RAID: ("channel.raid", "1"),
    TwitchEventKind.HYPE_TRAIN_BEGIN: ("channel.hype_train.begin", "2"),
    TwitchEventKind.HYPE_TRAIN_END: ("channel.hype_train.end", "2"),
}


class _Events:
    """Records events in the event log, each with a new message ID."""

    def __init__(self, database: Database) -> None:
        self._database = database
        self._count = 0

    def _record(self, kind: TwitchEventKind, at: datetime, event: Mapping[str, object]) -> None:
        self._count += 1
        subscription_type, version = _SUBSCRIPTIONS[kind]
        parsed = parse_notification(
            subscription_type=subscription_type,
            subscription_version=version,
            message_id=f"message-{self._count}",
            timestamp=at,
            event=event,
        )
        assert self._database.add_twitch_event(record_of_event(parsed))

    def _common(self, user: Optional[TwitchUser]) -> dict[str, object]:
        return {**_user_fields(_BROADCASTER, "broadcaster_"), **_user_fields(user)}

    def follow(self, user: TwitchUser, *, at: datetime) -> None:
        self._record(
            TwitchEventKind.FOLLOW, at, {**self._common(user), "followed_at": at.isoformat().replace("+00:00", "Z")}
        )

    def subscribe(self, user: TwitchUser, *, at: datetime, tier: int = 1, is_gift: bool = False) -> None:
        self._record(TwitchEventKind.SUBSCRIBE, at, {**self._common(user), "tier": f"{tier}000", "is_gift": is_gift})

    def resub(self, user: TwitchUser, *, at: datetime, months: int, tier: int = 1) -> None:
        self._record(
            TwitchEventKind.RESUB_MESSAGE,
            at,
            {
                **self._common(user),
                "tier": f"{tier}000",
                "message": {"text": "hi", "emotes": []},
                "cumulative_months": months,
                "streak_months": None,
                "duration_months": 1,
            },
        )

    def gift(self, user: Optional[TwitchUser], total: int, *, at: datetime, tier: int = 1) -> None:
        self._record(
            TwitchEventKind.GIFT_SUBS,
            at,
            {
                **self._common(user),
                "total": total,
                "tier": f"{tier}000",
                "is_anonymous": user is None,
                "cumulative_total": None,
            },
        )

    def cheer(self, user: Optional[TwitchUser], bits: int, *, at: datetime) -> None:
        self._record(
            TwitchEventKind.CHEER,
            at,
            {**self._common(user), "bits": bits, "message": f"Cheer{bits}", "is_anonymous": user is None},
        )

    def raid(self, user: TwitchUser, viewers: int, *, at: datetime) -> None:
        self._record(
            TwitchEventKind.RAID,
            at,
            {
                **_user_fields(user, "from_broadcaster_"),
                **_user_fields(_BROADCASTER, "to_broadcaster_"),
                "viewers": viewers,
            },
        )

    def _hype_train(self, train_id: str, level: int, total: int, at: datetime) -> dict[str, object]:
        timestamp = at.isoformat().replace("+00:00", "Z")
        return {
            **_user_fields(_BROADCASTER, "broadcaster_"),
            "id": train_id,
            "level": level,
            "total": total,
            "top_contributions": [{**_user_fields(_ALICE), "type": "bits", "total": 500}],
            "started_at": timestamp,
            "type": "regular",
            "is_shared_train": False,
        }

    def hype_train_begin(self, train_id: str, *, at: datetime) -> None:
        timestamp = at.isoformat().replace("+00:00", "Z")
        self._record(
            TwitchEventKind.HYPE_TRAIN_BEGIN,
            at,
            {
                **self._hype_train(train_id, 1, 100, at),
                "progress": 100,
                "goal": 1000,
                "expires_at": timestamp,
                "all_time_high_level": 5,
                "all_time_high_total": 50000,
            },
        )

    def hype_train_end(self, train_id: str, level: int, total: int, *, at: datetime) -> None:
        timestamp = at.isoformat().replace("+00:00", "Z")
        self._record(
            TwitchEventKind.HYPE_TRAIN_END,
            at,
            {**self._hype_train(train_id, level, total, at), "ended_at": timestamp, "cooldown_ends_at": timestamp},
        )


@pytest.fixture
def events(database: Database) -> _Events:
    return _Events(database)


async def _redemption(
    event_log: EventLog,
    message_id: str,
    *,
    at: datetime,
    reward_id: str = "reward-hydrate",
    title: str = "Hydrate",
    user: TwitchUser = _ALICE,
) -> None:
    assert await event_log.record_redemption(
        redemption_notification(message_id=message_id, at=at, user=user, reward_id=reward_id, title=title)
    )


@pytest.fixture
def event_log(database: Database) -> EventLog:
    return EventLog(database=database, changes=ChangeSignal())


async def _go_live(activity: ChatActivity, stream_id: str = "stream-1", *, at: datetime = _START) -> None:
    await activity.stream_started(
        StreamOnlineEvent(
            message_id=f"online-{stream_id}",
            timestamp=at,
            broadcaster=_BROADCASTER,
            stream_id=stream_id,
            stream_type="live",
            started_at=at,
        )
    )


async def _go_offline(activity: ChatActivity, *, at: datetime, stream_id: str = "stream-1") -> None:
    await activity.stream_ended(
        StreamOfflineEvent(message_id=f"offline-{stream_id}", timestamp=at, broadcaster=_BROADCASTER)
    )


def _chatter(user: TwitchUser) -> Chatter:
    return Chatter(user_id=user.user_id, login=user.login, display_name=user.display_name)


# The stream.


def test_there_is_no_summary_before_the_first_stream(database: Database, activity: ChatActivity, clock: _Clock) -> None:
    assert stream_summary(database=database, chat_activity=activity, now=clock) is None


@pytest.mark.asyncio
async def test_the_summary_of_a_live_stream_lasts_until_now(
    database: Database, activity: ChatActivity, clock: _Clock
) -> None:
    await _go_live(activity)
    clock.advance(minutes=90)
    activity.count_message(_chatter(_ALICE))
    activity.count_message(_chatter(_ALICE))
    activity.count_message(_chatter(_BOB))

    summary: Final = _summary(database, activity, clock)

    assert summary.started == _START
    assert summary.ended is None
    assert summary.duration == timedelta(minutes=90)
    assert summary.messages == 3
    assert summary.top_chatters == (
        ChatterCount(user=_chatter(_ALICE), messages=2),
        ChatterCount(user=_chatter(_BOB), messages=1),
    )


@pytest.mark.asyncio
async def test_the_summary_of_the_last_stream_while_offline(
    database: Database, activity: ChatActivity, clock: _Clock
) -> None:
    await _go_live(activity)
    clock.advance(minutes=30)
    activity.count_message(_chatter(_CAROL))
    await _go_offline(activity, at=_START + timedelta(hours=2))
    clock.advance(hours=5)

    summary: Final = _summary(database, activity, clock)

    assert summary.started == _START
    assert summary.ended == _START + timedelta(hours=2)
    assert summary.duration == timedelta(hours=2)
    assert summary.messages == 1
    assert summary.top_chatters == (ChatterCount(user=_chatter(_CAROL), messages=1),)


@pytest.mark.asyncio
async def test_an_empty_stream_has_empty_lists(database: Database, activity: ChatActivity, clock: _Clock) -> None:
    await _go_live(activity)

    assert _summary(database, activity, clock) == StreamSummary(
        started=_START,
        ended=None,
        duration=timedelta(0),
        messages=0,
        followers=(),
        subs=(),
        gifts=(),
        cheers=(),
        bits=0,
        raids=(),
        redemptions=(),
        hype_trains=(),
        top_chatters=(),
    )


@pytest.mark.asyncio
async def test_at_most_ten_top_chatters(database: Database, activity: ChatActivity, clock: _Clock) -> None:
    await _go_live(activity)
    for index in range(TOP_CHATTERS_COUNT + 3):
        chatter = Chatter(user_id=str(100 + index), login=f"viewer{index}", display_name=f"Viewer{index:02}")
        for _ in range(index + 1):
            activity.count_message(chatter)

    top_chatters: Final = _summary(database, activity, clock).top_chatters

    assert len(top_chatters) == TOP_CHATTERS_COUNT
    assert top_chatters[0].messages == TOP_CHATTERS_COUNT + 3


# Which events count.


@pytest.mark.asyncio
async def test_only_the_events_of_the_live_stream_count(
    database: Database, activity: ChatActivity, clock: _Clock, events: _Events
) -> None:
    events.follow(_ALICE, at=_START - timedelta(seconds=1))
    await _go_live(activity)
    events.follow(_BOB, at=_START)
    clock.advance(minutes=10)
    events.follow(_CAROL, at=clock.now)

    assert _summary(database, activity, clock).followers == (_BOB, _CAROL)


@pytest.mark.asyncio
async def test_only_the_events_of_the_last_stream_count(
    database: Database, activity: ChatActivity, clock: _Clock, events: _Events, event_log: EventLog
) -> None:
    # An earlier stream.
    await _go_live(activity, "stream-0", at=_START - timedelta(days=1))
    events.follow(_ALICE, at=_START - timedelta(days=1) + timedelta(minutes=5))
    await _go_offline(activity, at=_START - timedelta(days=1) + timedelta(hours=1), stream_id="stream-0")
    # The last stream.
    await _go_live(activity)
    events.follow(_BOB, at=_START + timedelta(minutes=5))
    events.cheer(_BOB, 100, at=_START + timedelta(hours=2))
    await _go_offline(activity, at=_START + timedelta(hours=2))
    # After it.
    events.follow(_CAROL, at=_START + timedelta(hours=2, seconds=1))
    events.cheer(_CAROL, 500, at=_START + timedelta(hours=3))
    await _redemption(event_log, "after", at=_START + timedelta(hours=3))
    clock.advance(hours=4)

    summary: Final = _summary(database, activity, clock)

    assert summary.followers == (_BOB,)
    assert summary.cheers == (CheerEntry(user=_BOB, bits=100),)
    assert summary.redemptions == ()


def test_boundaries_in_another_time_zone_are_compared_in_utc(database: Database, events: _Events) -> None:
    events.follow(_ALICE, at=_START)
    events.follow(_BOB, at=_START + timedelta(hours=1))
    plus_two: Final = timezone(timedelta(hours=2))

    records: Final = database.get_twitch_events_between(
        since=(_START + timedelta(minutes=30)).astimezone(plus_two),
        until=(_START + timedelta(hours=2)).astimezone(plus_two),
        kinds=[TwitchEventKind.FOLLOW],
    )

    assert [record.user_id for record in records] == [_BOB.user_id]


@pytest.mark.asyncio
async def test_unreadable_events_are_left_out(
    database: Database, activity: ChatActivity, clock: _Clock, events: _Events
) -> None:
    await _go_live(activity)
    events.follow(_ALICE, at=_START)
    assert database.add_twitch_event(
        TwitchEventRecord(
            message_id="broken",
            kind=TwitchEventKind.FOLLOW,
            occurred_at=_START,
            user_id=_BOB.user_id,
            user_login=_BOB.login,
            user_display_name=_BOB.display_name,
            raw_payload="{}",
        )
    )

    assert _summary(database, activity, clock).followers == (_ALICE,)


# How the events are aggregated.


@pytest.mark.asyncio
async def test_followers_are_listed_once(
    database: Database, activity: ChatActivity, clock: _Clock, events: _Events
) -> None:
    await _go_live(activity)
    clock.advance(hours=1)
    events.follow(_BOB, at=_START + timedelta(minutes=1))
    events.follow(_ALICE, at=_START + timedelta(minutes=2))
    events.follow(_BOB, at=_START + timedelta(minutes=3))

    assert _summary(database, activity, clock).followers == (_BOB, _ALICE)


@pytest.mark.asyncio
async def test_subs_resubs_and_gifted_subs(
    database: Database, activity: ChatActivity, clock: _Clock, events: _Events
) -> None:
    await _go_live(activity)
    clock.advance(hours=1)
    events.subscribe(_ALICE, tier=2, at=_START + timedelta(minutes=1))
    events.resub(_BOB, months=7, tier=3, at=_START + timedelta(minutes=2))
    events.subscribe(_CAROL, is_gift=True, at=_START + timedelta(minutes=3))
    # The same viewer again: only the first counts.
    events.resub(_ALICE, months=1, at=_START + timedelta(minutes=4))

    assert _summary(database, activity, clock).subs == (
        SubEntry(user=_ALICE, tier=2, months=None, gifted=False),
        SubEntry(user=_BOB, tier=3, months=7, gifted=False),
        SubEntry(user=_CAROL, tier=1, months=None, gifted=True),
    )


@pytest.mark.asyncio
async def test_gifts_are_added_up_per_gifter_and_tier(
    database: Database, activity: ChatActivity, clock: _Clock, events: _Events
) -> None:
    await _go_live(activity)
    clock.advance(hours=1)
    events.gift(_ALICE, 5, at=_START + timedelta(minutes=1))
    events.gift(None, 1, at=_START + timedelta(minutes=2))
    events.gift(_BOB, 1, tier=2, at=_START + timedelta(minutes=3))
    events.gift(_ALICE, 10, at=_START + timedelta(minutes=4))
    events.gift(None, 3, at=_START + timedelta(minutes=5))
    events.gift(_ALICE, 1, tier=3, at=_START + timedelta(minutes=6))

    assert _summary(database, activity, clock).gifts == (
        GiftEntry(user=_ALICE, count=15, tier=1),
        GiftEntry(user=None, count=4, tier=1),
        GiftEntry(user=_BOB, count=1, tier=2),
        GiftEntry(user=_ALICE, count=1, tier=3),
    )


@pytest.mark.asyncio
async def test_cheers_are_added_up_per_cheerer(
    database: Database, activity: ChatActivity, clock: _Clock, events: _Events
) -> None:
    await _go_live(activity)
    clock.advance(hours=1)
    events.cheer(_BOB, 100, at=_START + timedelta(minutes=1))
    events.cheer(None, 50, at=_START + timedelta(minutes=2))
    events.cheer(_ALICE, 1, at=_START + timedelta(minutes=3))
    events.cheer(_BOB, 200, at=_START + timedelta(minutes=4))
    events.cheer(None, 25, at=_START + timedelta(minutes=5))

    summary: Final = _summary(database, activity, clock)

    assert summary.cheers == (
        CheerEntry(user=_BOB, bits=300),
        CheerEntry(user=None, bits=75),
        CheerEntry(user=_ALICE, bits=1),
    )
    assert summary.bits == 376


@pytest.mark.asyncio
async def test_every_raid_is_listed(database: Database, activity: ChatActivity, clock: _Clock, events: _Events) -> None:
    await _go_live(activity)
    clock.advance(hours=1)
    events.raid(_RAIDER, 42, at=_START + timedelta(minutes=1))
    events.raid(_ALICE, 3, at=_START + timedelta(minutes=2))
    events.raid(_RAIDER, 10, at=_START + timedelta(minutes=3))

    assert _summary(database, activity, clock).raids == (
        RaidEntry(user=_RAIDER, viewers=42),
        RaidEntry(user=_ALICE, viewers=3),
        RaidEntry(user=_RAIDER, viewers=10),
    )


@pytest.mark.asyncio
async def test_hype_trains_that_ended_during_the_stream(
    database: Database, activity: ChatActivity, clock: _Clock, events: _Events
) -> None:
    await _go_live(activity)
    clock.advance(hours=1)
    events.hype_train_begin("train-1", at=_START + timedelta(minutes=1))
    events.hype_train_end("train-1", 3, 4200, at=_START + timedelta(minutes=6))
    # Still running.
    events.hype_train_begin("train-2", at=_START + timedelta(minutes=30))

    assert _summary(database, activity, clock).hype_trains == (HypeTrain(level=3, total=4200),)


@pytest.mark.asyncio
async def test_redemptions_of_all_rewards_are_counted_per_reward(
    database: Database, activity: ChatActivity, clock: _Clock, event_log: EventLog
) -> None:
    await _go_live(activity)
    await _redemption(event_log, "m0", at=_START - timedelta(minutes=1))
    await _redemption(event_log, "m1", at=_START + timedelta(minutes=1))
    await _redemption(
        event_log, "m2", at=_START + timedelta(minutes=2), reward_id="reward-song", title="Song", user=_BOB
    )
    await _redemption(event_log, "m3", at=_START + timedelta(minutes=3), user=_BOB)
    # Renamed in the meantime.
    await _redemption(event_log, "m4", at=_START + timedelta(minutes=4), title="Drink water")
    # Twitch delivers a notification again with the same message ID: it counts once.
    assert not await event_log.record_redemption(
        redemption_notification(message_id="m4", at=_START + timedelta(minutes=4), user=_ALICE, title="Drink water")
    )
    clock.advance(minutes=10)

    assert _summary(database, activity, clock).redemptions == (
        RedemptionEntry(reward="Drink water", count=3),
        RedemptionEntry(reward="Song", count=1),
    )


@pytest.mark.asyncio
async def test_managed_rewards_redemptions_are_not_counted_twice(
    database: Database, activity: ChatActivity, clock: _Clock, event_log: EventLog
) -> None:
    """The bot also records the redemptions of the rewards it manages (`RewardRedemption`): they don't count again."""
    await _go_live(activity)
    await _redemption(event_log, "m1", at=_START + timedelta(minutes=1))
    assert database.add_reward_redemption(
        RewardRedemption(
            id="redemption-m1",
            twitch_reward_id="reward-hydrate",
            reward_script_id=None,
            reward_title="Hydrate",
            cost=100,
            user_id=_ALICE.user_id,
            user_login=_ALICE.login,
            user_display_name=_ALICE.display_name,
            user_input="",
            redeemed_at=_START + timedelta(minutes=1),
            status="fulfilled",
        )
    )
    clock.advance(minutes=10)

    assert _summary(database, activity, clock).redemptions == (RedemptionEntry(reward="Hydrate", count=1),)


@pytest.mark.asyncio
async def test_the_lists_follow_the_order_of_the_events_of_all_kinds(
    database: Database, activity: ChatActivity, clock: _Clock, events: _Events
) -> None:
    await _go_live(activity)
    events.cheer(_CAROL, 10, at=_START + timedelta(minutes=3))
    events.cheer(_ALICE, 10, at=_START + timedelta(minutes=1))
    events.follow(_BOB, at=_START + timedelta(minutes=2))
    events.cheer(_BOB, 10, at=_START + timedelta(minutes=2))
    clock.advance(minutes=5)

    summary: Final = _summary(database, activity, clock)

    assert [cheer.user for cheer in summary.cheers] == [_ALICE, _BOB, _CAROL]
    assert summary.followers == (_BOB,)
