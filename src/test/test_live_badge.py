"""Tests for the LIVE badge in the app bar (#96, `chatbot2k.live_badge` and `chatbot2k.routes.live_badge`): shown to
everyone while the broadcaster's stream is open in `twitchstream`, linking to the channel with the uptime, and followed
by server-sent events."""

import asyncio
from collections.abc import AsyncIterator
from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Final
from typing import cast
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from chatbot2k.chat_activity import ChatActivity
from chatbot2k.database.engine import Database
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_common_context
from chatbot2k.live_badge import format_uptime
from chatbot2k.live_badge import live_badge
from chatbot2k.live_badge import live_since
from chatbot2k.routes import legal_notice
from chatbot2k.routes import live_badge as live_badge_routes
from chatbot2k.twitch_events.models import StreamOfflineEvent
from chatbot2k.twitch_events.models import StreamOnlineEvent
from chatbot2k.twitch_events.models import TwitchUser
from chatbot2k.types.template_contexts import CommonContext
from test.html_helpers import find_all_by_test_id
from test.html_helpers import find_by_test_id

_NOW: Final = datetime(2026, 12, 27, 20, 0, tzinfo=UTC)
_BROADCASTER: Final = TwitchUser(user_id="1", login="streamer", display_name="Streamer")


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield database


@pytest.mark.parametrize(
    ("uptime", "text"),
    [
        (timedelta(seconds=30), "less than a minute"),
        (timedelta(minutes=5, seconds=59), "5 min"),
        (timedelta(hours=1, minutes=23), "1 h 23 min"),
        (timedelta(hours=2), "2 h 0 min"),
        (timedelta(seconds=-5), "less than a minute"),
    ],
)
def test_the_uptime_is_formatted_in_hours_and_minutes(uptime: timedelta, text: str) -> None:
    assert format_uptime(uptime) == text


def test_there_is_no_badge_without_an_open_stream(database: Database) -> None:
    assert live_badge(database, channel="Streamer", now=_NOW) is None
    stream: Final = database.start_twitch_stream(twitch_stream_id="s1", started_at=_NOW - timedelta(hours=3))
    assert stream.id is not None
    database.end_twitch_stream(stream.id, ended_at=_NOW - timedelta(hours=1))

    assert live_badge(database, channel="Streamer", now=_NOW) is None


def test_the_badge_shows_the_open_stream(database: Database) -> None:
    database.start_twitch_stream(twitch_stream_id="s1", started_at=_NOW - timedelta(hours=1, minutes=23))

    badge: Final = live_badge(database, channel="Streamer", now=_NOW)

    assert badge is not None
    assert badge.uptime == "1 h 23 min"
    assert badge.channel_url == "https://twitch.tv/streamer"
    assert datetime.fromisoformat(badge.started_at_iso) == _NOW - timedelta(hours=1, minutes=23)


def test_a_stream_open_for_longer_than_twitch_allows_is_not_live(database: Database) -> None:
    # The bot missed its end while it was down; the chat activity ends it once it looks.
    database.start_twitch_stream(twitch_stream_id="s1", started_at=_NOW - timedelta(hours=49))

    assert live_since(database, now=_NOW) is None


class _AppState:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.config = SimpleNamespace(twitch_channel="Streamer")
        self.chat_activity = ChatActivity(database=database)
        self.is_shutting_down = asyncio.Event()


@pytest.fixture
def app_state(database: Database) -> _AppState:
    return _AppState(database)


@pytest.fixture
def client(app_state: _AppState) -> TestClient:
    app = FastAPI()
    app.include_router(legal_notice.router)
    app.include_router(live_badge_routes.router)
    app.dependency_overrides[get_app_state] = lambda: app_state
    app.dependency_overrides[get_common_context] = lambda: CommonContext(
        bot_name="TestBot",
        author_name="Tester",
        copyright_year=2026,
        current_user=None,
        profile_image_url=None,
        is_broadcaster=False,
        pending_clips_count=0,
        unread_notifications_count=0,
        total_notifications_count=0,
        live_badge=live_badge(app_state.database, channel=app_state.config.twitch_channel),
    )
    return TestClient(app, follow_redirects=False)


def test_public_pages_follow_the_stream_and_show_the_badge_while_it_is_live(
    client: TestClient, database: Database
) -> None:
    offline: Final = client.get("/legal-notice").text
    region: Final = find_by_test_id(offline, "live-badge-region")
    assert region["data-events-url"] == "/stream/events"
    assert region["hx-get"] == "/stream/badge"
    assert find_all_by_test_id(offline, "live-badge") == []

    database.start_twitch_stream(twitch_stream_id="s1", started_at=datetime.now(UTC) - timedelta(minutes=90))
    badge: Final = find_by_test_id(client.get("/legal-notice").text, "live-badge")

    assert badge["href"] == "https://twitch.tv/streamer"
    assert badge["title"] == "Live for 1 h 30 min"
    assert badge["aria-label"] == "Live on Twitch for 1 h 30 min"
    assert badge["data-started-at"] is not None


def test_the_badge_alone_is_empty_while_offline(client: TestClient, database: Database) -> None:
    offline: Final = client.get("/stream/badge")
    assert offline.status_code == 200
    assert offline.text.strip() == ""
    assert offline.headers["Cache-Control"] == "no-store"

    database.start_twitch_stream(twitch_stream_id="s1", started_at=datetime.now(UTC) - timedelta(minutes=5))
    live: Final = client.get("/stream/badge").text

    assert "<html" not in live
    assert find_by_test_id(live, "live-badge")["title"] == "Live for 5 min"


@pytest.mark.asyncio
async def test_the_events_say_when_the_stream_starts_and_ends(app_state: _AppState) -> None:
    request: Final = SimpleNamespace(is_disconnected=AsyncMock(return_value=False))
    response: Final = await live_badge_routes.live_badge_events(request, app_state)  # type: ignore[arg-type]
    events: Final = cast(AsyncIterator[bytes], response.body_iterator)

    async def next_event() -> bytes:
        return await anext(events)

    started: Final = asyncio.create_task(next_event())
    await asyncio.sleep(0.05)
    await app_state.chat_activity.stream_started(
        StreamOnlineEvent(
            message_id="online-1",
            timestamp=_NOW,
            broadcaster=_BROADCASTER,
            stream_id="s1",
            stream_type="live",
            started_at=_NOW,
        )
    )
    assert await asyncio.wait_for(started, timeout=2) == b"event: message\r\ndata: changed\r\n\r\n"

    ended: Final = asyncio.create_task(next_event())
    await asyncio.sleep(0.05)
    await app_state.chat_activity.stream_ended(
        StreamOfflineEvent(message_id="offline-1", timestamp=_NOW + timedelta(hours=1), broadcaster=_BROADCASTER)
    )
    assert await asyncio.wait_for(ended, timeout=2) == b"event: message\r\ndata: changed\r\n\r\n"
    app_state.is_shutting_down.set()
