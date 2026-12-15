"""End-to-end tests for the viewer's notifications (/viewer/notifications)."""

from playwright.sync_api import Page
from playwright.sync_api import expect

from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from e2e.server import BROADCASTER


def test_toggle_read_and_mark_all(page: Page, data: E2EData) -> None:
    # Inserted oldest first, as they are in reality.
    data.add_notification("An old one", hours_ago=72, read=True)
    data.add_notification("Your clip “!bonk” has been approved!", hours_ago=26)
    data.add_notification("Your clip “!gong” has been rejected.", hours_ago=2)
    page.goto("/viewer/notifications")
    cards = page.get_by_test_id("notification")
    bell = page.get_by_test_id("notification-bell")

    expect(cards).to_have_count(3)
    expect(cards.first).to_contain_text("!gong")
    expect(cards.first.locator("time")).to_have_text("2 hours ago")
    expect(bell).to_have_attribute("aria-label", "Notifications, 2 unread")
    assert_accessible(page)

    cards.first.get_by_role("button", name="Mark as read").click()
    expect(cards.first.get_by_role("button", name="Mark as unread")).to_be_visible()
    expect(bell).to_have_attribute("aria-label", "Notifications, 1 unread")

    page.get_by_role("button", name="Mark all as read").click()
    expect(page.get_by_role("button", name="Mark as read")).to_have_count(0)
    expect(bell).to_have_attribute("aria-label", "Notifications, 3 total")
    expect(page.get_by_role("button", name="Mark all as read")).to_be_hidden()


def test_delete_can_be_undone(page: Page, data: E2EData) -> None:
    data.add_notification("Keep me")
    data.add_notification("Delete me")
    page.goto("/viewer/notifications")
    cards = page.locator("[data-testid=notification]:visible")
    bell = page.get_by_test_id("notification-bell")

    cards.filter(has_text="Delete me").get_by_role("button", name="Delete notification").click()
    expect(cards).to_have_count(1)
    expect(bell).to_have_attribute("aria-label", "Notifications, 1 unread")
    page.get_by_role("status").filter(has_text="Notification deleted").get_by_role("button", name="Undo").click()
    expect(cards).to_have_count(2)
    expect(bell).to_have_attribute("aria-label", "Notifications, 2 unread")

    # Without "Undo", the deletion is sent once the toast closes.
    cards.filter(has_text="Delete me").get_by_role("button", name="Delete notification").click()
    newest_toast = page.get_by_role("status").filter(has_text="Notification deleted").last
    newest_toast.get_by_role("button", name="Dismiss").click()
    # The card is removed from the page once the server confirmed the deletion.
    expect(page.get_by_test_id("notification")).to_have_count(1)
    assert len(data.database.get_notifications(twitch_user_id=BROADCASTER.id)) == 1

    cards.first.get_by_role("button", name="Delete notification").click()
    expect(page.get_by_text("No notifications")).to_be_visible()
    expect(bell).to_have_attribute("aria-label", "Notifications, 0 total")
    assert_accessible(page)
