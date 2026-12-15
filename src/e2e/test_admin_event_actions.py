"""End-to-end tests for the admin's raid event actions (/admin/event-actions)."""

from playwright.sync_api import Page
from playwright.sync_api import expect

from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from e2e.helpers import dismiss_toasts


def test_general_and_streamer_actions(page: Page, data: E2EData) -> None:
    data.add_clip("welcome")
    page.goto("/admin/event-actions")
    expect(page.get_by_test_id("event-action-general-placeholder")).to_be_visible()
    expect(page.get_by_text("No streamer-specific actions")).to_be_visible()
    assert_accessible(page)

    # For all raiders: at least one action is required.
    page.get_by_role("button", name="Add an action for all raiders").click()
    sheet = page.get_by_role("dialog", name="Add action for all raiders")
    sheet.get_by_role("button", name="Add", exact=True).click()
    expect(sheet.get_by_text("Choose at least one action")).to_be_visible()
    expect(sheet.get_by_label("Chat message")).to_be_focused()
    sheet.get_by_label("Soundboard clip").fill("!welcome")
    assert_accessible(page)
    sheet.get_by_role("button", name="Add", exact=True).click()
    expect(page.get_by_role("status").filter(has_text="Raid action for all raiders added.")).to_be_visible()
    dismiss_toasts(page)
    expect(page.get_by_test_id("event-action-general-placeholder")).to_have_count(0)
    expect(page.get_by_test_id("event-action")).to_contain_text("!welcome")

    # For one streamer, with the Twitch lookup.
    page.get_by_role("button", name="Add streamer").first.click()
    sheet = page.get_by_role("dialog", name="Add action for a streamer")
    add = sheet.get_by_role("button", name="Add", exact=True)
    expect(add).to_be_disabled()
    sheet.get_by_label("Raiding streamer").fill("nightowl")
    expect(sheet.locator("[data-twitch-lookup-status]")).to_have_text("Found: NightOwl · ID 200")
    sheet.get_by_label("Chat message").fill("Thanks for the raid, @{raider_name}!")
    sheet.get_by_label("Give the raider a shoutout").check()
    add.click()
    expect(page.get_by_role("status").filter(has_text="Raid action for NightOwl added.")).to_be_visible()
    dismiss_toasts(page)
    card = page.get_by_test_id("event-action").filter(has_text="NightOwl")
    expect(card).to_contain_text("Shoutout")

    page.get_by_role("button", name="Edit the raid action for NightOwl").click()
    editor = page.get_by_role("dialog", name="Edit raid action")
    expect(editor.get_by_label("Chat message")).to_have_value("Thanks for the raid, @{raider_name}!")
    editor.get_by_label("Give the raider a shoutout").uncheck()
    editor.get_by_role("button", name="Save").click()
    expect(page.get_by_role("status").filter(has_text="Raid action for NightOwl saved.")).to_be_visible()
    dismiss_toasts(page)
    expect(card).not_to_contain_text("Shoutout")

    page.get_by_role("button", name="Edit the raid action for NightOwl").click()
    page.get_by_role("dialog", name="Edit raid action").get_by_role("button", name="Delete").click()
    page.get_by_role("dialog", name="Delete raid action?").get_by_role("button", name="Delete").click()
    expect(page.get_by_text("No streamer-specific actions")).to_be_visible()
    assert [action.twitch_user_id for action in data.database.get_raid_event_actions()] == [None]
