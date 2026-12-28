"""Tests for `chatbot2k.chat_activity`: the chat messages counted per stream and viewer (#366), in memory and stored,
and what counts at all."""

import asyncio
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from typing import Any
from typing import Final
from typing import Optional
from typing import cast
from unittest.mock import MagicMock

import pytest
from sqlmodel import Session
from sqlmodel import SQLModel
from sqlmodel import select
from twitchAPI.chat import ChatMessage as TwitchChatMessage

from chatbot2k.chat_activity import CHAT_ACTIVITY_RETENTION_DAYS
from chatbot2k.chat_activity import CHAT_TOTALS_RETENTION_DAYS
from chatbot2k.chat_activity import ChatActivity
from chatbot2k.chat_activity import Chatter
from chatbot2k.chat_activity import ChatterCount
from chatbot2k.chat_activity import ChatterTotal
from chatbot2k.chat_activity import LiveStream
from chatbot2k.chat_activity import StreamChatActivity
from chatbot2k.chat_activity import twitch_chatter_of
from chatbot2k.chats.chat import Chat
from chatbot2k.database.engine import Database
from chatbot2k.database.tables import TwitchStream
from chatbot2k.models.twitch_chat_message_metadata import TwitchChatMessageMetadata
from chatbot2k.twitch_events.dispatcher import TwitchEventDispatcher
from chatbot2k.twitch_events.models import StreamOfflineEvent
from chatbot2k.twitch_events.models import StreamOnlineEvent
from chatbot2k.twitch_events.models import TwitchUser
from chatbot2k.types.chat_message import ChatMessage
from chatbot2k.types.chat_platform import ChatPlatform
from chatbot2k.types.permission_level import PermissionLevel

_START: Final = datetime(2026, 12, 26, 18, 0, tzinfo=UTC)
_BROADCASTER: Final = TwitchUser(user_id="1", login="broadcaster", display_name="Broadcaster")
_ALICE: Final = Chatter(user_id="10", login="alice", display_name="Alice")
_BOB: Final = Chatter(user_id="11", login="bob", display_name="bob")
_CAROL: Final = Chatter(user_id="12", login="carol", display_name="Carol")
_BOT_ID: Final = "99"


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


def _online(stream_id: str = "stream-1", *, at: datetime = _START) -> StreamOnlineEvent:
    return StreamOnlineEvent(
        message_id=f"online-{stream_id}",
        timestamp=at,
        broadcaster=_BROADCASTER,
        stream_id=stream_id,
        stream_type="live",
        started_at=at,
    )


def _offline(at: datetime, stream_id: str = "stream-1") -> StreamOfflineEvent:
    return StreamOfflineEvent(message_id=f"offline-{stream_id}", timestamp=at, broadcaster=_BROADCASTER)


def _count(activity: ChatActivity, chatter: Chatter, times: int = 1) -> None:
    for _ in range(times):
        activity.count_message(chatter)


def _twitch_message(
    *, user_id: str = "10", login: str = "alice", display_name: str = "Alice", custom_reward_id: Optional[str] = None
) -> ChatMessage:
    """A chat message with a real twitchAPI message, built from the parsed IRC data of a PRIVMSG."""
    tags: dict[str, Any] = {
        "display-name": display_name,
        "id": "message-id",
        "mod": "0",
        "tmi-sent-ts": "1766000000000",
        "user-id": user_id,
    }
    if custom_reward_id is not None:
        tags["custom-reward-id"] = custom_reward_id
    message: Final = TwitchChatMessage(
        MagicMock(),
        {
            "tags": tags,
            "source": {"nick": login, "host": f"{login}@{login}.tmi.twitch.tv"},
            "command": {"command": "PRIVMSG", "channel": "#broadcaster"},
            "parameters": "Hello!",
        },
    )
    return ChatMessage(
        text=message.text,
        sender_name=login,
        sender_chat=cast(Chat, MagicMock()),
        sender_permission_level=PermissionLevel.VIEWER,
        meta_data=TwitchChatMessageMetadata(message=message),
    )


# What counts.


def test_a_twitch_chat_message_counts_for_its_sender() -> None:
    assert twitch_chatter_of(_twitch_message(), bot_user_id=_BOT_ID) == _ALICE


def test_the_bots_own_messages_dont_count() -> None:
    assert twitch_chatter_of(_twitch_message(user_id=_BOT_ID, login="bot"), bot_user_id=_BOT_ID) is None


def test_the_text_input_of_a_redemption_doesnt_count() -> None:
    assert twitch_chatter_of(_twitch_message(custom_reward_id="reward-1"), bot_user_id=_BOT_ID) is None


def test_other_platforms_dont_count() -> None:
    discord_message: Final = _twitch_message()._replace(meta_data=object())
    assert twitch_chatter_of(discord_message, bot_user_id=_BOT_ID) is None


# Messages since a time.


def test_messages_since_counts_all_viewers_from_the_time_on(activity: ChatActivity, clock: _Clock) -> None:
    _count(activity, _ALICE)
    clock.advance(minutes=1)
    middle: Final = clock.now
    _count(activity, _BOB)
    clock.advance(minutes=1)
    _count(activity, _ALICE)

    assert activity.messages_since(_START - timedelta(seconds=1)) == 3
    assert activity.messages_since(middle) == 2
    assert activity.messages_since(clock.now + timedelta(seconds=1)) == 0


def test_messages_since_also_counts_while_no_stream_is_live(activity: ChatActivity, database: Database) -> None:
    _count(activity, _ALICE, 2)

    assert activity.messages_since(_START) == 2
    assert activity.top_chatters(3) == []
    assert database.get_latest_twitch_stream() is None


def test_messages_since_forgets_messages_older_than_its_window(database: Database, clock: _Clock) -> None:
    activity: Final = ChatActivity(database=database, now=clock, messages_since_window=timedelta(hours=1))
    _count(activity, _ALICE)
    clock.advance(minutes=50)
    _count(activity, _BOB)
    clock.advance(minutes=20)

    assert activity.messages_since(_START - timedelta(days=1)) == 1


def test_messages_since_stays_sorted_when_the_clock_goes_back(activity: ChatActivity, clock: _Clock) -> None:
    _count(activity, _ALICE)
    clock.advance(seconds=-5)
    _count(activity, _BOB)

    assert activity.messages_since(_START) == 2


# Per stream.


@pytest.mark.asyncio
async def test_top_chatters_of_the_current_stream(activity: ChatActivity, clock: _Clock) -> None:
    await activity.stream_started(_online())
    _count(activity, _BOB, 2)
    _count(activity, _ALICE, 3)
    _count(activity, _CAROL, 2)

    assert activity.top_chatters(2) == [
        ChatterCount(user=_ALICE, messages=3),
        # A tie: by display name, case-insensitively.
        ChatterCount(user=_BOB, messages=2),
    ]
    assert activity.top_chatters(0) == []
    assert len(activity.top_chatters(10)) == 3
    assert activity.current_or_last_stream() == StreamChatActivity(started_at=_START, ended_at=None, messages=7)


@pytest.mark.asyncio
async def test_a_viewers_latest_names_are_kept(activity: ChatActivity, database: Database) -> None:
    await activity.stream_started(_online())
    _count(activity, _ALICE)
    renamed: Final = Chatter(user_id=_ALICE.user_id, login="alice2", display_name="Alice2")
    _count(activity, renamed)

    assert activity.top_chatters(1) == [ChatterCount(user=renamed, messages=2)]
    activity.persist()
    stream: Final = database.get_latest_twitch_stream()
    assert stream is not None and stream.id is not None
    assert [row.user_login for row in database.get_twitch_chatter_counts(stream_id=stream.id)] == ["alice2"]


@pytest.mark.asyncio
async def test_messages_before_the_stream_dont_count_in_it(activity: ChatActivity) -> None:
    _count(activity, _ALICE, 5)
    await activity.stream_started(_online())
    _count(activity, _BOB)

    assert activity.top_chatters(5) == [ChatterCount(user=_BOB, messages=1)]


@pytest.mark.asyncio
async def test_the_counts_are_stored_only_when_persisted(
    activity: ChatActivity, database: Database, clock: _Clock
) -> None:
    await activity.stream_started(_online())
    _count(activity, _ALICE, 2)
    stream: Final = database.get_latest_twitch_stream()
    assert stream is not None and stream.id is not None
    assert database.get_twitch_chatter_counts(stream_id=stream.id) == []

    activity.persist()

    rows: Final = database.get_twitch_chatter_counts(stream_id=stream.id)
    assert [(row.user_id, row.message_count) for row in rows] == [(_ALICE.user_id, 2)]
    stored: Final = database.get_latest_twitch_stream()
    assert stored is not None and stored.message_count == 2


@pytest.mark.asyncio
async def test_the_end_of_the_stream_stores_it_and_top_chatters_then_name_the_last_stream(
    activity: ChatActivity, database: Database, clock: _Clock
) -> None:
    await activity.stream_started(_online())
    _count(activity, _ALICE)
    _count(activity, _BOB, 2)
    clock.advance(hours=2)
    await activity.stream_ended(_offline(clock.now))
    # Chat after the stream doesn't change the last stream.
    _count(activity, _CAROL, 5)

    assert activity.top_chatters(5) == [ChatterCount(user=_BOB, messages=2), ChatterCount(user=_ALICE, messages=1)]
    assert activity.current_or_last_stream() == StreamChatActivity(
        started_at=_START, ended_at=_START + timedelta(hours=2), messages=3
    )
    assert database.get_open_twitch_streams() == []


@pytest.mark.asyncio
async def test_the_stream_events_come_from_the_dispatcher(activity: ChatActivity, clock: _Clock) -> None:
    dispatcher: Final = TwitchEventDispatcher()
    unsubscribe: Final = activity.subscribe(dispatcher)
    await dispatcher.publish(_online())
    _count(activity, _ALICE)
    clock.advance(hours=1)
    await dispatcher.publish(_offline(clock.now))
    unsubscribe()
    await dispatcher.publish(_online("stream-2"))

    last: Final = activity.current_or_last_stream()
    assert last is not None and last.ended_at == clock.now


@pytest.mark.asyncio
async def test_a_repeated_stream_online_keeps_counting(activity: ChatActivity, database: Database) -> None:
    await activity.stream_started(_online())
    _count(activity, _ALICE)
    await activity.stream_started(_online())
    _count(activity, _ALICE)

    assert activity.top_chatters(1) == [ChatterCount(user=_ALICE, messages=2)]
    assert len(database.get_open_twitch_streams()) == 1


@pytest.mark.asyncio
async def test_a_missed_stream_offline_ends_the_stream_at_its_last_message(
    activity: ChatActivity, database: Database, clock: _Clock
) -> None:
    await activity.stream_started(_online())
    clock.advance(hours=1)
    _count(activity, _ALICE)
    last_message_at: Final = clock.now
    clock.advance(days=1)

    await activity.stream_started(_online("stream-2", at=clock.now))

    open_streams: Final = database.get_open_twitch_streams()
    assert [stream.twitch_stream_id for stream in open_streams] == ["stream-2"]
    assert activity.top_chatters(1) == []
    first: Final = next(stream for stream in _all_streams(database) if stream.twitch_stream_id == "stream-1")
    assert first.ended_at is not None and first.ended_at.replace(tzinfo=UTC) == last_message_at
    assert first.message_count == 1


def _all_streams(database: Database) -> list[TwitchStream]:
    with Session(database._engine) as session:  # type: ignore[reportPrivateUsage]
        return list(session.exec(select(TwitchStream)).all())


# Restarts.


@pytest.mark.asyncio
async def test_a_restart_during_the_stream_counts_on(database: Database, clock: _Clock) -> None:
    before: Final = ChatActivity(database=database, now=clock)
    await before.stream_started(_online())
    _count(before, _ALICE, 2)
    before.persist()
    # Lost: counted after the counts were stored last, before the crash.
    _count(before, _BOB)

    clock.advance(minutes=5)
    after: Final = ChatActivity(database=database, now=clock)
    _count(after, _ALICE)

    assert after.top_chatters(5) == [ChatterCount(user=_ALICE, messages=3)]
    assert after.current_or_last_stream() == StreamChatActivity(started_at=_START, ended_at=None, messages=3)
    # The times of the messages weren't stored: only the one since the restart counts.
    assert after.messages_since(_START) == 1


@pytest.mark.asyncio
async def test_a_stream_without_an_end_from_long_ago_is_ended_at_startup(database: Database, clock: _Clock) -> None:
    before: Final = ChatActivity(database=database, now=clock)
    await before.stream_started(_online())
    clock.advance(minutes=30)
    _count(before, _ALICE)
    before.persist()

    clock.advance(days=3)
    after: Final = ChatActivity(database=database, now=clock)
    _count(after, _BOB)

    assert database.get_open_twitch_streams() == []
    assert after.top_chatters(5) == [ChatterCount(user=_ALICE, messages=1)]
    last: Final = after.current_or_last_stream()
    assert last == StreamChatActivity(started_at=_START, ended_at=_START + timedelta(minutes=30), messages=1)


# The live check at startup.


def _twitch_reports(live: Optional[LiveStream]) -> Callable[[], Awaitable[Optional[LiveStream]]]:
    async def fetch() -> Optional[LiveStream]:
        return live

    return fetch


@pytest.mark.asyncio
async def test_a_stream_that_started_while_the_bot_was_down_is_counted_from_startup_on(
    activity: ChatActivity, database: Database, clock: _Clock
) -> None:
    started_at: Final = _START - timedelta(hours=1)
    await activity.check_live_stream(_twitch_reports(LiveStream(stream_id="stream-1", started_at=started_at)))
    _count(activity, _ALICE)

    assert activity.current_or_last_stream() == StreamChatActivity(started_at=started_at, ended_at=None, messages=1)
    assert [stream.twitch_stream_id for stream in database.get_open_twitch_streams()] == ["stream-1"]
    # The `stream.online` that may still come in for it changes nothing.
    await activity.stream_started(_online(at=started_at))
    assert activity.top_chatters(1) == [ChatterCount(user=_ALICE, messages=1)]


@pytest.mark.asyncio
async def test_the_live_check_keeps_the_open_stream_if_twitch_reports_it(database: Database, clock: _Clock) -> None:
    before: Final = ChatActivity(database=database, now=clock)
    await before.stream_started(_online())
    _count(before, _ALICE)
    before.persist()

    after: Final = ChatActivity(database=database, now=clock)
    await after.check_live_stream(_twitch_reports(LiveStream(stream_id="stream-1", started_at=_START)))

    assert after.top_chatters(1) == [ChatterCount(user=_ALICE, messages=1)]
    assert len(database.get_open_twitch_streams()) == 1


@pytest.mark.asyncio
async def test_the_live_check_ends_the_open_stream_if_twitch_reports_a_newer_one(
    database: Database, clock: _Clock
) -> None:
    before: Final = ChatActivity(database=database, now=clock)
    await before.stream_started(_online())
    clock.advance(minutes=10)
    _count(before, _ALICE)
    last_message_at: Final = clock.now
    before.persist()

    clock.advance(hours=5)
    after: Final = ChatActivity(database=database, now=clock)
    newer: Final = LiveStream(stream_id="stream-2", started_at=clock.now - timedelta(hours=1))
    await after.check_live_stream(_twitch_reports(newer))

    assert [stream.twitch_stream_id for stream in database.get_open_twitch_streams()] == ["stream-2"]
    first: Final = next(stream for stream in _all_streams(database) if stream.twitch_stream_id == "stream-1")
    assert first.ended_at is not None and first.ended_at.replace(tzinfo=UTC) == last_message_at
    assert after.top_chatters(1) == []


@pytest.mark.asyncio
async def test_the_live_check_keeps_a_stream_that_just_started_while_twitch_reports_the_channel_offline(
    activity: ChatActivity, database: Database, clock: _Clock
) -> None:
    await activity.stream_started(_online())
    clock.advance(minutes=5)

    await activity.check_live_stream(_twitch_reports(None))

    assert len(database.get_open_twitch_streams()) == 1


@pytest.mark.asyncio
async def test_the_live_check_ends_an_older_open_stream_while_twitch_reports_the_channel_offline(
    database: Database, clock: _Clock
) -> None:
    before: Final = ChatActivity(database=database, now=clock)
    await before.stream_started(_online())
    clock.advance(minutes=30)
    _count(before, _ALICE)
    last_message_at: Final = clock.now
    before.persist()

    # The bot was down when the stream ended (it missed `stream.offline`).
    clock.advance(hours=2)
    after: Final = ChatActivity(database=database, now=clock)
    version: Final = after.stream_changes.version
    await after.check_live_stream(_twitch_reports(None))

    assert database.get_open_twitch_streams() == []
    stream: Final = _all_streams(database)[0]
    assert stream.ended_at is not None and stream.ended_at.replace(tzinfo=UTC) == last_message_at
    assert after.stream_changes.version != version


@pytest.mark.asyncio
async def test_starting_and_ending_a_stream_notify_the_stream_changes(activity: ChatActivity, clock: _Clock) -> None:
    versions: Final = [activity.stream_changes.version]
    await activity.stream_started(_online())
    versions.append(activity.stream_changes.version)
    # The same stream again changes nothing.
    await activity.stream_started(_online())
    versions.append(activity.stream_changes.version)
    clock.advance(hours=1)
    await activity.stream_ended(_offline(clock.now))
    versions.append(activity.stream_changes.version)

    assert versions == [0, 1, 1, 2]


@pytest.mark.asyncio
async def test_a_failing_live_check_logs_a_warning_and_changes_nothing(
    activity: ChatActivity, database: Database, caplog: pytest.LogCaptureFixture
) -> None:
    async def fail() -> Optional[LiveStream]:
        raise ConnectionError("Twitch is unreachable")

    await activity.check_live_stream(fail)

    assert [record.levelname for record in caplog.records if record.name == "chatbot2k.chat_activity"] == ["WARNING"]
    assert database.get_open_twitch_streams() == []
    _count(activity, _ALICE)
    assert activity.messages_since(_START) == 1


# Storing in the background.


@pytest.mark.asyncio
async def test_run_stores_the_counts_regularly_and_when_it_stops(activity: ChatActivity, database: Database) -> None:
    await activity.stream_started(_online())
    task: Final = asyncio.create_task(activity.run(persist_interval_seconds=0.01, purge_interval_seconds=3600))
    _count(activity, _ALICE)
    for _ in range(100):
        await asyncio.sleep(0.01)
        stream = database.get_latest_twitch_stream()
        if stream is not None and stream.message_count == 1:
            break
    else:
        pytest.fail("The counts weren't stored.")

    _count(activity, _ALICE)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    stored: Final = database.get_latest_twitch_stream()
    assert stored is not None and stored.message_count == 2


# Personal data.


@pytest.mark.asyncio
async def test_forgetting_a_viewer_deletes_their_counts_but_not_the_total(
    activity: ChatActivity, database: Database, clock: _Clock
) -> None:
    await activity.stream_started(_online())
    _count(activity, _ALICE, 2)
    activity.persist()
    _count(activity, _ALICE)
    _count(activity, _BOB)

    assert activity.forget_viewer(_ALICE.user_id)
    activity.persist()

    assert activity.top_chatters(5) == [ChatterCount(user=_BOB, messages=1)]
    assert database.get_twitch_chatter_counts_by_user(user_id=_ALICE.user_id) == []
    stream: Final = database.get_latest_twitch_stream()
    assert stream is not None and stream.message_count == 4
    assert not activity.forget_viewer(_ALICE.user_id)


@pytest.mark.asyncio
async def test_forgetting_a_viewer_counted_only_in_memory(activity: ChatActivity) -> None:
    await activity.stream_started(_online())
    _count(activity, _ALICE)

    assert activity.forget_viewer(_ALICE.user_id)
    assert activity.top_chatters(5) == []


@pytest.mark.asyncio
async def test_purge_deletes_the_counts_after_the_retention(
    activity: ChatActivity, database: Database, clock: _Clock
) -> None:
    await activity.stream_started(_online())
    _count(activity, _ALICE)
    clock.advance(hours=1)
    _count(activity, _BOB)
    await activity.stream_ended(_offline(clock.now))

    clock.now = _START + timedelta(days=CHAT_ACTIVITY_RETENTION_DAYS, minutes=30)
    assert activity.purge() == 1

    assert activity.top_chatters(5) == [ChatterCount(user=_BOB, messages=1)]
    # The anonymous total stays.
    last: Final = activity.current_or_last_stream()
    assert last is not None and last.messages == 2


# The all-time totals (#593).

_TWITCH: Final = ChatPlatform.TWITCH


@pytest.mark.asyncio
async def test_the_total_adds_up_the_messages_and_streams(activity: ChatActivity, clock: _Clock) -> None:
    await activity.stream_started(_online("stream-1"))
    _count(activity, _ALICE, 2)
    clock.advance(hours=1)
    _count(activity, _BOB)
    await activity.stream_ended(_offline(clock.now, "stream-1"))
    clock.advance(days=1)
    # Messages while no stream is live don't count.
    _count(activity, _ALICE)
    await activity.stream_started(_online("stream-2", at=clock.now))
    clock.advance(minutes=10)
    _count(activity, _ALICE, 3)

    assert activity.chatter_total(_TWITCH, _ALICE.user_id) == ChatterTotal(
        messages=5, streams=2, first_message_at=_START, last_message_at=clock.now
    )
    assert activity.total_messages(_TWITCH, _ALICE.user_id) == 5
    assert activity.chatter_total(_TWITCH, _BOB.user_id) == ChatterTotal(
        messages=1, streams=1, first_message_at=_START + timedelta(hours=1), last_message_at=_START + timedelta(hours=1)
    )
    assert activity.chatter_total(_TWITCH, _CAROL.user_id) is None
    assert activity.total_messages(_TWITCH, _CAROL.user_id) == 0


@pytest.mark.asyncio
async def test_only_twitch_counts_in_the_totals(activity: ChatActivity) -> None:
    await activity.stream_started(_online())
    _count(activity, _ALICE)

    assert activity.chatter_total(ChatPlatform.DISCORD, _ALICE.user_id) is None
    assert activity.total_messages(ChatPlatform.DISCORD, _ALICE.user_id) == 0


@pytest.mark.asyncio
async def test_the_total_is_stored_with_the_counts_and_keeps_the_latest_names(
    activity: ChatActivity, database: Database, clock: _Clock
) -> None:
    await activity.stream_started(_online())
    _count(activity, _ALICE)
    assert database.get_chatter_total(platform="TWITCH", user_id=_ALICE.user_id) is None
    activity.persist()
    clock.advance(minutes=1)
    activity.count_message(Chatter(user_id=_ALICE.user_id, login="alice2", display_name="Alice2"))
    activity.persist()
    # Storing again without new messages adds nothing.
    activity.persist()

    stored: Final = database.get_chatter_total(platform="TWITCH", user_id=_ALICE.user_id)
    assert stored is not None
    assert (stored.user_login, stored.user_display_name, stored.message_count, stored.stream_count) == (
        "alice2",
        "Alice2",
        2,
        1,
    )
    assert activity.chatter_total(_TWITCH, _ALICE.user_id) == ChatterTotal(
        messages=2, streams=1, first_message_at=_START, last_message_at=_START + timedelta(minutes=1)
    )


@pytest.mark.asyncio
async def test_a_restart_during_the_stream_doesnt_count_the_stream_again(database: Database, clock: _Clock) -> None:
    before: Final = ChatActivity(database=database, now=clock)
    await before.stream_started(_online())
    _count(before, _ALICE, 2)
    before.persist()

    clock.advance(minutes=5)
    after: Final = ChatActivity(database=database, now=clock)
    _count(after, _ALICE)
    after.persist()

    assert after.chatter_total(_TWITCH, _ALICE.user_id) == ChatterTotal(
        messages=3, streams=1, first_message_at=_START, last_message_at=clock.now
    )


@pytest.mark.asyncio
async def test_forgetting_a_viewer_deletes_their_total_stored_and_in_memory(
    activity: ChatActivity, database: Database
) -> None:
    await activity.stream_started(_online())
    _count(activity, _ALICE)
    activity.persist()
    _count(activity, _ALICE)

    assert activity.forget_viewer(_ALICE.user_id)

    assert activity.chatter_total(_TWITCH, _ALICE.user_id) is None
    assert database.get_chatter_total(platform="TWITCH", user_id=_ALICE.user_id) is None
    # A new message starts again from zero, in a stream that counts again.
    _count(activity, _ALICE)
    total: Final = activity.chatter_total(_TWITCH, _ALICE.user_id)
    assert total is not None and (total.messages, total.streams) == (1, 1)


@pytest.mark.asyncio
async def test_purge_deletes_the_totals_after_twelve_months_without_a_message(
    activity: ChatActivity, clock: _Clock
) -> None:
    await activity.stream_started(_online("stream-1"))
    _count(activity, _ALICE)
    _count(activity, _BOB)
    await activity.stream_ended(_offline(clock.now, "stream-1"))
    clock.advance(days=200)
    await activity.stream_started(_online("stream-2", at=clock.now))
    _count(activity, _BOB)
    await activity.stream_ended(_offline(clock.now, "stream-2"))

    clock.now = _START + timedelta(days=CHAT_TOTALS_RETENTION_DAYS, minutes=1)
    # The three counts per stream (older than their retention) and Alice's total.
    assert activity.purge() == 3 + 1

    assert activity.chatter_total(_TWITCH, _ALICE.user_id) is None
    bob: Final = activity.chatter_total(_TWITCH, _BOB.user_id)
    assert bob is not None and (bob.messages, bob.streams) == (2, 2)
