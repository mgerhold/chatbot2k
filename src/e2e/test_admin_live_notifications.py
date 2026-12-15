"""End-to-end tests for the admin's live notifications (/admin/live-notifications), including the Twitch username
lookup."""

from playwright.sync_api import Page
from playwright.sync_api import Route
from playwright.sync_api import expect

from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from e2e.server import E2EAppState


def test_add_with_twitch_lookup_edit_and_delete(page: Page, data: E2EData) -> None:
    page.goto("/admin/live-notifications")
    expect(page.get_by_text("No live notifications yet")).to_be_visible()
    assert_accessible(page)

    page.get_by_role("button", name="Add channel").first.click()
    sheet = page.get_by_role("dialog", name="Add live notifications")
    add = sheet.get_by_role("button", name="Add", exact=True)
    status = sheet.locator("[data-twitch-lookup-status]")
    expect(add).to_be_disabled()

    sheet.get_by_label("Twitch channel").fill("nobody")
    expect(status).to_have_text("User not found")
    expect(add).to_be_disabled()

    sheet.get_by_label("Twitch channel").fill("NightOwl")
    expect(status).to_have_text("Found: NightOwl · ID 200")
    expect(add).to_be_enabled()
    sheet.get_by_label("Discord channel").select_option("stream-alerts")
    expect(sheet.get_by_label("Message")).to_have_value("{broadcaster} is live now! https://twitch.tv/{broadcaster}")
    assert_accessible(page)
    add.click()

    expect(page.get_by_role("status").filter(has_text="Live notifications for NightOwl added.")).to_be_visible()
    card = page.get_by_test_id("live-notification")
    expect(card).to_contain_text("to #stream-alerts")

    page.get_by_role("button", name="Edit the live notifications for NightOwl").click()
    editor = page.get_by_role("dialog", name="Edit live notifications")
    editor.get_by_label("Message").fill("{broadcaster} is on!")
    editor.get_by_role("button", name="Save").click()
    expect(page.get_by_role("status").filter(has_text="Live notifications for NightOwl saved.")).to_be_visible()
    expect(card).to_contain_text("{broadcaster} is on!")

    page.get_by_role("button", name="Edit the live notifications for NightOwl").click()
    page.get_by_role("dialog", name="Edit live notifications").get_by_role("button", name="Delete").click()
    page.get_by_role("dialog", name="Delete live notifications?").get_by_role("button", name="Delete").click()
    expect(page.get_by_text("No live notifications yet")).to_be_visible()
    assert data.database.get_live_notification_channels() == []


def test_lookup_network_error_can_be_retried(page: Page, data: E2EData, expected_console_errors: list[str]) -> None:
    expected_console_errors.append("Failed to load resource")
    failing = True

    def _maybe_fail(route: Route) -> None:
        if failing:
            route.abort()
        else:
            route.continue_()

    page.route("**/admin/api/validate-twitch-user*", _maybe_fail)
    page.goto("/admin/live-notifications")
    page.get_by_role("button", name="Add channel").first.click()
    sheet = page.get_by_role("dialog", name="Add live notifications")
    status = sheet.locator("[data-twitch-lookup-status]")

    sheet.get_by_label("Twitch channel").fill("coolviewer42")
    expect(status).to_contain_text("Network error")
    expect(sheet.get_by_role("button", name="Add", exact=True)).to_be_disabled()

    failing = False
    status.get_by_role("button", name="Try again").click()
    expect(status).to_have_text("Found: CoolViewer42 · ID 100")
    expect(sheet.get_by_role("button", name="Add", exact=True)).to_be_enabled()


def test_without_discord_the_channel_is_typed_in(page: Page, data: E2EData, e2e_state: E2EAppState) -> None:
    e2e_state.discord_text_channels = None
    page.goto("/admin/live-notifications")
    page.get_by_role("button", name="Add channel").first.click()
    sheet = page.get_by_role("dialog", name="Add live notifications")

    expect(sheet.get_by_text("Discord isn't reachable right now")).to_be_visible()
    sheet.get_by_label("Twitch channel").fill("nightowl")
    expect(sheet.get_by_role("button", name="Add", exact=True)).to_be_enabled()
    sheet.get_by_label("Discord channel").fill("alerts")
    sheet.get_by_role("button", name="Add", exact=True).click()

    expect(page.get_by_test_id("live-notification")).to_contain_text("to #alerts")
