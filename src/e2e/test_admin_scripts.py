"""End-to-end tests for the Scripts page (/admin/scripts, #337): scripts with chat command triggers and Twitch event
triggers (with tests for fake events, #343), and the filter by trigger."""

import re
from typing import Final

from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from e2e.helpers import expect_htmx_settled
from e2e.server import E2EAppState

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


_ALERT: Final = "LET who = 'event_user'();\nPRINT 'chat_send'('Thanks for the follow, ' + who + '!');"


def test_add_edit_and_delete_an_event_script(page: Page, data: E2EData) -> None:
    page.goto("/admin/scripts?trigger=event")
    expect(page.get_by_text("No event scripts yet")).to_be_visible()

    page.get_by_test_id("add-event-script").first.click()
    sheet = page.get_by_role("dialog", name="Add event script")
    # A new script starts with an example that reads the event.
    expect(sheet.get_by_label("Script", exact=True)).to_have_value(re.compile("event_user"))
    sheet.get_by_label("Name").fill("follow-alert")
    sheet.get_by_label("Script", exact=True).fill("PRINT 'redeem_user'();")
    sheet.get_by_role("button", name="Add event script").click()
    # Problems come back in the sheet: no event chosen, and a function that only reward scripts may call.
    expect(sheet.get_by_text("Choose at least one event.")).to_be_visible()
    expect(sheet.get_by_text("'redeem_user' can only be used in reward scripts.")).to_be_visible()
    assert_accessible(page)

    sheet.get_by_label("Follows").check()
    sheet.get_by_label("Raids").check()
    sheet.get_by_label("Script", exact=True).fill(_ALERT)
    sheet.get_by_role("button", name="Add event script").click()
    expect(page.get_by_role("status").filter(has_text="follow-alert added.")).to_be_visible()
    expect(page.get_by_role("dialog")).to_have_count(0)
    card = page.get_by_test_id("event-script")
    expect(card).to_have_count(1)
    expect(card).to_contain_text("follow-alert")
    expect(card).to_contain_text("Follows")
    expect(card).to_contain_text("Raids")
    (event_script,) = data.database.get_event_scripts()
    assert event_script.event_kinds == ["follow", "raid"]

    page.get_by_role("button", name="Edit follow-alert").click()
    editor = page.get_by_role("dialog", name="Edit follow-alert")
    expect(editor.get_by_label("Follows")).to_be_checked()
    expect(editor.get_by_label("Script", exact=True)).to_have_value(_ALERT)
    editor.get_by_label("Raids").uncheck()
    editor.get_by_label("Resubs").check()
    editor.get_by_role("button", name="Save event script").click()
    expect(page.get_by_role("status").filter(has_text="follow-alert saved.")).to_be_visible()
    expect(card).to_contain_text("Resubs")
    expect(card).not_to_contain_text("Raids")
    assert_accessible(page)

    # The filter counts it (after loading the page again).
    page.reload()
    filters = page.get_by_role("navigation", name="Filter by trigger")
    expect(filters.get_by_role("link", name="Twitch events")).to_contain_text("1")

    page.get_by_role("button", name="Edit follow-alert").click()
    page.get_by_role("dialog", name="Edit follow-alert").get_by_role("button", name="Delete").click()
    page.get_by_role("dialog", name="Delete follow-alert?").get_by_role("button", name="Delete").click()
    expect(page.get_by_role("status").filter(has_text="follow-alert deleted.")).to_be_visible()
    expect(page.get_by_text("No event scripts yet")).to_be_visible()
    assert data.database.get_scripts() == []


def _add_alert(page: Page) -> None:
    page.goto("/admin/scripts?trigger=event")
    page.get_by_test_id("add-event-script").first.click()
    sheet = page.get_by_role("dialog", name="Add event script")
    sheet.get_by_label("Name").fill("cheer-alert")
    sheet.get_by_label("Cheers").check()
    sheet.get_by_label("Script", exact=True).fill(_CHEER_ALERT)
    sheet.get_by_role("button", name="Add event script").click()
    expect(page.get_by_role("status").filter(has_text="cheer-alert added.")).to_be_visible()


_CHEER_ALERT: Final = (
    "STORE cheers = 0;\ncheers = cheers + 1;\n"
    + "PRINT 'chat_send'('event_user'() + ' cheered ' + 'event_field'('bits') + ' bits!');\nPRINT cheers;"
)


def test_an_event_script_is_tested_with_a_fake_event(page: Page, data: E2EData, e2e_state: E2EAppState) -> None:
    data.database.store_configuration_setting(ConfigurationSettingKind.SCRIPT_EXECUTION_TIMEOUT, "5")
    _add_alert(page)
    page.get_by_role("button", name="Edit cheer-alert").click()
    editor = page.get_by_role("dialog", name="Edit cheer-alert")
    test = editor.get_by_test_id("event-script-test")

    # The test starts with the script's event, and shows only its fields.
    expect(test.get_by_label("Event")).to_have_value("cheer")
    expect(test.get_by_label("Bits")).to_have_value("100")
    expect_htmx_settled(page)  # The editor was just swapped in: the select only asks for the fields after that.
    test.get_by_label("Event").select_option("raid")
    expect(test.get_by_label("Raiders")).to_have_value("25")
    expect(test.get_by_label("Bits")).to_have_count(0)
    test.get_by_label("Event").select_option("cheer")
    test.get_by_label("Viewer", exact=True).fill("Alice")
    test.get_by_label("Bits").fill("250")

    # A preview: nothing is sent, the effects are listed.
    test.get_by_role("button", name="Run test").click()
    result = test.get_by_test_id("fake-redeem-result")
    expect(result.get_by_test_id("fake-redeem-entry").first).to_contain_text("Alice cheered 250 bits")
    expect(result).to_contain_text("The script sends a chat message")
    expect(result).to_contain_text("Alice cheered 250 bits!")
    expect(result).to_contain_text("0 → 1")
    assert e2e_state.sent_chat_messages == []
    assert_accessible(page)

    # On stream, without the bot running: it says so.
    test.get_by_label("On stream: for real").check()
    test.get_by_role("button", name="Run test").click()
    expect(result).to_contain_text("The bot isn't running")

    # On stream: the chat message is sent, the stored value stays.
    e2e_state.use_event_script_handler()
    test.get_by_role("button", name="Run test").click()
    expect(result).to_contain_text("The script sent a chat message")
    assert e2e_state.sent_chat_messages == ["Alice cheered 250 bits!"]
    assert data.database.get_recent_twitch_events(limit=10) == []
