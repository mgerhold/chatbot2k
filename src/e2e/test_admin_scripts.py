"""End-to-end tests for the Scripts page (/admin/scripts, #337): scripts with chat command triggers, and the filter by
trigger."""

from typing import Final

from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from e2e.helpers import E2EData
from e2e.helpers import assert_accessible

_COUNTER: Final = "STORE count = 0;\ncount = count + 1;\nPRINT 'Count: ';\nPRINT count;"


def test_add_test_edit_and_delete_a_command_script(page: Page, data: E2EData) -> None:
    data.database.store_configuration_setting(ConfigurationSettingKind.SCRIPT_EXECUTION_TIMEOUT, "5")
    page.goto("/admin/scripts")
    expect(page.get_by_role("heading", name="Scripts", level=1)).to_be_visible()
    expect(page.get_by_text("No command scripts yet")).to_be_visible()
    assert_accessible(page)

    page.get_by_test_id("add-command-script").first.click()
    sheet = page.get_by_role("dialog", name="Add command")
    sheet.get_by_label("Chat command").fill("!counter")
    sheet.get_by_label("Script", exact=True).fill(_COUNTER)
    assert_accessible(page)

    # The test runs the unsaved script.
    sheet.get_by_role("button", name="Run (test)").click()
    result = sheet.get_by_test_id("fake-redeem-result")
    expect(result).to_contain_text("The bot answers")
    expect(result).to_contain_text("Count: 1")
    expect(result).to_contain_text("count")

    sheet.get_by_role("button", name="Add command").click()
    expect(page.get_by_role("status").filter(has_text="!counter added.")).to_be_visible()
    expect(page.get_by_role("dialog")).to_have_count(0)
    card = page.get_by_test_id("command-script")
    expect(card).to_have_count(1)
    expect(card).to_contain_text("!counter")

    page.get_by_role("button", name="Edit !counter").click()
    editor = page.get_by_role("dialog", name="Edit !counter")
    expect(editor.get_by_label("Script", exact=True)).to_have_value(_COUNTER)
    editor.get_by_label("Script", exact=True).fill("PERMISSION moderator;\n" + _COUNTER)
    editor.get_by_label("Show the code publicly").uncheck()
    editor.get_by_role("button", name="Save command").click()
    expect(page.get_by_role("status").filter(has_text="!counter saved.")).to_be_visible()
    expect(card).to_contain_text("Mods")
    expect(card).to_contain_text("Code hidden")

    page.get_by_role("button", name="Edit !counter").click()
    page.get_by_role("dialog", name="Edit !counter").get_by_role("button", name="Delete").click()
    page.get_by_role("dialog", name="Delete !counter?").get_by_role("button", name="Delete").click()
    expect(page.get_by_role("status").filter(has_text="!counter deleted.")).to_be_visible()
    expect(page.get_by_text("No command scripts yet")).to_be_visible()
    assert data.database.get_scripts() == []


def test_the_filter_shows_the_scripts_with_one_kind_of_trigger(page: Page, data: E2EData) -> None:
    data.database.add_script(command="hello", source_code="PRINT 'hi';", script_json="{}", stores=[])
    page.goto("/admin/scripts")
    filters = page.get_by_role("navigation", name="Filter by trigger")
    expect(filters.get_by_role("link", name="All")).to_have_attribute("aria-current", "page")
    expect(page.get_by_test_id("command-script")).to_have_count(1)
    expect(page.get_by_role("heading", name="All rewards")).to_be_visible()

    filters.get_by_role("link", name="Chat commands").click()
    expect(page).to_have_url("/admin/scripts?trigger=command")
    expect(page.get_by_test_id("command-script")).to_have_count(1)
    expect(page.get_by_role("heading", name="All rewards")).to_have_count(0)

    filters.get_by_role("link", name="Rewards").click()
    expect(page).to_have_url("/admin/scripts?trigger=reward")
    expect(page.get_by_test_id("command-script")).to_have_count(0)
    expect(page.get_by_role("heading", name="All rewards")).to_be_visible()
    assert_accessible(page)
