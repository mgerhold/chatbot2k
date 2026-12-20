"""End-to-end tests for the live lists of recent redemptions (#319): on the broadcaster's Reward Scripts page and on
the moderators' dashboard, redemptions appear and change without reloading the page."""

import asyncio
from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from typing import Final

import pytest
from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.database.tables import RewardRedemption
from e2e.helpers import assert_accessible
from e2e.server import E2EAppState


def _in_server(state: E2EAppState, function: Callable[[], None]) -> None:
    """Runs the function in the server's event loop (the change signal lives there)."""
    assert state.server_loop is not None

    async def run() -> None:
        function()

    asyncio.run_coroutine_threadsafe(run(), state.server_loop).result(timeout=5)


def _redeem(state: E2EAppState) -> RewardRedemption:
    record: Final = RewardRedemption(
        id="redemption-1",
        twitch_reward_id="reward-1",
        reward_script_id=None,
        reward_title="Read my message",
        cost=100,
        user_id="100",
        user_login="viewer",
        user_display_name="Viewer",
        user_input="Hello stream!",
        redeemed_at=datetime(2026, 12, 20, 20, 0, tzinfo=UTC),
        status="running",
    )

    def record_it() -> None:
        state.database.add_reward_redemption(record)
        state.redemption_changes.notify()

    _in_server(state, record_it)
    return record


def _finish(state: E2EAppState, record: RewardRedemption) -> None:
    def update() -> None:
        record.status = "fulfilled"
        state.database.update_reward_redemption(record)
        state.redemption_changes.notify()

    _in_server(state, update)


@pytest.mark.parametrize("path", ["/admin/reward-scripts", "/moderation/"])
@pytest.mark.usefixtures("data")
def test_redemptions_show_up_and_change_live(page: Page, e2e_state: E2EAppState, path: str) -> None:
    page.goto(path)
    live = page.get_by_test_id("redemptions-live")
    expect(live.get_by_text("No redemptions yet")).to_be_visible()
    # Connected: the list reloads once when the events start.
    page.wait_for_load_state("networkidle")

    record: Final = _redeem(e2e_state)

    redemption = live.get_by_test_id("redemption")
    expect(redemption).to_have_count(1)
    expect(redemption).to_have_attribute("data-status", "running")
    expect(redemption).to_contain_text("Hello stream!")
    # New redemptions are announced politely; state changes aren't.
    announcement = page.get_by_test_id("live-announcement")
    expect(announcement).to_have_text("Viewer redeemed Read my message")
    expect(announcement).to_have_attribute("role", "status")

    _finish(e2e_state, record)

    expect(redemption).to_have_attribute("data-status", "fulfilled")
    expect(redemption).to_contain_text("Fulfilled")
    assert_accessible(page)
