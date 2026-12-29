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

_COUNTER: Final = 'store count: Int = 0;\n\nfunction main() {\n    count += 1;\n    chat.reply("Count: {count}");\n}\n'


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
    test = editor.get_by_test_id("script-v3-test")
    test.get_by_role("button", name="Run test").click()
    result = test.get_by_test_id("fake-redeem-result")
    expect(result).to_contain_text("The script answers")
    expect(result).to_contain_text("Count: 1")
    expect(result).to_contain_text("0 → 1")

    editor.get_by_role("button", name="Add command").click()
    # Adding goes on with the script's page.
    expect(page).to_have_url(re.compile(r"/admin/scripts/command/edit\?name=counter$"))
    expect(page.get_by_role("status").filter(has_text="!counter added.")).to_be_visible()
    expect(page.get_by_role("heading", name="Edit !counter")).to_be_visible()
    expect(editor.get_by_label("Script", exact=True)).to_have_value(_COUNTER)
    editor.get_by_label("Who may run it").select_option(label="Moderators (and the broadcaster)")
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
    expect(card).to_contain_text("Moderators")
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


_ALERT: Final = 'function main() {\n    chat.send("Thanks for the follow!");\n}\n'


def test_add_edit_and_delete_an_event_script(page: Page, data: E2EData) -> None:
    page.goto("/admin/scripts?trigger=event")
    expect(page.get_by_text("No event scripts yet")).to_be_visible()

    # The editor is a page of its own (#436).
    page.get_by_test_id("add-event-script").first.click()
    expect(page).to_have_url(re.compile(r"/admin/scripts/event/new$"))
    editor = page.get_by_test_id("event-script-editor")
    expect(page.get_by_role("heading", name="Add event script")).to_be_visible()
    # A new script starts with an example.
    expect(editor.get_by_label("Script", exact=True)).to_have_value(re.compile("chat.send"))
    editor.get_by_label("Name").fill("follow-alert")
    editor.get_by_role("button", name="Add event script").click()
    # Problems come back in the editor: no event chosen, and a name that isn't snake_case.
    expect(editor.get_by_text("Choose at least one event.")).to_be_visible()
    expect(editor.get_by_text("A script name is snake_case")).to_be_visible()
    assert_accessible(page)

    editor.get_by_label("Follows").check()
    editor.get_by_label("Raids").check()
    editor.get_by_label("Name").fill("follow_alert")
    editor.get_by_label("Script", exact=True).fill(_ALERT)
    editor.get_by_role("button", name="Add event script").click()
    # Adding goes on with the script's page.
    expect(page).to_have_url(re.compile(r"/admin/scripts/event/edit\?name=follow_alert$"))
    expect(page.get_by_role("status").filter(has_text="follow_alert added.")).to_be_visible()
    (event_script,) = data.database.get_event_scripts()
    assert event_script.event_kinds == ["follow", "raid"]

    expect(page.get_by_role("heading", name="Edit follow_alert")).to_be_visible()
    expect(editor.get_by_label("Follows")).to_be_checked()
    expect(editor.get_by_label("Script", exact=True)).to_have_value(_ALERT)
    editor.get_by_label("Raids").uncheck()
    editor.get_by_label("Resubs").check()
    editor.get_by_role("button", name="Save event script").click()
    expect(page.get_by_role("status").filter(has_text="follow_alert saved.")).to_be_visible()
    assert data.database.get_event_scripts()[0].event_kinds == ["follow", "resub_message"]
    assert_accessible(page)

    # Back to the list (saved: no warning).
    page.get_by_test_id("script-editor-back").click()
    expect(page).to_have_url(re.compile(r"/admin/scripts\?trigger=event$"))
    card = page.get_by_test_id("event-script")
    expect(card).to_have_count(1)
    expect(card).to_contain_text("follow_alert")
    expect(card).to_contain_text("Follows")
    expect(card).to_contain_text("Resubs")
    expect(card).not_to_contain_text("Raids")
    filters = page.get_by_role("navigation", name="Filter by trigger")
    expect(filters.get_by_role("link", name="Twitch events")).to_contain_text("1")

    page.get_by_role("link", name="Edit follow_alert").click()
    expect(page).to_have_url(re.compile(r"/admin/scripts/event/edit\?name=follow_alert$"))
    editor.get_by_role("button", name="Delete").click()
    page.get_by_role("dialog", name="Delete follow_alert?").get_by_role("button", name="Delete").click()
    # Deleting goes back to the list.
    expect(page).to_have_url(re.compile(r"/admin/scripts\?trigger=event$"))
    expect(page.get_by_role("status").filter(has_text="follow_alert deleted.")).to_be_visible()
    expect(page.get_by_text("No event scripts yet")).to_be_visible()
    assert data.database.get_scripts() == []


def test_the_event_script_editor_warns_about_unsaved_changes(page: Page, data: E2EData) -> None:
    _add_alert(page)
    editor = page.get_by_test_id("event-script-editor")
    # The Automation group of the menu stays open, with Scripts as the current page.
    if page.viewport_size and page.viewport_size["width"] >= 1024:
        menu = page.get_by_role("navigation", name="Admin sections")
        expect(menu.get_by_role("link", name="Scripts")).to_have_attribute("aria-current", "page")
    editor.get_by_label("Script", exact=True).fill(_CHEER_ALERT + "// Changed.\n")
    dialogs: list[str] = []

    def stay(dialog: Dialog) -> None:
        dialogs.append(dialog.type)
        dialog.dismiss()

    page.once("dialog", stay)
    page.get_by_test_id("script-editor-back").click()
    page.wait_for_timeout(300)
    assert dialogs == ["beforeunload"]
    expect(page).to_have_url(re.compile(r"/admin/scripts/event/edit\?name=cheer_alert$"))

    # After saving, leaving doesn't ask.
    editor.get_by_role("button", name="Save event script").click()
    expect(page.get_by_role("status").filter(has_text="cheer_alert saved.")).to_be_visible()
    page.get_by_test_id("script-editor-back").click()
    expect(page).to_have_url(re.compile(r"/admin/scripts\?trigger=event$"))
    assert dialogs == ["beforeunload"]
    script = data.database.get_script("cheer_alert")
    assert script is not None
    assert script.source_code.endswith("// Changed.\n")


def _add_alert(page: Page) -> None:
    """Adds the cheer alert; the page is then the script's editor."""
    page.goto("/admin/scripts/event/new")
    editor = page.get_by_test_id("event-script-editor")
    editor.get_by_label("Name").fill("cheer_alert")
    editor.get_by_label("Cheers").check()
    editor.get_by_label("Script", exact=True).fill(_CHEER_ALERT)
    editor.get_by_role("button", name="Add event script").click()
    expect(page.get_by_role("status").filter(has_text="cheer_alert added.")).to_be_visible()
    expect(page.get_by_role("heading", name="Edit cheer_alert")).to_be_visible()


_CHEER_ALERT: Final = """\
store cheers: Int = 0;

function main(trigger: Trigger) {
    let Trigger::Cheer(cheer) = trigger;
    let who = cheer.user?.name ?? "Anonymous";
    cheers += 1;
    chat.send("{who} cheered {cheer.bits} bits!");
}
"""


def test_an_event_script_starts_from_a_template(page: Page, data: E2EData) -> None:
    page.goto("/admin/scripts?trigger=event")
    page.get_by_test_id("new-event-script-from-template").click()
    dialog = page.get_by_role("dialog", name="New from template")
    expect(dialog.get_by_role("listitem")).to_have_count(4)
    assert_accessible(page)

    dialog.get_by_role("link", name="Use template “Welcome raiders”").click()
    expect(page).to_have_url(re.compile(r"/admin/scripts/event/new\?template=raid_welcome$"))
    editor = page.get_by_test_id("event-script-editor")
    expect(editor.get_by_label("Name")).to_have_value("raid_welcome")
    expect(editor.get_by_label("Raids")).to_be_checked()
    expect(editor.get_by_label("Follows")).not_to_be_checked()
    expect(editor.get_by_label("Script", exact=True)).to_have_value(re.compile(r"event\.viewers"))

    editor.get_by_role("button", name="Add event script").click()
    expect(page.get_by_role("status").filter(has_text="raid_welcome added.")).to_be_visible()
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


def test_switched_off_scripts_are_listed_last(page: Page, data: E2EData) -> None:
    for command in ("alpha", "bravo", "charlie"):
        data.database.add_script(command=command, source_code="PRINT 'hi';", script_json="{}", stores=[])
    data.database.set_script_switched_off("alpha", True)
    page.goto("/admin/scripts?trigger=command")
    cards = page.get_by_test_id("command-script")
    # The switched-off script is listed below all switched-on ones (#496).
    expect(cards).to_have_text([re.compile("!bravo"), re.compile("!charlie"), re.compile("!alpha")])

    # Switching it on moves it up to its place.
    switch = page.get_by_role("switch", name="Active: !alpha")
    switch.check()
    expect(page.get_by_role("status").filter(has_text="!alpha is switched on.")).to_be_visible()
    expect(cards).to_have_text([re.compile("!alpha"), re.compile("!bravo"), re.compile("!charlie")])
    expect(switch).to_be_focused()

    # Switching another one off moves it down.
    page.get_by_role("switch", name="Active: !bravo").uncheck()
    expect(cards).to_have_text([re.compile("!alpha"), re.compile("!charlie"), re.compile("!bravo")])
    assert_accessible(page)
