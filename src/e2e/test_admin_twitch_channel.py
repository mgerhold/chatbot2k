"""End-to-end tests for connecting the broadcaster's Twitch channel (/admin/twitch-channel)."""

from playwright.sync_api import Page
from playwright.sync_api import expect

from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from e2e.server import E2EAppState


def test_connect_and_disconnect(page: Page, data: E2EData, e2e_state: E2EAppState) -> None:
    page.goto("/admin/twitch-channel")
    status = page.get_by_test_id("twitch-channel-status")
    expect(page.get_by_role("heading", name="Twitch Channel", level=1)).to_be_visible()
    expect(status).to_have_attribute("data-state", "not_connected")
    expect(status).to_contain_text("Log in as streamer")
    assert_accessible(page)

    # Twitch's consent page sends the browser straight back (see `E2ETwitchOAuth`).
    page.get_by_role("link", name="Connect with Twitch").click()

    expect(page).to_have_url("/admin/twitch-channel?result=connected")
    expect(page.get_by_test_id("twitch-channel-notice")).to_contain_text("Channel connected")
    expect(status).to_have_attribute("data-state", "connected")
    expect(page.get_by_test_id("twitch-channel-details")).to_contain_text("streamer")
    expect(page.get_by_test_id("twitch-channel-details")).to_contain_text("channel:manage:redemptions")
    assert_accessible(page)

    page.get_by_role("button", name="Disconnect").click()
    dialog = page.locator("#disconnect-twitch-channel-dialog")
    expect(dialog).to_be_visible()
    assert_accessible(page)
    dialog.get_by_role("button", name="Disconnect").click()

    expect(page).to_have_url("/admin/twitch-channel?result=disconnected")
    expect(page.get_by_test_id("twitch-channel-notice")).to_contain_text("Channel disconnected")
    expect(status).to_have_attribute("data-state", "not_connected")
    assert e2e_state.database.get_twitch_channel_connection() is None


def test_overview_shows_the_connection(page: Page, data: E2EData) -> None:
    page.goto("/admin/")
    tile = page.get_by_test_id("section-tile").filter(has_text="Twitch Channel")
    expect(tile).to_contain_text("not connected")
    tile.click()
    expect(page).to_have_url("/admin/twitch-channel")
