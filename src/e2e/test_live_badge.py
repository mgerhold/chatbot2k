"""End-to-end tests for the LIVE badge in the app bar (#96): shown on every page while the broadcaster's stream is
live, linking to the channel with the uptime, appearing and disappearing without a reload, and without animation under
`prefers-reduced-motion`."""

import asyncio
import re
from collections.abc import Coroutine
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Final

import pytest
from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.twitch_events.models import StreamOfflineEvent
from chatbot2k.twitch_events.models import StreamOnlineEvent
from chatbot2k.twitch_events.models import TwitchUser
from e2e.helpers import assert_accessible
from e2e.server import BROADCASTER
from e2e.server import E2EAppState

_BROADCASTER: Final = TwitchUser(user_id=BROADCASTER.id, login=BROADCASTER.login, display_name=BROADCASTER.display_name)


def _in_server(state: E2EAppState, coroutine: Coroutine[object, object, None]) -> None:
    """Runs the coroutine in the server's event loop (the change signal lives there)."""
    assert state.server_loop is not None
    asyncio.run_coroutine_threadsafe(coroutine, state.server_loop).result(timeout=5)


def _go_live(state: E2EAppState, started_at: datetime) -> None:
    _in_server(
        state,
        state.chat_activity.stream_started(
            StreamOnlineEvent(
                message_id="online-1",
                timestamp=started_at,
                broadcaster=_BROADCASTER,
                stream_id="stream-1",
                stream_type="live",
                started_at=started_at,
            )
        ),
    )


def _go_offline(state: E2EAppState) -> None:
    _in_server(
        state,
        state.chat_activity.stream_ended(
            StreamOfflineEvent(message_id="offline-1", timestamp=datetime.now(UTC), broadcaster=_BROADCASTER)
        ),
    )


def test_the_badge_appears_and_disappears_with_the_stream(page: Page, e2e_state: E2EAppState) -> None:
    page.goto("/")
    badge = page.get_by_test_id("live-badge")
    expect(badge).to_have_count(0)
    # Connected: the badge reloads once when the events start.
    page.wait_for_load_state("networkidle")

    _go_live(e2e_state, datetime.now(UTC) - timedelta(hours=1, minutes=23, seconds=10))

    expect(badge).to_be_visible()
    expect(badge).to_have_text("LIVE")
    expect(badge).to_have_attribute("href", "https://twitch.tv/streamer")
    expect(badge).to_have_attribute("title", "Live for 1 h 23 min")
    expect(page.get_by_role("link", name="Live on Twitch for 1 h 23 min")).to_be_visible()
    assert_accessible(page)

    _go_offline(e2e_state)

    expect(badge).to_have_count(0)


@pytest.mark.parametrize("path", ["/", "/legal-notice", "/admin/"])
def test_the_badge_is_on_every_page_while_live(page: Page, e2e_state: E2EAppState, path: str) -> None:
    e2e_state.database.start_twitch_stream(twitch_stream_id="stream-1", started_at=datetime.now(UTC))

    page.goto(path)

    badge = page.locator("header").get_by_test_id("live-badge")
    expect(badge).to_be_visible()
    expect(badge).to_have_attribute("title", re.compile(r"^Live for (less than a minute|1 min)$"))


def test_the_badge_pulses_only_without_reduced_motion(page: Page, e2e_state: E2EAppState) -> None:
    e2e_state.database.start_twitch_stream(twitch_stream_id="stream-1", started_at=datetime.now(UTC))
    page.goto("/")
    # `to_have_css` retries: the badge is swapped once when the server-sent events connect.
    dot = page.get_by_test_id("live-badge").locator(".live-badge-dot")
    expect(dot).to_have_css("animation-name", "cb-live-pulse")

    page.emulate_media(reduced_motion="reduce")

    expect(dot).to_have_css("animation-name", "none")
