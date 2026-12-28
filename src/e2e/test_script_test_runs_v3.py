"""End-to-end tests of the Test section of new-language scripts (#491, PR 20; spec §7.7), with the developer flag
`CHATBOT2K_SCRIPTING_V3` on: a fake command from a chosen sender (the permission setting is checked against its roles),
a fake event whose fields follow the chosen trigger, the preview timeline, and a test on stream through the fake bot.
Only fakes: nothing reaches Twitch or Discord."""

from typing import Final

import pytest
from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.config import SCRIPTING_V3_ENV_VARIABLE
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from e2e.helpers import dismiss_toasts
from e2e.helpers import expect_htmx_settled
from e2e.server import E2EAppState

_GREET: Final = """\
store greetings: Int = 0;

function main(name: String) {
    log("origin: {run.origin():?}");
    greetings += 1;
    chat.reply("Hello, {name}!");
}
"""
_RAID: Final = """\
function main(trigger: Trigger) {
    match trigger {
        Trigger::Follow(event) => chat.send("Thanks, {event.user.name}!"),
        Trigger::Raid(event) => {
            time.wait(2s);
            chat.send("Welcome, {event.viewers} raiders of {event.user.name}!");
        }
    }
}
"""


@pytest.fixture(autouse=True)
def flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """The developer flag is on (the e2e server runs in this process and reads it on every request)."""
    monkeypatch.setenv(SCRIPTING_V3_ENV_VARIABLE, "1")


def test_a_command_script_is_tested_with_a_fake_sender(page: Page, data: E2EData, e2e_state: E2EAppState) -> None:
    data.database.store_configuration_setting(ConfigurationSettingKind.SCRIPT_EXECUTION_TIMEOUT, "5")
    page.goto("/admin/scripts/command/new?language=3")
    editor: Final = page.get_by_test_id("command-script-editor")
    editor.get_by_label("Chat command").fill("!greet")
    editor.get_by_label("Script", exact=True).fill(_GREET)
    editor.get_by_label("Who may run it").select_option(label="Moderators (and the broadcaster)")
    test: Final = editor.get_by_test_id("script-v3-test")
    expect(test.get_by_label("Trigger")).to_have_value("command")
    expect(test.get_by_label("Platform")).to_have_value("Twitch")

    # A VIP may not run it (the sender is the broadcaster at first).
    expect(test.get_by_label("Broadcaster", exact=True)).to_be_checked()
    test.get_by_label("Broadcaster", exact=True).uncheck()
    test.get_by_label("VIPs", exact=True).check()
    test.get_by_label("Arguments").fill("Bob")
    test.get_by_role("button", name="Run test").click()
    result: Final = test.get_by_test_id("fake-redeem-result")
    expect(result).to_contain_text("The script doesn't run")
    expect(result).to_contain_text("Only members of the role Moderators may run this script.")

    # A moderator may: the preview lists what would happen; nothing is sent, nothing stored.
    test.get_by_label("Moderators", exact=True).check()
    test.get_by_role("button", name="Run test").click()
    expect(result).to_contain_text("sends the command")
    expect(result).to_contain_text("origin: RunOrigin::TestPreview")
    expect(result).to_contain_text("The script answers")
    expect(result).to_contain_text("Hello, Bob!")
    expect(result).to_contain_text("greetings")
    expect(result).to_contain_text("0 → 1")
    assert e2e_state.sent_chat_messages == []
    assert_accessible(page)

    # On stream, without the bot running: it says so; with it, the answer is sent.
    test.get_by_label("On stream: for real").check()
    test.get_by_role("button", name="Run test").click()
    expect(result).to_contain_text("The bot isn't running")
    e2e_state.use_event_script_handler()
    test.get_by_role("button", name="Run test").click()
    expect(result).to_contain_text("The script sent a chat message")
    expect(result).to_contain_text("origin: RunOrigin::TestOnStream")
    assert e2e_state.sent_chat_messages == ["Hello, Bob!"]
    assert data.database.get_scripts() == []  # Testing doesn't save.


def test_an_event_script_is_tested_with_a_fake_event(page: Page, data: E2EData, e2e_state: E2EAppState) -> None:
    data.database.store_configuration_setting(ConfigurationSettingKind.SCRIPT_EXECUTION_TIMEOUT, "5")
    page.goto("/admin/scripts/event/new?language=3")
    editor: Final = page.get_by_test_id("event-script-editor")
    editor.get_by_label("Script", exact=True).fill(_RAID)
    editor.get_by_label("Follows", exact=True).check()
    test: Final = editor.get_by_test_id("script-v3-test")

    # The fields follow the chosen trigger.
    expect_htmx_settled(page)
    test.get_by_label("Trigger").select_option("raid")
    expect(test.get_by_label("Raiders")).to_have_value("25")
    test.get_by_role("button", name="Run test").click()
    result: Final = test.get_by_test_id("fake-redeem-result")
    expect(result).to_contain_text("The script has no trigger “Twitch event: raid”")

    # With the trigger on, it runs; the wait is skipped in the preview.
    editor.get_by_label("Raids", exact=True).check()
    test.get_by_label("Raiding channel").fill("Alice")
    test.get_by_label("Raiders").fill("42")
    test.get_by_role("button", name="Run test").click()
    expect(result.get_by_test_id("fake-redeem-entry").first).to_contain_text("Alice")
    expect(result).to_contain_text("A wait is skipped")
    expect(result).to_contain_text("Welcome, 42 raiders of Alice!")
    expect(result).to_contain_text("The script finished")
    assert e2e_state.sent_chat_messages == []
    assert data.database.get_recent_twitch_events(limit=10) == []
    assert_accessible(page)


def test_the_run_button_runs_the_saved_script_for_real_after_asking(
    page: Page, data: E2EData, e2e_state: E2EAppState
) -> None:
    data.database.store_configuration_setting(ConfigurationSettingKind.SCRIPT_EXECUTION_TIMEOUT, "5")
    page.goto("/admin/scripts/command/new?language=3")
    editor = page.get_by_test_id("command-script-editor")
    expect(editor.get_by_test_id("script-run-button")).to_have_count(0)  # Not saved yet.
    editor.get_by_label("Chat command").fill("!greet")
    editor.get_by_label("Script", exact=True).fill(_GREET)
    editor.get_by_role("button", name="Add command").click()
    expect(page).to_have_url("/admin/scripts/command/edit?name=greet")
    e2e_state.use_event_script_handler()

    # The dialog asks first; Cancel runs nothing.
    editor = page.get_by_test_id("command-script-editor")
    with page.expect_response(lambda response: "/admin/scripts/v3/run" in response.url):
        editor.get_by_test_id("script-run-button").click()
    expect_htmx_settled(page)
    dialog: Final = page.get_by_test_id("script-run-dialog")
    expect(dialog).to_contain_text("This acts on stream")
    expect(page.get_by_role("heading", name="Run “greet” now?")).to_be_visible()
    expect(dialog.get_by_label("Trigger")).to_have_value("command")
    expect(dialog.get_by_label("Sender")).to_have_count(0)  # The broadcaster runs it.
    assert_accessible(page)
    dialog.get_by_role("button", name="Cancel").click()
    expect(dialog).to_be_hidden()
    assert e2e_state.sent_chat_messages == []

    with page.expect_response(lambda response: "/admin/scripts/v3/run" in response.url):
        editor.get_by_test_id("script-run-button").click()
    expect_htmx_settled(page)  # The dialog's content is loaded again.
    dismiss_toasts(page)
    dialog.get_by_label("Arguments").fill("Bob")
    dialog.get_by_test_id("confirm-script-run").click()
    expect(page.get_by_text("“greet” is running.")).to_be_visible()
    expect(dialog).to_be_hidden()

    # The run is in the Event Log, as the broadcaster's, with the origin RunButton; the stored value changed.
    page.goto("/admin/event-log")
    expect(page.get_by_text("ran “greet” as “Chat command” with the Run button")).to_be_visible()
    expect(page.get_by_text("origin: RunOrigin::RunButton")).to_be_visible()
    assert e2e_state.sent_chat_messages == ["Hello, Bob!"]

    # The Scripts page's card has the Run button too.
    page.goto("/admin/scripts?trigger=command")
    expect(page.get_by_test_id("command-script").get_by_test_id("script-run-button")).to_be_visible()
