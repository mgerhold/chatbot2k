"""End-to-end tests of the script editors with new-language scripts (#491, PR 19), with the developer flag
`CHATBOT2K_SCRIPTING_V3` on: the live check lists the problems with their positions (a position selects its place in
the code), Format writes the canonical code, the settings feed the check, and saving creates the script."""

import re
from typing import Final

import pytest
from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.config import SCRIPTING_V3_ENV_VARIABLE
from e2e.helpers import E2EData
from e2e.helpers import assert_accessible

_GREET: Final = 'function main(name: String) {\n    chat.reply("Hello, {name}!");\n}\n'
_BROKEN: Final = "function main() {\n    let x = ;\n}\n"
_MESSY: Final = 'function main(name:String){chat.reply("Hello, {name}!");}'
_FOLLOW: Final = """\
function main(trigger: Trigger) {
    match trigger {
        Trigger::Follow(follow) => chat.send("Thanks, {follow.user.name}!"),
    }
}
"""


@pytest.fixture(autouse=True)
def flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """The developer flag is on (the e2e server runs in this process and reads it on every request)."""
    monkeypatch.setenv(SCRIPTING_V3_ENV_VARIABLE, "1")


def test_add_a_command_script_with_the_live_check_and_format(page: Page, data: E2EData) -> None:
    page.goto("/admin/scripts/command/new")
    page.get_by_test_id("script-language-switch").click()
    expect(page).to_have_url(re.compile(r"/admin/scripts/command/new\?language=3$"))
    editor: Final = page.get_by_test_id("command-script-editor")
    code: Final = editor.get_by_label("Script", exact=True)
    problems: Final = editor.get_by_test_id("script-diagnostics")
    # The starting code is checked when the page opens.
    expect(problems).to_contain_text("No problems found.")
    assert_accessible(page)

    code.fill(_BROKEN)
    expect(problems).to_contain_text("1 problem in the code")
    expect(problems).to_contain_text("expected an expression, found `;`")
    expect(code).to_have_attribute("aria-invalid", "true")
    # The position selects the place in the code.
    problems.get_by_role("button", name="Line 2, column 13").click()
    expect(code).to_be_focused()
    assert code.evaluate("element => [element.selectionStart, element.selectionEnd]") == [30, 31]
    assert_accessible(page)

    # Format writes the canonical code (not while it has syntax errors).
    editor.get_by_role("button", name="Format").click()
    expect(page.get_by_role("status").filter(has_text="syntax errors")).to_be_visible()
    code.fill(_MESSY)
    editor.get_by_role("button", name="Format").click()
    expect(code).to_have_value(_GREET)
    expect(problems).to_contain_text("No problems found.")

    # The settings feed the check: `obs.*` needs "may control OBS".
    code.fill('function main() {\n    let _ = obs.scene("Main");\n}\n')
    expect(problems).to_contain_text('turn on the script setting "may control OBS"')
    editor.get_by_label("May control OBS").check()
    expect(problems).to_contain_text("No problems found.")

    editor.get_by_label("Chat command").fill("!scene")
    editor.get_by_label("Who may run it").select_option(label="Moderators (and the broadcaster)")
    editor.get_by_role("button", name="Add command").click()
    expect(page).to_have_url(re.compile(r"/admin/scripts/command/edit\?name=scene$"))
    expect(page.get_by_role("status").filter(has_text="!scene added.")).to_be_visible()
    script: Final = data.database.get_script("scene")
    assert script is not None
    assert (script.language_version, script.permission, script.may_control_obs) == (3, "role:4", True)
    expect(editor.get_by_label("Who may run it")).to_have_value("role:4")
    expect(editor.get_by_label("May control OBS")).to_be_checked()


def test_the_events_of_an_event_script_feed_the_live_check(page: Page, data: E2EData) -> None:
    page.goto("/admin/scripts/event/new?language=3")
    editor: Final = page.get_by_test_id("event-script-editor")
    problems: Final = editor.get_by_test_id("script-diagnostics")
    expect(problems).to_contain_text("The script needs a trigger.")

    editor.get_by_label("Script", exact=True).fill(_FOLLOW)
    editor.get_by_label("Follows", exact=True).check()
    expect(problems).to_contain_text("No problems found.")
    editor.get_by_label("Follows", exact=True).uncheck()
    editor.get_by_label("Raids", exact=True).check()
    expect(problems).to_contain_text("problem")
    expect(problems).not_to_contain_text("No problems found.")
    editor.get_by_label("Raids", exact=True).uncheck()
    editor.get_by_label("Follows", exact=True).check()

    editor.get_by_label("Name").fill("follow_alert")
    editor.get_by_role("button", name="Add event script").click()
    expect(page).to_have_url(re.compile(r"/admin/scripts/event/edit\?name=follow_alert$"))
    script: Final = data.database.get_script("follow_alert")
    assert script is not None and (script.language_version, script.source_code) == (3, _FOLLOW)
    assert_accessible(page)
