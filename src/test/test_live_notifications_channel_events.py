"""The EventSub subscriptions for the events of the broadcaster's channel (#338), with fakes for twitchAPI."""

from collections.abc import AsyncIterator
from collections.abc import Iterator
from collections.abc import Mapping
from datetime import UTC
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from typing import Final
from typing import Optional
from typing import cast

import pytest
from sqlmodel import SQLModel
from twitchAPI.object.eventsub import ChannelRaidEvent
from twitchAPI.object.eventsub import StreamOnlineEvent as TwitchStreamOnlineEvent
from twitchAPI.type import AuthScope

from chatbot2k.app_state import AppState
from chatbot2k.channel_connection import ChannelConnectionState
from chatbot2k.database.engine import Database
from chatbot2k.live_notifications import MonitoredStreamsManager
from chatbot2k.live_notifications import _RawNotification  # type: ignore[reportPrivateUsage]
from chatbot2k.twitch_events.dispatcher import TwitchEventDispatcher
from chatbot2k.twitch_events.models import CheerEvent
from chatbot2k.twitch_events.models import RaidEvent
from chatbot2k.twitch_events.models import StreamOnlineEvent
from chatbot2k.twitch_events.models import TwitchEvent

_CALLBACK_URL: Final = "https://bot.example"
_BROADCASTER_ID: Final = "1337"
_BROADCASTER_FIELDS: Final = {
    "broadcaster_user_id": _BROADCASTER_ID,
    "broadcaster_user_login": "cool_user",
    "broadcaster_user_name": "Cool_User",
}


class _FakeEventSub:
    def __init__(self) -> None:
        self.subscribed: list[tuple[str, str, dict[str, str], type]] = []
        self.listened: list[str] = []
        self.unsubscribed: list[str] = []
        self.reactivated: list[tuple[str, type]] = []

    async def _subscribe(
        self, sub_type: str, sub_version: str, condition: dict[str, str], callback: object, event: type
    ) -> str:
        self.subscribed.append((sub_type, sub_version, condition, event))
        return f"new-{sub_type}"

    async def listen_channel_raid(self, callback: object, to_broadcaster_user_id: str) -> str:
        self.listened.append("channel.raid")
        return "raid"

    async def listen_channel_points_custom_reward_redemption_add(
        self, broadcaster_user_id: str, callback: object
    ) -> str:
        self.listened.append("channel.channel_points_custom_reward_redemption.add")
        return "redemptions"

    async def listen_stream_online(self, broadcaster_user_id: str, callback: object) -> str:
        self.listened.append(f"stream.online:{broadcaster_user_id}")
        return "online"

    async def unsubscribe_topic(self, topic: str) -> bool:
        self.unsubscribed.append(topic)
        return True

    def _add_callback(self, c_id: str, callback: object, event: type) -> None:
        self.reactivated.append((c_id, event))

    async def _activate_callback(self, c_id: str) -> None:
        pass

    async def stop(self) -> None:
        pass


class _FakeTwitch:
    def __init__(self, existing: list[SimpleNamespace]) -> None:
        self.existing: Final = existing

    async def get_eventsub_subscriptions(self, target_token: object) -> SimpleNamespace:
        return SimpleNamespace(data=list(self.existing))

    async def get_users(
        self, logins: Optional[list[str]] = None, user_ids: Optional[list[str]] = None
    ) -> AsyncIterator[SimpleNamespace]:
        yield SimpleNamespace(id=_BROADCASTER_ID, login="cool_user", display_name="Cool_User")

    async def get_streams(self, user_id: list[str]) -> AsyncIterator[SimpleNamespace]:
        yield SimpleNamespace(title="Title", game_name="Game", thumbnail_url="https://example.com/thumbnail.jpg")

    async def close(self) -> None:
        pass


class _FakeConnection:
    def __init__(self, scopes: set[AuthScope]) -> None:
        self.scopes: Final = scopes

    def status(self) -> SimpleNamespace:
        return SimpleNamespace(state=ChannelConnectionState.CONNECTED)

    def has_scope(self, scope: AuthScope) -> bool:
        return scope in self.scopes


def _existing(id_: str, type_: str, version: str, condition: dict[str, str]) -> SimpleNamespace:
    return SimpleNamespace(
        id=id_,
        type=type_,
        version=version,
        status="enabled",
        transport={"method": "webhook", "callback": f"{_CALLBACK_URL}/callback"},
        condition=condition,
    )


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield database


class _Setup:
    def __init__(self, database: Database, scopes: set[AuthScope], existing: list[SimpleNamespace]) -> None:
        self.eventsub: Final = _FakeEventSub()
        self.dispatcher: Final = TwitchEventDispatcher()
        self.received: Final[list[TwitchEvent]] = []
        self.live_events: Final[list[object]] = []
        self.raids: Final[list[ChannelRaidEvent]] = []
        app_state: Final = SimpleNamespace(
            config=SimpleNamespace(
                ignore_existing_subscriptions=False,
                twitch_eventsub_public_url=_CALLBACK_URL,
                twitch_channel="Cool_User",
            ),
            database=database,
            channel_connection=_FakeConnection(scopes),
            twitch_events=self.dispatcher,
        )

        async def on_event(event: TwitchEvent) -> None:
            self.received.append(event)

        self.dispatcher.subscribe(TwitchEvent, on_event)

        async def on_live(event: object) -> None:
            self.live_events.append(event)

        async def on_raid(event: ChannelRaidEvent) -> None:
            self.raids.append(event)

        async def on_redemption(_: object) -> None:
            pass

        self.manager: Final = MonitoredStreamsManager(
            cast(Any, _FakeTwitch(existing)),
            cast(Any, self.eventsub),
            on_live,
            on_raid,
            on_redemption,
            cast(AppState, app_state),
            MonitoredStreamsManager._Passkey(),  # type: ignore[reportPrivateUsage]
        )

    async def setup_subscriptions(self) -> None:
        await self.manager._setup_subscriptions(initial_startup=True)  # type: ignore[reportPrivateUsage]

    async def deliver(self, event: object) -> None:
        await self.manager._enqueue_event(cast(Any, event))  # type: ignore[reportPrivateUsage]
        await self.manager._event_queue.join()  # type: ignore[reportPrivateUsage]


def _metadata(message_id: str, subscription_type: str, version: str) -> dict[str, str]:
    return {
        "message_id": message_id,
        "message_type": "notification",
        "message_timestamp": datetime.now(UTC).isoformat(),
        "subscription_type": subscription_type,
        "subscription_version": version,
    }


def _subscription(subscription_type: str, version: str) -> dict[str, object]:
    return {
        "id": "sub",
        "type": subscription_type,
        "version": version,
        "status": "enabled",
        "cost": 0,
        "condition": {},
        "transport": {},
        "created_at": "2026-12-20T18:00:00Z",
    }


def _notification(
    cls: type, message_id: str, subscription_type: str, version: str, event: Mapping[str, object]
) -> object:
    # As twitchAPI builds the event object from the request body.
    return cls(
        subscription=_subscription(subscription_type, version),
        metadata=_metadata(message_id, subscription_type, version),
        event=event,
    )


@pytest.mark.asyncio
async def test_subscribes_only_to_the_events_whose_scope_was_granted(database: Database) -> None:
    setup: Final = _Setup(database, {AuthScope.BITS_READ}, existing=[])
    try:
        await setup.setup_subscriptions()

        assert setup.eventsub.subscribed == [
            ("channel.cheer", "1", {"broadcaster_user_id": _BROADCASTER_ID}, _RawNotification),
            ("stream.offline", "1", {"broadcaster_user_id": _BROADCASTER_ID}, _RawNotification),
        ]
        # The existing subscriptions stay as they were.
        assert setup.eventsub.listened == [
            "channel.raid",
            "channel.channel_points_custom_reward_redemption.add",
            f"stream.online:{_BROADCASTER_ID}",
        ]
    finally:
        await setup.manager.close()


@pytest.mark.asyncio
async def test_all_events_with_all_scopes(database: Database) -> None:
    setup: Final = _Setup(
        database,
        {
            AuthScope.MODERATOR_READ_FOLLOWERS,
            AuthScope.CHANNEL_READ_SUBSCRIPTIONS,
            AuthScope.BITS_READ,
            AuthScope.CHANNEL_READ_HYPE_TRAIN,
        },
        existing=[],
    )
    try:
        await setup.setup_subscriptions()

        assert [(type_, version) for type_, version, _, _ in setup.eventsub.subscribed] == [
            ("channel.follow", "2"),
            ("channel.subscribe", "1"),
            ("channel.subscription.message", "1"),
            ("channel.subscription.gift", "1"),
            ("channel.cheer", "1"),
            ("channel.hype_train.begin", "2"),
            ("channel.hype_train.progress", "2"),
            ("channel.hype_train.end", "2"),
            ("stream.offline", "1"),
        ]
        assert setup.eventsub.subscribed[0][2] == {
            "broadcaster_user_id": _BROADCASTER_ID,
            "moderator_user_id": _BROADCASTER_ID,
        }
    finally:
        await setup.manager.close()


@pytest.mark.asyncio
async def test_existing_subscriptions_are_reactivated_and_outdated_ones_replaced(database: Database) -> None:
    setup: Final = _Setup(
        database,
        {AuthScope.CHANNEL_READ_HYPE_TRAIN},
        existing=[
            _existing("offline", "stream.offline", "1", {"broadcaster_user_id": _BROADCASTER_ID}),
            _existing("hype-v1", "channel.hype_train.begin", "1", {"broadcaster_user_id": _BROADCASTER_ID}),
            _existing("progress", "channel.hype_train.progress", "2", {"broadcaster_user_id": _BROADCASTER_ID}),
            _existing("other-channel", "channel.hype_train.end", "2", {"broadcaster_user_id": "42"}),
        ],
    )
    try:
        await setup.setup_subscriptions()

        assert setup.eventsub.reactivated == [("offline", _RawNotification), ("progress", _RawNotification)]
        assert setup.eventsub.unsubscribed == ["hype-v1", "other-channel"]
        assert [(type_, version) for type_, version, _, _ in setup.eventsub.subscribed] == [
            ("channel.hype_train.begin", "2"),
            ("channel.hype_train.end", "2"),
        ]
    finally:
        await setup.manager.close()


@pytest.mark.asyncio
async def test_channel_events_reach_the_dispatcher_once(database: Database) -> None:
    setup: Final = _Setup(database, set(), existing=[])
    cheer: Final = {
        "is_anonymous": False,
        "user_id": "1234",
        "user_login": "cool_viewer",
        "user_name": "Cool_Viewer",
        **_BROADCASTER_FIELDS,
        "message": "Cheer100",
        "bits": 100,
    }
    try:
        await setup.deliver(_notification(_RawNotification, "m-1", "channel.cheer", "1", cheer))
        # Twitch sends it again.
        await setup.deliver(_notification(_RawNotification, "m-1", "channel.cheer", "1", cheer))

        assert len(setup.received) == 1
        event: Final = setup.received[0]
        assert isinstance(event, CheerEvent)
        assert (event.message_id, event.bits) == ("m-1", 100)
    finally:
        await setup.manager.close()


@pytest.mark.asyncio
async def test_stream_online_and_raids_of_the_own_channel_also_reach_the_dispatcher(database: Database) -> None:
    setup: Final = _Setup(database, set(), existing=[])
    online: Final = {"id": "9001", "type": "live", "started_at": "2026-12-20T18:00:00Z"}
    try:
        await setup.deliver(
            _notification(TwitchStreamOnlineEvent, "own", "stream.online", "1", {**online, **_BROADCASTER_FIELDS})
        )
        await setup.deliver(
            _notification(
                TwitchStreamOnlineEvent,
                "monitored",
                "stream.online",
                "1",
                {
                    **online,
                    "broadcaster_user_id": "42",
                    "broadcaster_user_login": "other",
                    "broadcaster_user_name": "Other",
                },
            )
        )
        await setup.deliver(
            _notification(
                ChannelRaidEvent,
                "raid",
                "channel.raid",
                "1",
                {
                    "from_broadcaster_user_id": "42",
                    "from_broadcaster_user_login": "other",
                    "from_broadcaster_user_name": "Other",
                    "to_broadcaster_user_id": _BROADCASTER_ID,
                    "to_broadcaster_user_login": "cool_user",
                    "to_broadcaster_user_name": "Cool_User",
                    "viewers": 12,
                },
            )
        )

        # The live notifications and shoutouts work as before.
        assert len(setup.live_events) == 2
        assert len(setup.raids) == 1
        assert [type(event) for event in setup.received] == [StreamOnlineEvent, RaidEvent]
        online_event: Final = setup.received[0]
        assert isinstance(online_event, StreamOnlineEvent)
        assert online_event.stream_id == "9001"
        raid: Final = setup.received[1]
        assert isinstance(raid, RaidEvent)
        assert raid.user is not None
        assert (raid.user.login, raid.viewers) == ("other", 12)
    finally:
        await setup.manager.close()
