"""End-to-end tests for the admin's constants (/admin/constants)."""

from playwright.sync_api import Page
from playwright.sync_api import expect

from e2e.helpers import E2EData
from e2e.helpers import assert_accessible


def _constants(data: E2EData) -> dict[str, str]:
    return {constant.name: constant.text for constant in data.database.get_constants()}


def test_add_edit_and_delete(page: Page, data: E2EData) -> None:
    page.goto("/admin/constants")
    expect(page.get_by_text("No constants yet")).to_be_visible()
    assert_accessible(page)

    page.get_by_role("button", name="Add constant").first.click()
    sheet = page.get_by_role("dialog", name="Add constant")
    sheet.get_by_label("Name").fill("DISCORD_LINK")
    sheet.get_by_label("Text").fill("https://discord.gg/abc")
    assert_accessible(page)
    sheet.get_by_role("button", name="Add constant").click()

    expect(page.get_by_role("status").filter(has_text="{DISCORD_LINK} added.")).to_be_visible()
    expect(page.get_by_role("dialog")).to_have_count(0)
    cards = page.get_by_test_id("constant")
    expect(cards).to_have_count(1)
    expect(page.locator("[data-library-count]")).to_have_text("1 constant")

    # A name that is taken is shown in the sheet; nothing is lost.
    page.get_by_role("button", name="Add constant").first.click()
    sheet = page.get_by_role("dialog", name="Add constant")
    sheet.get_by_label("Name").fill("DISCORD_LINK")
    sheet.get_by_label("Text").fill("other")
    sheet.get_by_role("button", name="Add constant").click()
    expect(sheet.get_by_text("{DISCORD_LINK} already exists. Choose another name.")).to_be_visible()
    expect(sheet.get_by_label("Name")).to_be_focused()
    sheet.get_by_role("button", name="Cancel").click()

    page.get_by_role("button", name="Edit {DISCORD_LINK}").click()
    editor = page.get_by_role("dialog", name="Edit {DISCORD_LINK}")
    expect(editor.get_by_label("Text")).to_have_value("https://discord.gg/abc")
    editor.get_by_label("Name").fill("DISCORD")
    editor.get_by_role("button", name="Save constant").click()
    expect(page.get_by_role("status").filter(has_text="Renamed to {DISCORD}.")).to_be_visible()
    expect(cards.first).to_contain_text("{DISCORD}")
    assert _constants(data) == {"DISCORD": "https://discord.gg/abc"}

    page.get_by_role("button", name="Edit {DISCORD}").click()
    page.get_by_role("dialog", name="Edit {DISCORD}").get_by_role("button", name="Delete").click()
    confirm = page.get_by_role("dialog", name="Delete {DISCORD}?")
    expect(confirm).to_be_visible()
    confirm.get_by_role("button", name="Delete").click()
    expect(page.get_by_role("status").filter(has_text="{DISCORD} deleted.")).to_be_visible()
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(page.get_by_text("No constants yet")).to_be_visible()
    assert _constants(data) == {}


def test_search(page: Page, data: E2EData) -> None:
    data.database.add_constant(name="DISCORD_LINK", text="https://discord.gg/abc")
    data.database.add_constant(name="SCHEDULE", text="Mon/Wed/Fri")
    page.goto("/admin/constants")

    page.get_by_label("Search constants").fill("wed")
    expect(page.locator("[data-testid=constant]:visible")).to_have_count(1)
    expect(page.locator("[data-testid=constant]:visible")).to_contain_text("{SCHEDULE}")
    page.get_by_label("Search constants").fill("nothing")
    expect(page.get_by_text("No matching constants")).to_be_visible()
