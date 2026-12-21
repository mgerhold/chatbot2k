import json
from collections.abc import Mapping
from datetime import UTC
from datetime import datetime
from typing import Final

import pytest
from twitchAPI.type import AuthScope

from chatbot2k.twitch_events.dispatcher import TwitchEventDispatcher
from chatbot2k.twitch_events.models import CheerEvent
from chatbot2k.twitch_events.models import FollowEvent
from chatbot2k.twitch_events.models import GiftSubsEvent
from chatbot2k.twitch_events.models import HypeTrainBeginEvent
from chatbot2k.twitch_events.models import HypeTrainContribution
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
from chatbot2k.twitch_events.models import TwitchUser
from chatbot2k.twitch_events.parsing import SUBSCRIPTION_OF_KIND
from chatbot2k.twitch_events.parsing import InvalidEventError
from chatbot2k.twitch_events.parsing import is_supported
from chatbot2k.twitch_events.parsing import parse_notification
from chatbot2k.twitch_events.parsing import parse_stored_event
from chatbot2k.twitch_events.subscriptions import CHANNEL_EVENT_SUBSCRIPTIONS
from chatbot2k.twitch_events.subscriptions import wanted_channel_event_subscriptions

_SENT_AT: Final = datetime(2026, 12, 20, 18, 0, 0, tzinfo=UTC)
_BROADCASTER: Final = TwitchUser(user_id="1337", login="cool_user", display_name="Cool_User")
_VIEWER: Final = TwitchUser(user_id="1234", login="cool_viewer", display_name="Cool_Viewer")
_BROADCASTER_FIELDS: Final = {
    "broadcaster_user_id": "1337",
    "broadcaster_user_login": "cool_user",
    "broadcaster_user_name": "Cool_User",
}
_VIEWER_FIELDS: Final = {"user_id": "1234", "user_login": "cool_viewer", "user_name": "Cool_Viewer"}
_ANONYMOUS_FIELDS: Final = {"user_id": None, "user_login": None, "user_name": None}


def _parse(subscription_type: str, version: str, event: Mapping[str, object], message_id: str = "msg-1") -> TwitchEvent:
    return parse_notification(
        subscription_type=subscription_type,
        subscription_version=version,
        message_id=message_id,
        timestamp=_SENT_AT,
        event=event,
    )


# The payloads are the examples of Twitch's EventSub reference.


def test_follow() -> None:
    payload: Final = {**_VIEWER_FIELDS, **_BROADCASTER_FIELDS, "followed_at": "2020-07-15T18:16:11.17106713Z"}

    event: Final = _parse("channel.follow", "2", payload)

    assert event == FollowEvent(
        message_id="msg-1",
        timestamp=_SENT_AT,
        broadcaster=_BROADCASTER,
        user=_VIEWER,
        raw_payload=json.dumps(payload),
        followed_at=datetime(2020, 7, 15, 18, 16, 11, 171067, tzinfo=UTC),
    )
    assert event.kind == TwitchEventKind.FOLLOW
    assert json.loads(event.raw_payload) == payload


def test_subscribe() -> None:
    event: Final = _parse(
        "channel.subscribe", "1", {**_VIEWER_FIELDS, **_BROADCASTER_FIELDS, "tier": "2000", "is_gift": True}
    )

    assert isinstance(event, SubscribeEvent)
    assert (event.user, event.broadcaster, event.tier, event.is_gift) == (_VIEWER, _BROADCASTER, 2, True)


def test_resub_message() -> None:
    event: Final = _parse(
        "channel.subscription.message",
        "1",
        {
            **_VIEWER_FIELDS,
            **_BROADCASTER_FIELDS,
            "tier": "1000",
            "message": {"text": "Love the stream! FevziGG", "emotes": [{"begin": 23, "end": 30, "id": "302976485"}]},
            "cumulative_months": 15,
            "streak_months": 1,
            "duration_months": 6,
        },
    )

    assert isinstance(event, ResubMessageEvent)
    assert event.user == _VIEWER
    assert event.tier == 1
    assert event.message == "Love the stream! FevziGG"
    assert (event.cumulative_months, event.streak_months, event.duration_months) == (15, 1, 6)


def test_resub_message_without_streak() -> None:
    event: Final = _parse(
        "channel.subscription.message",
        "1",
        {
            **_VIEWER_FIELDS,
            **_BROADCASTER_FIELDS,
            "tier": "3000",
            "message": {"text": "", "emotes": None},
            "cumulative_months": 2,
            "streak_months": None,
            "duration_months": 1,
        },
    )

    assert isinstance(event, ResubMessageEvent)
    assert (event.tier, event.message, event.streak_months) == (3, "", None)


def test_gift_subs() -> None:
    event: Final = _parse(
        "channel.subscription.gift",
        "1",
        {
            **_VIEWER_FIELDS,
            **_BROADCASTER_FIELDS,
            "total": 2,
            "tier": "1000",
            "cumulative_total": 284,
            "is_anonymous": False,
        },
    )

    assert isinstance(event, GiftSubsEvent)
    assert (event.user, event.total, event.tier, event.cumulative_total, event.is_anonymous) == (
        _VIEWER,
        2,
        1,
        284,
        False,
    )


def test_anonymous_gift_subs() -> None:
    event: Final = _parse(
        "channel.subscription.gift",
        "1",
        {
            **_ANONYMOUS_FIELDS,
            **_BROADCASTER_FIELDS,
            "total": 50,
            "tier": "1000",
            "cumulative_total": None,
            "is_anonymous": True,
        },
    )

    assert isinstance(event, GiftSubsEvent)
    assert (event.user, event.total, event.cumulative_total, event.is_anonymous) == (None, 50, None, True)


def test_cheer() -> None:
    event: Final = _parse(
        "channel.cheer",
        "1",
        {**_VIEWER_FIELDS, **_BROADCASTER_FIELDS, "is_anonymous": False, "message": "pogchamp", "bits": 1000},
    )

    assert isinstance(event, CheerEvent)
    assert (event.user, event.bits, event.message, event.is_anonymous) == (_VIEWER, 1000, "pogchamp", False)


def test_anonymous_cheer() -> None:
    event: Final = _parse(
        "channel.cheer",
        "1",
        {**_ANONYMOUS_FIELDS, **_BROADCASTER_FIELDS, "is_anonymous": True, "message": "Cheer100", "bits": 100},
    )

    assert isinstance(event, CheerEvent)
    assert (event.user, event.bits, event.is_anonymous) == (None, 100, True)


def test_raid() -> None:
    event: Final = _parse(
        "channel.raid",
        "1",
        {
            "from_broadcaster_user_id": "1234",
            "from_broadcaster_user_login": "cool_viewer",
            "from_broadcaster_user_name": "Cool_Viewer",
            "to_broadcaster_user_id": "1337",
            "to_broadcaster_user_login": "cool_user",
            "to_broadcaster_user_name": "Cool_User",
            "viewers": 9001,
        },
    )

    assert isinstance(event, RaidEvent)
    assert (event.broadcaster, event.user, event.viewers) == (_BROADCASTER, _VIEWER, 9001)


_HYPE_TRAIN_FIELDS: Final = {
    "id": "1b0AsbInCHZW2SQFQkCzqN07Ib2",
    **_BROADCASTER_FIELDS,
    "total": 137,
    "level": 2,
    "top_contributions": [
        {"user_id": "123", "user_login": "pogchamp", "user_name": "PogChamp", "type": "bits", "total": 50},
        {"user_id": "456", "user_login": "kappa", "user_name": "Kappa", "type": "subscription", "total": 45},
    ],
    "started_at": "2020-07-15T17:16:03.17106713Z",
    "type": "regular",
    "is_shared_train": False,
    "shared_train_participants": None,
}
_TOP_CONTRIBUTIONS: Final = (
    HypeTrainContribution(
        user=TwitchUser(user_id="123", login="pogchamp", display_name="PogChamp"), type="bits", total=50
    ),
    HypeTrainContribution(
        user=TwitchUser(user_id="456", login="kappa", display_name="Kappa"), type="subscription", total=45
    ),
)


def test_hype_train_begin() -> None:
    event: Final = _parse(
        "channel.hype_train.begin",
        "2",
        {
            **_HYPE_TRAIN_FIELDS,
            "progress": 37,
            "goal": 100,
            "expires_at": "2020-07-15T17:21:03.17106713Z",
            "all_time_high_level": 4,
            "all_time_high_total": 2845,
        },
    )

    assert isinstance(event, HypeTrainBeginEvent)
    assert event.user is None
    assert (event.hype_train_id, event.level, event.total, event.progress, event.goal) == (
        "1b0AsbInCHZW2SQFQkCzqN07Ib2",
        2,
        137,
        37,
        100,
    )
    assert event.top_contributions == _TOP_CONTRIBUTIONS
    assert (event.train_type, event.is_shared_train) == ("regular", False)
    assert event.started_at == datetime(2020, 7, 15, 17, 16, 3, 171067, tzinfo=UTC)
    assert event.expires_at == datetime(2020, 7, 15, 17, 21, 3, 171067, tzinfo=UTC)
    assert (event.all_time_high_level, event.all_time_high_total) == (4, 2845)


def test_hype_train_progress() -> None:
    event: Final = _parse(
        "channel.hype_train.progress",
        "2",
        {**_HYPE_TRAIN_FIELDS, "progress": 40, "goal": 100, "expires_at": "2020-07-15T17:21:03.17106713Z"},
    )

    assert isinstance(event, HypeTrainProgressEvent)
    assert (event.level, event.progress, event.goal) == (2, 40, 100)


def test_hype_train_end() -> None:
    event: Final = _parse(
        "channel.hype_train.end",
        "2",
        {
            **_HYPE_TRAIN_FIELDS,
            "top_contributions": [],
            "ended_at": "2020-07-15T17:21:03.17106713Z",
            "cooldown_ends_at": "2020-07-15T18:16:11.17106713Z",
        },
    )

    assert isinstance(event, HypeTrainEndEvent)
    assert event.top_contributions == ()
    assert event.cooldown_ends_at == datetime(2020, 7, 15, 18, 16, 11, 171067, tzinfo=UTC)


def test_stream_online() -> None:
    event: Final = _parse(
        "stream.online",
        "1",
        {"id": "9001", **_BROADCASTER_FIELDS, "type": "live", "started_at": "2020-10-11T10:11:12.123Z"},
    )

    assert isinstance(event, StreamOnlineEvent)
    assert (event.broadcaster, event.stream_id, event.stream_type) == (_BROADCASTER, "9001", "live")
    assert event.started_at == datetime(2020, 10, 11, 10, 11, 12, 123000, tzinfo=UTC)


def test_stream_offline() -> None:
    event: Final = _parse("stream.offline", "1", dict(_BROADCASTER_FIELDS))

    assert event == StreamOfflineEvent(
        message_id="msg-1", timestamp=_SENT_AT, broadcaster=_BROADCASTER, raw_payload=json.dumps(_BROADCASTER_FIELDS)
    )


def test_hype_train_version_1_is_not_supported() -> None:
    with pytest.raises(InvalidEventError):
        _parse("channel.hype_train.end", "1", dict(_HYPE_TRAIN_FIELDS))


def test_unknown_types_are_not_supported() -> None:
    with pytest.raises(InvalidEventError):
        _parse("channel.ban", "1", dict(_BROADCASTER_FIELDS))


def test_a_missing_field_is_an_error() -> None:
    with pytest.raises(InvalidEventError, match="bits"):
        _parse("channel.cheer", "1", {**_VIEWER_FIELDS, **_BROADCASTER_FIELDS, "is_anonymous": False, "message": ""})


def test_an_unknown_tier_is_an_error() -> None:
    with pytest.raises(InvalidEventError, match="tier"):
        _parse("channel.subscribe", "1", {**_VIEWER_FIELDS, **_BROADCASTER_FIELDS, "tier": "4000", "is_gift": False})


def test_every_kind_has_a_supported_subscription() -> None:
    assert set(SUBSCRIPTION_OF_KIND) == set(TwitchEventKind)
    assert all(is_supported(*subscription) for subscription in SUBSCRIPTION_OF_KIND.values())


@pytest.mark.parametrize(
    ("subscription_type", "version", "payload"),
    [
        ("channel.follow", "2", {**_VIEWER_FIELDS, **_BROADCASTER_FIELDS, "followed_at": "2020-07-15T18:16:11Z"}),
        (
            "channel.subscription.message",
            "1",
            {
                **_VIEWER_FIELDS,
                **_BROADCASTER_FIELDS,
                "tier": "3000",
                "message": {"text": "Grüße!", "emotes": None},
                "cumulative_months": 15,
                "streak_months": None,
                "duration_months": 1,
            },
        ),
        (
            "channel.cheer",
            "1",
            {**_ANONYMOUS_FIELDS, **_BROADCASTER_FIELDS, "is_anonymous": True, "message": "Cheer100", "bits": 100},
        ),
        ("stream.offline", "1", dict(_BROADCASTER_FIELDS)),
    ],
)
def test_a_stored_event_is_parsed_again(subscription_type: str, version: str, payload: Mapping[str, object]) -> None:
    event: Final = _parse(subscription_type, version, payload, message_id="stored-1")

    parsed: Final = parse_stored_event(
        kind=event.kind.value, message_id="stored-1", timestamp=_SENT_AT, raw_payload=event.raw_payload
    )

    assert parsed == event


def test_a_stored_hype_train_comes_back_without_its_contributors() -> None:
    payload: Final = {
        **_HYPE_TRAIN_FIELDS,
        "progress": 40,
        "goal": 100,
        "expires_at": "2020-07-15T17:21:03.17106713Z",
    }
    stored: Final = json.dumps({key: value for key, value in payload.items() if key != "top_contributions"})

    parsed: Final = parse_stored_event(
        kind="hype_train_progress", message_id="train-1", timestamp=_SENT_AT, raw_payload=stored
    )

    assert isinstance(parsed, HypeTrainProgressEvent)
    assert (parsed.level, parsed.progress, parsed.top_contributions) == (2, 40, ())


@pytest.mark.parametrize(
    ("kind", "raw_payload"),
    [("unknown", "{}"), ("follow", "not json"), ("follow", "[]"), ("follow", "{}")],
)
def test_a_broken_stored_event_is_an_error(kind: str, raw_payload: str) -> None:
    with pytest.raises(InvalidEventError):
        parse_stored_event(kind=kind, message_id="broken", timestamp=_SENT_AT, raw_payload=raw_payload)


def _offline(message_id: str) -> StreamOfflineEvent:
    return StreamOfflineEvent(message_id=message_id, timestamp=_SENT_AT, broadcaster=_BROADCASTER)


def _follow(message_id: str) -> FollowEvent:
    return FollowEvent(
        message_id=message_id, timestamp=_SENT_AT, broadcaster=_BROADCASTER, user=_VIEWER, followed_at=_SENT_AT
    )


@pytest.mark.asyncio
async def test_the_dispatcher_delivers_events_to_the_handlers_of_their_class() -> None:
    dispatcher: Final = TwitchEventDispatcher()
    follows: Final[list[FollowEvent]] = []
    everything: Final[list[TwitchEvent]] = []

    async def on_follow(event: FollowEvent) -> None:
        follows.append(event)

    async def on_any(event: TwitchEvent) -> None:
        everything.append(event)

    dispatcher.subscribe(FollowEvent, on_follow)
    dispatcher.subscribe(TwitchEvent, on_any)

    assert await dispatcher.publish(_follow("a"))
    assert await dispatcher.publish(_offline("b"))

    assert [event.message_id for event in follows] == ["a"]
    assert [event.message_id for event in everything] == ["a", "b"]


@pytest.mark.asyncio
async def test_subscribing_to_hype_train_events_gets_all_three() -> None:
    dispatcher: Final = TwitchEventDispatcher()
    received: Final[list[TwitchEventKind]] = []

    async def on_hype_train(event: HypeTrainEvent) -> None:
        received.append(event.kind)

    dispatcher.subscribe(HypeTrainEvent, on_hype_train)
    for message_id, (subscription_type, extra) in enumerate(
        [
            (
                "channel.hype_train.begin",
                {
                    "progress": 1,
                    "goal": 2,
                    "expires_at": "2020-07-15T17:21:03Z",
                    "all_time_high_level": 1,
                    "all_time_high_total": 1,
                },
            ),
            ("channel.hype_train.progress", {"progress": 1, "goal": 2, "expires_at": "2020-07-15T17:21:03Z"}),
            (
                "channel.hype_train.end",
                {"ended_at": "2020-07-15T17:21:03Z", "cooldown_ends_at": "2020-07-15T18:21:03Z"},
            ),
        ]
    ):
        await dispatcher.publish(_parse(subscription_type, "2", {**_HYPE_TRAIN_FIELDS, **extra}, str(message_id)))
    await dispatcher.publish(_offline("offline"))

    assert received == [
        TwitchEventKind.HYPE_TRAIN_BEGIN,
        TwitchEventKind.HYPE_TRAIN_PROGRESS,
        TwitchEventKind.HYPE_TRAIN_END,
    ]


@pytest.mark.asyncio
async def test_the_dispatcher_ignores_repeated_deliveries() -> None:
    dispatcher: Final = TwitchEventDispatcher()
    received: Final[list[str]] = []

    async def on_any(event: TwitchEvent) -> None:
        received.append(event.message_id)

    dispatcher.subscribe(TwitchEvent, on_any)

    assert await dispatcher.publish(_follow("a"))
    assert not await dispatcher.publish(_follow("a"))
    assert await dispatcher.publish(_follow("b"))

    assert received == ["a", "b"]


@pytest.mark.asyncio
async def test_the_dispatcher_forgets_the_oldest_message_ids() -> None:
    dispatcher: Final = TwitchEventDispatcher(remembered_message_ids=2)

    for message_id in ("a", "b", "c"):
        assert await dispatcher.publish(_follow(message_id))

    assert not await dispatcher.publish(_follow("c"))
    assert await dispatcher.publish(_follow("a"))


@pytest.mark.asyncio
async def test_a_failing_handler_does_not_keep_the_event_from_the_others() -> None:
    dispatcher: Final = TwitchEventDispatcher()
    received: Final[list[str]] = []

    async def failing(_: TwitchEvent) -> None:
        raise RuntimeError("boom")

    async def on_any(event: TwitchEvent) -> None:
        received.append(event.message_id)

    dispatcher.subscribe(TwitchEvent, failing)
    dispatcher.subscribe(TwitchEvent, on_any)

    assert await dispatcher.publish(_follow("a"))
    assert received == ["a"]


@pytest.mark.asyncio
async def test_unsubscribing_ends_the_delivery() -> None:
    dispatcher: Final = TwitchEventDispatcher()
    received: Final[list[str]] = []

    async def on_any(event: TwitchEvent) -> None:
        received.append(event.message_id)

    unsubscribe: Final = dispatcher.subscribe(TwitchEvent, on_any)
    await dispatcher.publish(_follow("a"))
    unsubscribe()
    unsubscribe()  # Twice is fine.
    await dispatcher.publish(_follow("b"))

    assert received == ["a"]


def test_only_the_subscriptions_with_granted_scopes_are_wanted() -> None:
    granted: Final = {AuthScope.CHANNEL_READ_SUBSCRIPTIONS}

    wanted: Final = wanted_channel_event_subscriptions(lambda scope: scope in granted)

    assert [subscription.type for subscription in wanted] == [
        "channel.subscribe",
        "channel.subscription.message",
        "channel.subscription.gift",
        "stream.offline",
    ]


def test_all_subscriptions_are_wanted_with_all_scopes() -> None:
    assert wanted_channel_event_subscriptions(lambda _: True) == CHANNEL_EVENT_SUBSCRIPTIONS


def test_the_follow_subscription_names_the_broadcaster_as_moderator() -> None:
    follow: Final = next(
        subscription for subscription in CHANNEL_EVENT_SUBSCRIPTIONS if subscription.type == "channel.follow"
    )

    assert follow.version == "2"
    assert follow.condition("1337") == {"broadcaster_user_id": "1337", "moderator_user_id": "1337"}
    assert follow.matches("channel.follow", "2", {"broadcaster_user_id": "1337", "moderator_user_id": "1337"}, "1337")
    assert not follow.matches("channel.follow", "2", {"broadcaster_user_id": "42", "moderator_user_id": "42"}, "1337")
    assert not follow.matches("channel.follow", "1", {"broadcaster_user_id": "1337"}, "1337")
