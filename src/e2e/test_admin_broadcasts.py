"""End-to-end tests for the admin's broadcasts (/admin/broadcasts)."""

from playwright.sync_api import Page
from playwright.sync_api import expect

from e2e.helpers import E2EData
from e2e.helpers import assert_accessible


def test_add_with_live_preview_edit_and_delete(page: Page, data: E2EData) -> None:
    data.database.add_constant(name="DISCORD_LINK", text="https://discord.gg/abc")
    data.database.add_static_command(name="discord", response="Join us!")
    page.goto("/admin/broadcasts")
    expect(page.get_by_text("No broadcasts yet")).to_be_visible()

    page.get_by_role("button", name="Add broadcast").first.click()
    sheet = page.get_by_role("dialog", name="Add broadcast")
    sheet.get_by_role("spinbutton", name="Interval").fill("15")
    sheet.get_by_label("Message").fill("**Join** {DISCORD_LINK}")
    preview = sheet.get_by_test_id("broadcast-preview")
    expect(preview.locator("strong")).to_have_text("Join")
    expect(preview).to_contain_text("https://discord.gg/abc")
    sheet.get_by_text("Raw", exact=True).click()
    expect(preview.locator("[data-preview-text]")).to_have_text("**Join** https://discord.gg/abc")
    sheet.get_by_label("Alias command").select_option("!discord")
    assert_accessible(page)
    sheet.get_by_role("button", name="Add broadcast").click()

    expect(page.get_by_role("status").filter(has_text="Broadcast added.")).to_be_visible()
    card = page.get_by_test_id("broadcast")
    expect(card).to_have_count(1)
    expect(card).to_contain_text("every 15 min")
    expect(card).to_contain_text("!discord")
    assert_accessible(page)

    page.get_by_role("button", name="Edit the broadcast sent every 15 min").click()
    editor = page.get_by_role("dialog", name="Edit broadcast")
    editor.get_by_role("spinbutton", name="Interval").fill("0")
    editor.get_by_role("button", name="Save broadcast").click()
    expect(editor.get_by_text("Enter a whole number of at least 1.")).to_be_visible()
    editor.get_by_role("spinbutton", name="Interval").fill("2")
    editor.get_by_label("Unit").select_option("hours")
    editor.get_by_role("button", name="Save broadcast").click()
    expect(page.get_by_role("status").filter(has_text="Broadcast saved.")).to_be_visible()
    expect(card).to_contain_text("every 2 h")

    page.get_by_role("button", name="Edit the broadcast sent every 2 h").click()
    page.get_by_role("dialog", name="Edit broadcast").get_by_role("button", name="Delete").click()
    page.get_by_role("dialog", name="Delete broadcast?").get_by_role("button", name="Delete").click()
    expect(page.get_by_role("status").filter(has_text="Broadcast deleted.")).to_be_visible()
    expect(page.get_by_text("No broadcasts yet")).to_be_visible()
    assert data.database.get_broadcasts() == []
