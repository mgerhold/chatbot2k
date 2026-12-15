"""End-to-end tests for the admin's automatic shoutouts (/admin/automatic-shoutouts)."""

from playwright.sync_api import Page
from playwright.sync_api import expect

from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from e2e.server import E2EAppState


def test_add_and_remove(page: Page, data: E2EData) -> None:
    page.goto("/admin/automatic-shoutouts")
    expect(page.get_by_text("No automatic shoutouts yet")).to_be_visible()
    assert_accessible(page)

    page.get_by_role("button", name="Add streamer").first.click()
    sheet = page.get_by_role("dialog", name="Add automatic shoutout")
    sheet.get_by_label("Streamer").fill("coolviewer42")
    expect(sheet.locator("[data-twitch-lookup-status]")).to_have_text("Found: CoolViewer42 · ID 100")
    sheet.get_by_role("button", name="Add", exact=True).click()

    expect(page.get_by_role("status").filter(has_text="CoolViewer42 gets automatic shoutouts now.")).to_be_visible()
    expect(page.get_by_test_id("automatic-shoutout")).to_contain_text("CoolViewer42")
    assert_accessible(page)

    # Adding the same streamer again is refused inline (the toast covers the button on desktop: dismiss it).
    page.get_by_role("button", name="Dismiss").click()
    page.get_by_role("button", name="Add streamer").first.click()
    sheet.get_by_label("Streamer").fill("coolviewer42")
    sheet.get_by_role("button", name="Add", exact=True).click()
    expect(sheet.get_by_text("CoolViewer42 already gets automatic shoutouts.")).to_be_visible()
    expect(sheet.get_by_label("Streamer")).to_be_focused()
    expect(sheet.get_by_role("button", name="Add", exact=True)).to_be_disabled()
    sheet.get_by_role("button", name="Cancel").click()

    page.get_by_role("button", name="Remove CoolViewer42").click()
    page.get_by_role("dialog", name="Remove CoolViewer42?").get_by_role("button", name="Remove").click()
    expect(page.get_by_text("No automatic shoutouts yet")).to_be_visible()
    assert data.database.get_all_automatic_shoutouts() == []


def test_reset_session_asks_first(page: Page, data: E2EData, e2e_state: E2EAppState) -> None:
    page.goto("/admin/automatic-shoutouts")
    page.get_by_role("button", name="Reset session").click()
    page.get_by_role("dialog", name="Reset session?").get_by_role("button", name="Reset session").click()

    expect(page.get_by_role("status").filter(has_text="Automatic shoutouts can trigger again")).to_be_visible()
    assert e2e_state.automatic_shoutout_handler.calls == ["reset_automatic_shoutouts_session"]
