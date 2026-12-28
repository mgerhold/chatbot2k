"""Tests for `chatbot2k.user_attributes.attributes` (#505, R2): the attributes of subjects from the chat message, from
the (fake) Helix and Discord sources with their caches, from the chat totals and across linked accounts."""

from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from typing import Final
from typing import Optional
from typing import cast

import pytest
from sqlmodel import SQLModel
from twitchAPI.type import AuthScope

from chatbot2k.chat_activity import ChatActivity
from chatbot2k.chat_activity import Chatter
from chatbot2k.chat_activity import ChatterTotal
from chatbot2k.chats.chat import Chat
from chatbot2k.database.engine import Database
from chatbot2k.twitch_events.dispatcher import TwitchEventDispatcher
from chatbot2k.twitch_events.models import FollowEvent
from chatbot2k.twitch_events.models import StreamOnlineEvent
from chatbot2k.twitch_events.models import TwitchUser
from chatbot2k.types.chat_message import ChatMessage
from chatbot2k.types.chat_message import ChatUser
from chatbot2k.types.chat_platform import ChatPlatform
from chatbot2k.types.permission_level import PermissionLevel
from chatbot2k.types.sender_facts import DiscordMemberFacts
from chatbot2k.types.sender_facts import SenderFacts
from chatbot2k.types.sender_facts import TwitchBadgeFacts
from chatbot2k.types.user_info import DiscordUserInfo
from chatbot2k.types.user_info import LoginPlatform
from chatbot2k.types.user_info import UserInfo
from chatbot2k.types.user_info import Viewer
from chatbot2k.user_attributes.attributes import Account
from chatbot2k.user_attributes.attributes import AttributeSource
from chatbot2k.user_attributes.attributes import ScopeStatus
from chatbot2k.user_attributes.attributes import Subject
from chatbot2k.user_attributes.attributes import UserAttributes
from chatbot2k.user_attributes.facts import FactState
from chatbot2k.user_attributes.facts import absent
from chatbot2k.user_attributes.facts import known
from chatbot2k.user_attributes.facts import unavailable
from test.user_attributes_fakes import FakeDiscordMembers
from test.user_attributes_fakes import FakeHelix

_START: Final = datetime(2026, 12, 28, 18, tzinfo=UTC)
_TWITCH_ID: Final = "100"
_DISCORD_ID: Final = "200000000000000001"
_TWITCH: Final = Account(ChatPlatform.TWITCH, _TWITCH_ID)
_DISCORD: Final = Account(ChatPlatform.DISCORD, _DISCORD_ID)
_SUBSCRIBER_BADGES: Final = TwitchBadgeFacts(
    is_broadcaster=False,
    is_moderator=False,
    is_vip=True,
    is_subscriber=True,
    sub_tier=2,
    sub_months=7,
    is_founder=False,
)
_MEMBER: Final = DiscordMemberFacts(
    role_ids=frozenset({"300"}),
    is_administrator=False,
    member_since=datetime(2025, 6, 1, tzinfo=UTC),
    is_booster=True,
)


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
def chat_activity(database: Database, clock: _Clock) -> ChatActivity:
    return ChatActivity(database=database, now=clock)


@pytest.fixture
def helix() -> FakeHelix:
    return FakeHelix()


@pytest.fixture
def discord_members() -> FakeDiscordMembers:
    return FakeDiscordMembers()


@pytest.fixture
def attributes(
    database: Database,
    chat_activity: ChatActivity,
    helix: FakeHelix,
    discord_members: FakeDiscordMembers,
    clock: _Clock,
) -> UserAttributes:
    return UserAttributes(
        database=database, chat_activity=chat_activity, helix=helix, discord_members=discord_members, now=clock
    )


def _message(account: Account, facts: Optional[SenderFacts]) -> ChatMessage:
    return ChatMessage(
        text="Hello",
        sender_name="someone",
        sender_chat=cast(Chat, None),
        sender_permission_level=PermissionLevel.VIEWER,
        meta_data=None,
        sender=ChatUser(account.platform, account.user_id, "someone", "Someone"),
        sender_facts=facts,
    )


def _link(database: Database) -> None:
    database.add_account_link(
        twitch_user_id=_TWITCH_ID,
        twitch_login="viewer_a",
        twitch_display_name="Viewer_A",
        discord_user_id=_DISCORD_ID,
        discord_username="viewer_a",
        discord_display_name="Viewer A",
        linked_at=_START,
    )


# Subjects.


def test_the_subject_of_a_message_has_its_facts_and_the_linked_account(
    attributes: UserAttributes, database: Database
) -> None:
    _link(database)

    subject: Final = attributes.subject_of_message(_message(_DISCORD, _MEMBER))

    assert subject is not None
    assert subject == Subject(account=_DISCORD, linked=_TWITCH, facts=_MEMBER)
    assert attributes.is_linked(subject)
    assert subject.account_on(ChatPlatform.TWITCH) == _TWITCH
    assert attributes.subject_of_message(_message(Account(ChatPlatform.MOCK, "1"), None)) is None


def test_the_subject_of_a_web_viewer() -> None:
    twitch: Final = UserInfo(id=_TWITCH_ID, login="viewer_a", display_name="Viewer_A")
    discord: Final = DiscordUserInfo(id=_DISCORD_ID, username="viewer_a", display_name="Viewer A")

    assert UserAttributes.subject_of_viewer(
        Viewer(logged_in_with=LoginPlatform.DISCORD, twitch=twitch, discord=discord)
    ) == Subject(account=_DISCORD, linked=_TWITCH)
    assert UserAttributes.subject_of_viewer(
        Viewer(logged_in_with=LoginPlatform.TWITCH, twitch=twitch, discord=None)
    ) == Subject(account=_TWITCH)


# Twitch.


@pytest.mark.asyncio
async def test_the_badges_of_the_message_answer_without_asking_twitch(
    attributes: UserAttributes, helix: FakeHelix
) -> None:
    subject: Final = Subject(account=_TWITCH, facts=_SUBSCRIBER_BADGES)

    assert await attributes.is_vip(subject) == known(True)
    assert await attributes.is_twitch_moderator(subject) == known(False)
    assert await attributes.is_subscriber(subject) == known(True)
    assert await attributes.sub_tier(subject) == known(2)
    assert attributes.sub_months(subject) == known(7)
    assert attributes.is_founder(subject) == known(False)
    assert attributes.is_broadcaster(subject) == known(False)
    assert helix.calls == []


@pytest.mark.asyncio
async def test_outside_the_chat_helix_answers_and_is_cached(
    attributes: UserAttributes, helix: FakeHelix, clock: _Clock
) -> None:
    helix.moderators.add(_TWITCH_ID)
    helix.tiers[_TWITCH_ID] = 3
    subject: Final = Subject(account=_TWITCH)

    assert await attributes.is_twitch_moderator(subject) == known(True)
    assert await attributes.is_vip(subject) == known(False)
    assert await attributes.sub_tier(subject) == known(3)
    assert await attributes.is_subscriber(subject) == known(True)
    calls_before: Final = len(helix.calls)
    clock.advance(seconds=59)
    assert await attributes.is_twitch_moderator(subject) == known(True)
    assert len(helix.calls) == calls_before
    # Moderators are fresh for 60 s, VIPs and subscriptions for 10 minutes.
    clock.advance(seconds=1)
    await attributes.is_twitch_moderator(subject)
    await attributes.is_vip(subject)
    assert helix.calls[calls_before:] == [("moderators", _TWITCH_ID)]


@pytest.mark.asyncio
async def test_not_subscribed_is_known_absent(attributes: UserAttributes) -> None:
    subject: Final = Subject(account=_TWITCH)

    assert await attributes.sub_tier(subject) == absent()
    assert await attributes.is_subscriber(subject) == known(False)


@pytest.mark.asyncio
async def test_a_missing_scope_makes_the_value_unavailable(attributes: UserAttributes, helix: FakeHelix) -> None:
    helix.granted_scopes.discard(AuthScope.CHANNEL_READ_VIPS)

    vip: Final = await attributes.is_vip(Subject(account=_TWITCH))

    assert vip == unavailable("the scope channel:read:vips is missing")
    # The badge of a chat message still tells.
    assert await attributes.is_vip(Subject(account=_TWITCH, facts=_SUBSCRIBER_BADGES)) == known(True)


@pytest.mark.asyncio
async def test_while_twitch_is_down_the_last_known_value_counts_for_24_hours(
    attributes: UserAttributes, helix: FakeHelix, clock: _Clock
) -> None:
    helix.follows[_TWITCH_ID] = datetime(2026, 1, 1, tzinfo=UTC)
    subject: Final = Subject(account=_TWITCH)
    assert await attributes.followed_at(subject) == known(datetime(2026, 1, 1, tzinfo=UTC))
    helix.is_down = True

    clock.advance(hours=23)
    last_known: Final = await attributes.followed_at(subject)
    assert last_known.value == datetime(2026, 1, 1, tzinfo=UTC) and last_known.last_known_at == _START
    clock.advance(hours=2)
    assert (await attributes.followed_at(subject)).state == FactState.UNAVAILABLE
    # Without any value before: unavailable right away.
    assert (await attributes.is_twitch_moderator(subject)).state == FactState.UNAVAILABLE


@pytest.mark.asyncio
async def test_follow_events_update_the_follow_date(attributes: UserAttributes, helix: FakeHelix) -> None:
    dispatcher: Final = TwitchEventDispatcher()
    unsubscribe: Final = attributes.subscribe(dispatcher)
    subject: Final = Subject(account=_TWITCH)
    assert await attributes.followed_at(subject) == absent()

    await dispatcher.publish(
        FollowEvent(
            message_id="follow-1",
            timestamp=_START,
            broadcaster=TwitchUser(user_id="1", login="broadcaster", display_name="Broadcaster"),
            user=TwitchUser(user_id=_TWITCH_ID, login="viewer_a", display_name="Viewer_A"),
            followed_at=_START,
        )
    )

    assert await attributes.followed_at(subject) == known(_START)
    assert helix.calls == [("followers", _TWITCH_ID)]
    unsubscribe()


@pytest.mark.asyncio
async def test_the_account_creation_date_is_kept_for_30_days(
    attributes: UserAttributes, helix: FakeHelix, clock: _Clock
) -> None:
    helix.created[_TWITCH_ID] = datetime(2020, 5, 5, tzinfo=UTC)
    subject: Final = Subject(account=_TWITCH)
    await attributes.account_created_at(subject)
    clock.advance(days=29)
    # Not asked again, even though Helix would fail.
    helix.is_down = True

    assert await attributes.account_created_at(subject) == known(datetime(2020, 5, 5, tzinfo=UTC))
    assert helix.calls == [("users", _TWITCH_ID)]


@pytest.mark.asyncio
async def test_sub_months_and_founder_come_from_the_last_message_for_24_hours(
    attributes: UserAttributes, clock: _Clock
) -> None:
    subject: Final = Subject(account=_TWITCH)
    assert attributes.sub_months(subject).state == FactState.UNAVAILABLE

    attributes.record_chat_message(_message(_TWITCH, _SUBSCRIBER_BADGES))
    clock.advance(hours=24)

    months: Final = attributes.sub_months(subject)
    assert (months.value, months.last_known_at) == (7, _START)
    assert attributes.is_founder(subject).value is False
    clock.advance(seconds=1)
    assert attributes.sub_months(subject).state == FactState.UNAVAILABLE
    assert attributes.is_founder(subject).state == FactState.UNAVAILABLE


@pytest.mark.asyncio
async def test_a_message_updates_the_cached_twitch_answers(attributes: UserAttributes, helix: FakeHelix) -> None:
    attributes.record_chat_message(_message(_TWITCH, _SUBSCRIBER_BADGES))
    subject: Final = Subject(account=_TWITCH)

    assert await attributes.is_vip(subject) == known(True)
    assert await attributes.sub_tier(subject) == known(2)
    assert await attributes.is_twitch_moderator(subject) == known(False)
    assert helix.calls == []


def test_the_broadcaster_is_known_from_the_message_only(attributes: UserAttributes) -> None:
    broadcaster: Final = TwitchBadgeFacts(
        is_broadcaster=True,
        is_moderator=False,
        is_vip=False,
        is_subscriber=False,
        sub_tier=None,
        sub_months=None,
        is_founder=False,
    )

    assert attributes.is_broadcaster(Subject(account=_TWITCH, facts=broadcaster)) == known(True)
    assert attributes.is_broadcaster(Subject(account=_TWITCH)).state == FactState.UNAVAILABLE
    assert attributes.is_broadcaster(Subject(account=_DISCORD)) == known(False)


@pytest.mark.asyncio
async def test_twitch_attributes_of_a_discord_user_without_a_link_are_known_absent(
    attributes: UserAttributes, helix: FakeHelix
) -> None:
    subject: Final = Subject(account=_DISCORD, facts=_MEMBER)

    assert await attributes.is_twitch_moderator(subject) == known(False)
    assert await attributes.is_vip(subject) == known(False)
    assert await attributes.sub_tier(subject) == absent()
    assert attributes.sub_months(subject) == absent()
    assert attributes.is_founder(subject) == known(False)
    assert await attributes.followed_at(subject) == absent()
    assert await attributes.account_created_at(subject) == absent()
    assert attributes.chat_total(subject) == absent()
    assert helix.calls == []


@pytest.mark.asyncio
async def test_linked_accounts_share_their_attributes(
    attributes: UserAttributes, database: Database, helix: FakeHelix, discord_members: FakeDiscordMembers
) -> None:
    _link(database)
    helix.vips.add(_TWITCH_ID)
    discord_members.members[_DISCORD_ID] = _MEMBER

    on_discord: Final = attributes.subject_of_account(_DISCORD)
    on_twitch: Final = attributes.subject_of_account(_TWITCH, facts=_SUBSCRIBER_BADGES)

    assert await attributes.is_vip(on_discord) == known(True)
    assert await attributes.discord_member(on_twitch) == known(_MEMBER)


# Chat totals.


@pytest.mark.asyncio
async def test_the_chat_total_comes_from_the_chat_activity(
    attributes: UserAttributes, chat_activity: ChatActivity
) -> None:
    subject: Final = Subject(account=_TWITCH)
    assert attributes.chat_total(subject) == absent()
    await chat_activity.stream_started(
        StreamOnlineEvent(
            message_id="online-1",
            timestamp=_START,
            broadcaster=TwitchUser(user_id="1", login="broadcaster", display_name="Broadcaster"),
            stream_id="stream-1",
            stream_type="live",
            started_at=_START,
        )
    )
    chat_activity.count_message(Chatter(user_id=_TWITCH_ID, login="viewer_a", display_name="Viewer_A"))

    assert attributes.chat_total(subject) == known(
        ChatterTotal(messages=1, streams=1, first_message_at=_START, last_message_at=_START)
    )


# Discord.


@pytest.mark.asyncio
async def test_the_discord_member_from_the_message_from_discord_or_absent(
    attributes: UserAttributes, discord_members: FakeDiscordMembers, clock: _Clock
) -> None:
    assert await attributes.discord_member(Subject(account=_DISCORD, facts=_MEMBER)) == known(_MEMBER)
    assert discord_members.calls == []

    subject: Final = Subject(account=_DISCORD)
    assert await attributes.discord_member(subject) == absent()
    discord_members.members[_DISCORD_ID] = _MEMBER
    clock.advance(minutes=9)
    # Known absent is kept as long as known: 10 minutes.
    assert await attributes.discord_member(subject) == absent()
    clock.advance(minutes=1)
    assert await attributes.discord_member(subject) == known(_MEMBER)
    assert discord_members.calls == [_DISCORD_ID, _DISCORD_ID]


@pytest.mark.asyncio
async def test_discord_unreachable_is_unavailable(
    attributes: UserAttributes, discord_members: FakeDiscordMembers
) -> None:
    discord_members.is_down = True

    member: Final = await attributes.discord_member(Subject(account=_DISCORD))

    assert member == unavailable("the bot isn't connected to Discord")
    assert await attributes.discord_member(Subject(account=_TWITCH)) == absent()


@pytest.mark.asyncio
async def test_a_discord_message_updates_the_cached_member(
    attributes: UserAttributes, discord_members: FakeDiscordMembers
) -> None:
    attributes.record_chat_message(_message(_DISCORD, _MEMBER))

    assert await attributes.discord_member(Subject(account=_DISCORD)) == known(_MEMBER)
    assert discord_members.calls == []


# Scopes and privacy.


def test_the_scope_statuses(attributes: UserAttributes, helix: FakeHelix) -> None:
    helix.granted_scopes.discard(AuthScope.CHANNEL_READ_VIPS)

    assert attributes.scope_statuses() == [
        ScopeStatus(source=AttributeSource.TWITCH_MODERATORS, scope="moderation:read", is_granted=True),
        ScopeStatus(source=AttributeSource.TWITCH_VIPS, scope="channel:read:vips", is_granted=False),
        ScopeStatus(source=AttributeSource.TWITCH_SUBSCRIPTIONS, scope="channel:read:subscriptions", is_granted=True),
        ScopeStatus(source=AttributeSource.TWITCH_FOLLOWERS, scope="moderator:read:followers", is_granted=True),
    ]
    assert attributes.required_scope(AttributeSource.TWITCH_VIPS) == "channel:read:vips"
    assert attributes.required_scope(AttributeSource.TWITCH_USERS) is None
    assert attributes.required_scope(AttributeSource.DISCORD_MEMBERS) is None


@pytest.mark.asyncio
async def test_forget_user_drops_what_is_kept_in_memory(
    attributes: UserAttributes, helix: FakeHelix, discord_members: FakeDiscordMembers
) -> None:
    attributes.record_chat_message(_message(_TWITCH, _SUBSCRIBER_BADGES))
    attributes.record_chat_message(_message(_DISCORD, _MEMBER))

    attributes.forget_user(_TWITCH)
    attributes.forget_user(_DISCORD)

    assert attributes.sub_months(Subject(account=_TWITCH)).state == FactState.UNAVAILABLE
    assert await attributes.is_vip(Subject(account=_TWITCH)) == known(False)
    assert helix.calls == [("vips", _TWITCH_ID)]
    assert await attributes.discord_member(Subject(account=_DISCORD)) == absent()
    assert discord_members.calls == [_DISCORD_ID]
