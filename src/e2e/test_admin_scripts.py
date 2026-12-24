"""End-to-end tests for the Scripts page (/admin/scripts, #337): scripts with chat command triggers and Twitch event
triggers (with tests for fake events, #343), and the filter by trigger."""

import re
from typing import Final

from playwright.sync_api import Dialog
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

    # The editor is a page of its own (#436).
    page.get_by_test_id("add-command-script").first.click()
    expect(page).to_have_url(re.compile(r"/admin/scripts/command/new$"))
    expect(page.get_by_role("heading", name="Add command")).to_be_visible()
    editor = page.get_by_test_id("command-script-editor")
    editor.get_by_label("Chat command").fill("!counter")
    editor.get_by_label("Script", exact=True).fill(_COUNTER)
    assert_accessible(page)

    # The test runs the unsaved script.
    editor.get_by_role("button", name="Run (test)").click()
    result = editor.get_by_test_id("fake-redeem-result")
    expect(result).to_contain_text("The bot answers")
    expect(result).to_contain_text("Count: 1")
    expect(result).to_contain_text("count")

    editor.get_by_role("button", name="Add command").click()
    # Adding goes on with the script's page.
    expect(page).to_have_url(re.compile(r"/admin/scripts/command/edit\?name=counter$"))
    expect(page.get_by_role("status").filter(has_text="!counter added.")).to_be_visible()
    expect(page.get_by_role("heading", name="Edit !counter")).to_be_visible()
    expect(editor.get_by_label("Script", exact=True)).to_have_value(_COUNTER)
    editor.get_by_label("Script", exact=True).fill("PERMISSION moderator;\n" + _COUNTER)
    editor.get_by_label("Show the code publicly").uncheck()
    editor.get_by_role("button", name="Save command").click()
    expect(page.get_by_role("status").filter(has_text="!counter saved.")).to_be_visible()
    assert_accessible(page)

    # Back to the list (saved: no warning).
    page.get_by_test_id("script-editor-back").click()
    expect(page).to_have_url(re.compile(r"/admin/scripts\?trigger=command$"))
    card = page.get_by_test_id("command-script")
    expect(card).to_have_count(1)
    expect(card).to_contain_text("!counter")
    expect(card).to_contain_text("Mods")
    expect(card).to_contain_text("Code hidden")

    page.get_by_role("link", name="Edit !counter").click()
    expect(page).to_have_url(re.compile(r"/admin/scripts/command/edit\?name=counter$"))
    editor.get_by_role("button", name="Delete").click()
    page.get_by_role("dialog", name="Delete !counter?").get_by_role("button", name="Delete").click()
    # Deleting goes back to the list.
    expect(page).to_have_url(re.compile(r"/admin/scripts\?trigger=command$"))
    expect(page.get_by_role("status").filter(has_text="!counter deleted.")).to_be_visible()
    expect(page.get_by_text("No command scripts yet")).to_be_visible()
    assert data.database.get_scripts() == []


def test_a_command_script_test_run_on_stream(page: Page, data: E2EData, e2e_state: E2EAppState) -> None:
    """#467: the answer and the script's chat messages are sent; stored values stay."""
    data.database.store_configuration_setting(ConfigurationSettingKind.SCRIPT_EXECUTION_TIMEOUT, "5")
    page.goto("/admin/scripts/command/new")
    editor = page.get_by_test_id("command-script-editor")
    editor.get_by_label("Chat command").fill("!counter")
    editor.get_by_label("Script", exact=True).fill(_COUNTER + "\nPRINT 'chat_send'('Hello!');")
    test = editor.get_by_test_id("command-script-test")

    test.get_by_label("On stream: for real").check()
    test.get_by_role("button", name="Run (test)").click()
    result = test.get_by_test_id("fake-redeem-result")
    expect(result).to_contain_text("The bot isn't running")

    e2e_state.use_event_script_handler()
    test.get_by_role("button", name="Run (test)").click()
    expect(result).to_contain_text("The bot answered")
    expect(result).to_contain_text("The script sent a chat message")
    assert e2e_state.sent_chat_messages == ["Hello!", "Count: 1"]
    assert_accessible(page)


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

    # The editor is a page of its own (#436).
    page.get_by_test_id("add-event-script").first.click()
    expect(page).to_have_url(re.compile(r"/admin/scripts/event/new$"))
    editor = page.get_by_test_id("event-script-editor")
    expect(page.get_by_role("heading", name="Add event script")).to_be_visible()
    # A new script starts with an example that reads the event.
    expect(editor.get_by_label("Script", exact=True)).to_have_value(re.compile(r"event\(\)\.user"))
    editor.get_by_label("Name").fill("follow-alert")
    editor.get_by_label("Script", exact=True).fill("PRINT 'redeem_user'();")
    editor.get_by_role("button", name="Add event script").click()
    # Problems come back in the editor: no event chosen, and a function that only reward scripts may call.
    expect(editor.get_by_text("Choose at least one event.")).to_be_visible()
    expect(editor.get_by_text("'redeem_user' can only be used in reward scripts.")).to_be_visible()
    assert_accessible(page)

    editor.get_by_label("Follows").check()
    editor.get_by_label("Raids").check()
    editor.get_by_label("Script", exact=True).fill(_ALERT)
    editor.get_by_role("button", name="Add event script").click()
    # Adding goes on with the script's page.
    expect(page).to_have_url(re.compile(r"/admin/scripts/event/edit\?name=follow-alert$"))
    expect(page.get_by_role("status").filter(has_text="follow-alert added.")).to_be_visible()
    (event_script,) = data.database.get_event_scripts()
    assert event_script.event_kinds == ["follow", "raid"]

    expect(page.get_by_role("heading", name="Edit follow-alert")).to_be_visible()
    expect(editor.get_by_label("Follows")).to_be_checked()
    expect(editor.get_by_label("Script", exact=True)).to_have_value(_ALERT)
    editor.get_by_label("Raids").uncheck()
    editor.get_by_label("Resubs").check()
    editor.get_by_role("button", name="Save event script").click()
    expect(page.get_by_role("status").filter(has_text="follow-alert saved.")).to_be_visible()
    assert data.database.get_event_scripts()[0].event_kinds == ["follow", "resub_message"]
    assert_accessible(page)

    # Back to the list (saved: no warning).
    page.get_by_test_id("script-editor-back").click()
    expect(page).to_have_url(re.compile(r"/admin/scripts\?trigger=event$"))
    card = page.get_by_test_id("event-script")
    expect(card).to_have_count(1)
    expect(card).to_contain_text("follow-alert")
    expect(card).to_contain_text("Follows")
    expect(card).to_contain_text("Resubs")
    expect(card).not_to_contain_text("Raids")
    filters = page.get_by_role("navigation", name="Filter by trigger")
    expect(filters.get_by_role("link", name="Twitch events")).to_contain_text("1")

    page.get_by_role("link", name="Edit follow-alert").click()
    expect(page).to_have_url(re.compile(r"/admin/scripts/event/edit\?name=follow-alert$"))
    editor.get_by_role("button", name="Delete").click()
    page.get_by_role("dialog", name="Delete follow-alert?").get_by_role("button", name="Delete").click()
    # Deleting goes back to the list.
    expect(page).to_have_url(re.compile(r"/admin/scripts\?trigger=event$"))
    expect(page.get_by_role("status").filter(has_text="follow-alert deleted.")).to_be_visible()
    expect(page.get_by_text("No event scripts yet")).to_be_visible()
    assert data.database.get_scripts() == []


def test_the_event_script_editor_warns_about_unsaved_changes(page: Page, data: E2EData) -> None:
    _add_alert(page)
    editor = page.get_by_test_id("event-script-editor")
    # The Automation group of the menu stays open, with Scripts as the current page.
    if page.viewport_size and page.viewport_size["width"] >= 1024:
        menu = page.get_by_role("navigation", name="Admin sections")
        expect(menu.get_by_role("link", name="Scripts")).to_have_attribute("aria-current", "page")
    editor.get_by_label("Script", exact=True).fill(_CHEER_ALERT + "\nPRINT 1;")
    dialogs: list[str] = []

    def stay(dialog: Dialog) -> None:
        dialogs.append(dialog.type)
        dialog.dismiss()

    page.once("dialog", stay)
    page.get_by_test_id("script-editor-back").click()
    page.wait_for_timeout(300)
    assert dialogs == ["beforeunload"]
    expect(page).to_have_url(re.compile(r"/admin/scripts/event/edit\?name=cheer-alert$"))

    # After saving, leaving doesn't ask.
    editor.get_by_role("button", name="Save event script").click()
    expect(page.get_by_role("status").filter(has_text="cheer-alert saved.")).to_be_visible()
    page.get_by_test_id("script-editor-back").click()
    expect(page).to_have_url(re.compile(r"/admin/scripts\?trigger=event$"))
    assert dialogs == ["beforeunload"]
    script = data.database.get_script("cheer-alert")
    assert script is not None
    assert script.source_code.endswith("PRINT 1;")


def _add_alert(page: Page) -> None:
    """Adds the cheer alert; the page is then the script's editor."""
    page.goto("/admin/scripts/event/new")
    editor = page.get_by_test_id("event-script-editor")
    editor.get_by_label("Name").fill("cheer-alert")
    editor.get_by_label("Cheers").check()
    editor.get_by_label("Script", exact=True).fill(_CHEER_ALERT)
    editor.get_by_role("button", name="Add event script").click()
    expect(page.get_by_role("status").filter(has_text="cheer-alert added.")).to_be_visible()
    expect(page.get_by_role("heading", name="Edit cheer-alert")).to_be_visible()


_CHEER_ALERT: Final = (
    "STORE cheers = 0;\ncheers = cheers + 1;\n"
    + "PRINT 'chat_send'('event_user'() + ' cheered ' + 'event_field'('bits') + ' bits!');\nPRINT cheers;"
)


def test_an_event_script_is_tested_with_a_fake_event(page: Page, data: E2EData, e2e_state: E2EAppState) -> None:
    data.database.store_configuration_setting(ConfigurationSettingKind.SCRIPT_EXECUTION_TIMEOUT, "5")
    _add_alert(page)
    test = page.get_by_test_id("event-script-editor").get_by_test_id("event-script-test")

    # The test starts with the script's event, and shows only its fields.
    expect(test.get_by_label("Event")).to_have_value("cheer")
    expect(test.get_by_label("Bits")).to_have_value("100")
    expect_htmx_settled(page)  # htmx must have processed the page: the select only asks for the fields after that.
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


def test_an_event_script_starts_from_a_template(page: Page, data: E2EData) -> None:
    page.goto("/admin/scripts?trigger=event")
    page.get_by_test_id("new-event-script-from-template").click()
    dialog = page.get_by_role("dialog", name="New from template")
    expect(dialog.get_by_role("listitem")).to_have_count(4)
    assert_accessible(page)

    dialog.get_by_role("link", name="Use template “Welcome raiders”").click()
    expect(page).to_have_url(re.compile(r"/admin/scripts/event/new\?template=raid-welcome$"))
    editor = page.get_by_test_id("event-script-editor")
    expect(editor.get_by_label("Name")).to_have_value("raid-welcome")
    expect(editor.get_by_label("Raids")).to_be_checked()
    expect(editor.get_by_label("Follows")).not_to_be_checked()
    expect(editor.get_by_label("Script", exact=True)).to_have_value(re.compile(r"e\.viewers"))

    editor.get_by_role("button", name="Add event script").click()
    expect(page.get_by_role("status").filter(has_text="raid-welcome added.")).to_be_visible()
    (event_script,) = data.database.get_event_scripts()
    assert event_script.event_kinds == ["raid"]


def test_a_script_is_switched_off_and_on_from_the_list(page: Page, data: E2EData) -> None:
    data.database.add_script(command="hello", source_code="PRINT 'hi';", script_json="{}", stores=[])
    page.goto("/admin/scripts?trigger=command")
    card = page.get_by_test_id("command-script")
    switch = card.get_by_role("switch", name="Active: !hello")
    expect(switch).to_be_checked()
    expect(card).to_contain_text("On")

    switch.uncheck()
    expect(page.get_by_role("status").filter(has_text="!hello is switched off.")).to_be_visible()
    expect(card).to_contain_text("Off: the command answers like an unknown one")
    expect(switch).not_to_be_checked()
    # The switch keeps the focus after its card is replaced.
    expect(switch).to_be_focused()
    script = data.database.get_script("hello")
    assert script is not None and script.is_switched_off
    assert_accessible(page)

    # The editor says so; the test there still works.
    page.get_by_role("link", name="Edit !hello").click()
    expect(page.get_by_test_id("script-switched-off")).to_contain_text("This script is switched off")
    page.go_back()

    page.reload()
    expect(switch).not_to_be_checked()
    switch.check()
    expect(page.get_by_role("status").filter(has_text="!hello is switched on.")).to_be_visible()
    expect(switch).to_be_checked()
    script = data.database.get_script("hello")
    assert script is not None and not script.is_switched_off


def test_add_import_edit_and_delete_a_library_script(
    page: Page, data: E2EData, expected_console_errors: list[str]
) -> None:
    """#331: a library is added on the Scripts page, a command imports it, a change that would break the command is
    refused, and so is deleting the library while it is imported."""
    data.database.store_configuration_setting(ConfigurationSettingKind.SCRIPT_EXECUTION_TIMEOUT, "5")
    page.goto("/admin/scripts?trigger=library")
    expect(page.get_by_text("No libraries yet")).to_be_visible()
    page.get_by_test_id("add-library-script").first.click()
    expect(page).to_have_url(re.compile(r"/admin/scripts/library/new$"))
    expect(page.get_by_role("heading", name="Add library")).to_be_visible()
    editor = page.get_by_test_id("library-script-editor")
    editor.get_by_label("Name").fill("alerts")
    # It starts with an example function.
    expect(editor.get_by_label("Script", exact=True)).to_have_value(re.compile(r"FUNCTION greeting"))
    assert_accessible(page)
    editor.get_by_role("button", name="Add library").click()
    expect(page).to_have_url(re.compile(r"/admin/scripts/library/edit\?name=alerts$"))
    expect(page.get_by_role("status").filter(has_text="alerts added.")).to_be_visible()

    # A command imports it; its test run calls the library's function.
    page.goto("/admin/scripts/command/new")
    command = page.get_by_test_id("command-script-editor")
    command.get_by_label("Chat command").fill("!hello")
    command.get_by_label("Script", exact=True).fill("IMPORT alerts;\nPRINT alerts.greeting('Bob');")
    command.get_by_role("button", name="Run (test)").click()
    expect(command.get_by_test_id("fake-redeem-result")).to_contain_text("Hello, Bob!")
    command.get_by_role("button", name="Add command").click()
    expect(page.get_by_role("status").filter(has_text="!hello added.")).to_be_visible()

    page.goto("/admin/scripts?trigger=library")
    card = page.get_by_test_id("library-script")
    expect(card).to_have_count(1)
    expect(card).to_contain_text("greeting()")
    expect(card).to_contain_text("Imported by hello")
    assert_accessible(page)

    # A change that would break the command isn't saved.
    page.get_by_role("link", name="Edit alerts").click()
    editor.get_by_label("Script", exact=True).fill("FUNCTION welcome(name: string) ~> string {\n    RETURN name;\n}")
    editor.get_by_role("button", name="Save library").click()
    expect(editor).to_contain_text("wouldn't compile anymore")
    expect(editor).to_contain_text("hello:")
    library = data.database.get_script("alerts")
    assert library is not None and "welcome" not in library.source_code

    # Deleting it is refused while it is imported (409).
    expected_console_errors.append("409")
    page.goto("/admin/scripts/library/edit?name=alerts")
    editor.get_by_role("button", name="Delete").click()
    page.get_by_role("dialog", name="Delete alerts?").get_by_role("button", name="Delete").click()
    expect(page.get_by_role("alert").or_(page.get_by_role("status")).filter(has_text="import")).to_be_visible()
    assert data.database.get_script("alerts") is not None
