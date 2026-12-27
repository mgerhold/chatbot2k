"""Tests for `chatbot2k.monitored_channel_status` (#97): when the monitored channels were live, from their
`stream.online` and the regular live check, and how the Live Notifications page shows it."""

from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from typing import Final
from typing import Optional
from zoneinfo import ZoneInfo

import pytest
from sqlmodel import SQLModel

from chatbot2k.database.engine import Database
from chatbot2k.database.tables import LiveNotificationChannel
from chatbot2k.monitored_channel_status import OFFLINE_GRACE
from chatbot2k.monitored_channel_status import MonitoredChannelStatus
from chatbot2k.monitored_channel_status import channel_live_status
from chatbot2k.monitored_channel_status import record_stream_online

_NOW: Final = datetime(2026, 12, 27, 20, 0, tzinfo=UTC)


class _Clock:
    def __init__(self) -> None:
        self.now = _NOW

    def __call__(self) -> datetime:
        return self.now


class _Twitch:
    """Get Streams: which channels are live, and the IDs it was asked about."""

    def __init__(self) -> None:
        self.live: dict[str, datetime] = {}
        self.asked: list[list[str]] = []
        self.error: Optional[Exception] = None

    async def __call__(self, user_ids: list[str]) -> dict[str, datetime]:
        self.asked.append(user_ids)
        if self.error is not None:
            raise self.error
        return {user_id: started_at for user_id, started_at in self.live.items() if user_id in user_ids}


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    for broadcaster_id in ("100", "200"):
        database.add_live_notification_channel(
            broadcaster_id=broadcaster_id, text_template="{broadcaster} is live!", target_channel="general"
        )
    yield database


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


@pytest.fixture
def twitch() -> _Twitch:
    return _Twitch()


@pytest.fixture
def status(database: Database, twitch: _Twitch, clock: _Clock) -> MonitoredChannelStatus:
    return MonitoredChannelStatus(database=database, fetch_live_streams=twitch, now=clock)


def _channel(database: Database, broadcaster_id: str) -> LiveNotificationChannel:
    channel: Final = database.get_live_notification_channel_by_broadcaster_id(broadcaster_id=broadcaster_id)
    assert channel is not None
    return channel


def _utc(moment: Optional[datetime]) -> Optional[datetime]:
    return None if moment is None else moment.replace(tzinfo=UTC)


@pytest.mark.asyncio
async def test_the_check_stores_which_channels_are_live(
    status: MonitoredChannelStatus, database: Database, twitch: _Twitch
) -> None:
    started_at: Final = _NOW - timedelta(hours=2)
    twitch.live = {"100": started_at}

    await status.check()

    assert twitch.asked == [["100", "200"]]
    live: Final = _channel(database, "100")
    assert (_utc(live.live_since), _utc(live.last_live_at)) == (started_at, _NOW)
    offline: Final = _channel(database, "200")
    assert (offline.live_since, offline.last_live_at) == (None, None)


@pytest.mark.asyncio
async def test_a_channel_that_is_not_live_anymore_keeps_the_last_time_it_was_seen_live(
    status: MonitoredChannelStatus, database: Database, twitch: _Twitch, clock: _Clock
) -> None:
    twitch.live = {"100": _NOW - timedelta(hours=2)}
    await status.check()
    clock.now += timedelta(minutes=5)
    seen_last: Final = clock.now
    await status.check()

    twitch.live = {}
    clock.now += timedelta(minutes=5)
    await status.check()

    channel: Final = _channel(database, "100")
    assert (channel.live_since, _utc(channel.last_live_at)) == (None, seen_last)


@pytest.mark.asyncio
async def test_stream_online_marks_the_channel_live_until_a_check_says_otherwise_after_the_grace(
    status: MonitoredChannelStatus, database: Database, clock: _Clock
) -> None:
    started_at: Final = datetime.now(UTC)
    record_stream_online(database, broadcaster_id="200", started_at=started_at)
    assert _utc(_channel(database, "200").live_since) == started_at

    # Twitch's API doesn't report the stream yet: it stays live for a little while.
    clock.now = started_at + timedelta(minutes=1)
    await status.check()
    assert _channel(database, "200").live_since is not None

    clock.now = started_at + OFFLINE_GRACE + timedelta(minutes=1)
    await status.check()
    assert _channel(database, "200").live_since is None


def test_stream_online_of_other_channels_is_ignored(database: Database) -> None:
    record_stream_online(database, broadcaster_id="999", started_at=_NOW)

    assert all(channel.live_since is None for channel in database.get_live_notification_channels())


@pytest.mark.asyncio
async def test_a_failing_check_logs_a_warning_and_changes_nothing(
    status: MonitoredChannelStatus, database: Database, twitch: _Twitch, caplog: pytest.LogCaptureFixture
) -> None:
    record_stream_online(database, broadcaster_id="100", started_at=_NOW)
    twitch.error = ConnectionError("Twitch is unreachable")

    await status.check()

    assert [record.levelname for record in caplog.records] == ["WARNING"]
    assert _channel(database, "100").live_since is not None


@pytest.mark.asyncio
async def test_without_monitored_channels_twitch_is_not_asked(tmp_path: Path, twitch: _Twitch) -> None:
    database: Final = Database(tmp_path / "empty.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]

    await MonitoredChannelStatus(database=database, fetch_live_streams=twitch).check()

    assert twitch.asked == []


def _status_of(live_since: Optional[datetime], last_live_at: Optional[datetime]) -> tuple[str, Optional[str], float]:
    status: Final = channel_live_status(
        LiveNotificationChannel(
            broadcaster_id="100",
            text_template="",
            target_channel="general",
            live_since=live_since,
            last_live_at=last_live_at,
        ),
        now=_NOW,
        timezone=ZoneInfo("Europe/Berlin"),
        locale="en_US",
    )
    return status.text, status.tooltip, status.sort_key


def test_the_page_shows_live_now_with_the_start_as_the_tooltip() -> None:
    text, tooltip, _ = _status_of(_NOW - timedelta(hours=1), _NOW)

    assert text == "Live now"
    assert tooltip == "Live since Dec 27, 2026, 8:00:00\u202fPM"


def test_the_page_shows_when_the_channel_was_last_live_with_the_exact_time_as_the_tooltip() -> None:
    text, tooltip, _ = _status_of(None, _NOW - timedelta(days=3))

    assert text == "Last live 3 days ago"
    assert tooltip == "Last live Dec 24, 2026, 9:00:00\u202fPM"
    assert _status_of(None, _NOW - timedelta(seconds=20))[0] == "Last live just now"


def test_channels_never_seen_live_say_so() -> None:
    assert _status_of(None, None) == ("Not seen live yet", None, 0.0)


def test_sorting_by_last_live_puts_live_channels_first_then_the_most_recent() -> None:
    live_long: Final = _status_of(_NOW - timedelta(hours=5), _NOW)[2]
    live_short: Final = _status_of(_NOW - timedelta(minutes=5), _NOW)[2]
    yesterday: Final = _status_of(None, _NOW - timedelta(days=1))[2]
    last_week: Final = _status_of(None, _NOW - timedelta(days=7))[2]
    never: Final = _status_of(None, None)[2]

    assert live_short > live_long > yesterday > last_week > never
