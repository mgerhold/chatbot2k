"""End-to-end tests for the editor for visual scripting (#436): the "Blocks | Code" tabs of the event script editor.
The blocks show the code, edits of the blocks change the code, and on small screens there is only the code field."""

import os
import re
from typing import Final

from playwright.sync_api import Page
from playwright.sync_api import expect

from e2e.helpers import Viewport

_SCRIPT: Final = "\n".join(
    [
        "LET bits = event_field('bits');",
        "IF bits == '1000' {",
        "    chat.send('Thank you, ' + event_user() + '!');",
        "} ELSE {",
        "    tts.say('Thanks');",
        "}",
        "'!other'();",
    ]
)
# Set to a directory to keep screenshots of the editor (for reviews of the theme).
_SCREENSHOTS: Final = os.environ.get("CHATBOT2K_E2E_SCREENSHOTS")


def test_the_blocks_tab_shows_and_edits_the_code(page: Page, viewport: Viewport) -> None:
    page.goto("/admin/scripts?trigger=event")
    page.get_by_test_id("add-event-script").first.click()
    sheet = page.get_by_role("dialog", name="Add event script")
    code = sheet.get_by_label("Script", exact=True)
    blocks_tab = sheet.get_by_role("tab", name="Blocks")
    if viewport.is_mobile:
        # Desktop only: on small screens there is only the code field (and Blockly isn't loaded).
        expect(blocks_tab).to_be_hidden()
        expect(sheet.get_by_text("On larger screens, the script can also be built from blocks.")).to_be_visible()
        expect(code).to_be_visible()
        return
    expect(sheet.get_by_text("On larger screens")).to_be_hidden()
    code.fill(_SCRIPT)

    blocks_tab.click()
    expect(blocks_tab).to_have_attribute("aria-selected", "true")
    workspace = sheet.get_by_test_id("blocks-workspace")
    expect(workspace.locator(".blocklyMainBackground")).to_be_visible()
    expect(code).to_be_hidden()
    canvas = workspace.locator(".blocklyBlockCanvas")
    expect(canvas.get_by_text("send to chat", exact=True)).to_be_visible()
    expect(canvas.get_by_text("event field", exact=True)).to_be_visible()
    expect(canvas.get_by_text("user of the event", exact=True)).to_be_visible()
    # The quoted script call has no block: it is a raw code block that keeps it as written.
    expect(canvas.get_by_text("'!other'();", exact=True)).to_be_visible()
    # Opening the blocks doesn't change the code.
    expect(code).to_have_value(_SCRIPT)
    if _SCREENSHOTS:
        page.screenshot(path=f"{_SCREENSHOTS}/blocks-editor.png")
        workspace.get_by_role("treeitem", name="Overlay").click()
        page.wait_for_timeout(300)
        page.screenshot(path=f"{_SCREENSHOTS}/blocks-editor-toolbox.png")
        workspace.get_by_role("treeitem", name="Overlay").click()

    # Editing a text field of a block changes the code.
    canvas.get_by_text("Thanks", exact=True).click()
    editor = page.locator(".blocklyHtmlInput")
    expect(editor).to_be_visible()
    editor.fill("Danke")
    editor.press("Enter")
    # The context menu of the IF block adds an ELSE IF branch (Blockly's menus work inside the modal dialog).
    canvas.get_by_text("if", exact=True).click(button="right")
    page.get_by_role("menuitem", name="Add “else if”").click()
    expect(canvas.get_by_text("else if", exact=True)).to_be_visible()
    sheet.get_by_role("tab", name="Code").click()
    expect(code).to_be_visible()
    expect(code).to_have_value(re.compile(r"tts\.say\('Danke'\);"))
    expect(code).to_have_value(re.compile(r"\} ELSE IF  \{"))
    expect(code).to_have_value(re.compile(r"'!other'\(\);$"))

    # Code with errors can't be opened as blocks.
    code.fill("LET x = ;")
    blocks_tab.click()
    expect(sheet.get_by_role("alert")).to_contain_text("The code can't be opened as blocks until this is fixed")
    expect(sheet.get_by_role("tab", name="Code")).to_have_attribute("aria-selected", "true")
    expect(code).to_be_visible()


def test_saving_from_the_blocks_tab_saves_the_code(page: Page, viewport: Viewport) -> None:
    if viewport.is_mobile:
        return
    page.goto("/admin/scripts?trigger=event")
    page.get_by_test_id("add-event-script").first.click()
    sheet = page.get_by_role("dialog", name="Add event script")
    sheet.get_by_label("Name").fill("thanks")
    sheet.get_by_label("Follow").check()
    sheet.get_by_label("Script", exact=True).fill("chat.send('Hi');")
    sheet.get_by_role("tab", name="Blocks").click()
    canvas = sheet.get_by_test_id("blocks-workspace").locator(".blocklyBlockCanvas")
    canvas.get_by_text("Hi", exact=True).click()
    editor = page.locator(".blocklyHtmlInput")
    editor.fill("Hello")
    editor.press("Enter")
    # Saved right away, before the code field was updated: the editor writes the code first.
    sheet.get_by_role("button", name="Add event script").click()
    expect(page.get_by_role("status").filter(has_text="thanks added.")).to_be_visible()
    page.get_by_role("button", name="Edit thanks").click()
    editor_sheet = page.get_by_role("dialog", name="Edit thanks")
    # The last used tab is remembered: the editor opens with the blocks.
    expect(editor_sheet.get_by_role("tab", name="Blocks")).to_have_attribute("aria-selected", "true")
    editor_sheet.get_by_role("tab", name="Code").click()
    expect(editor_sheet.get_by_label("Script", exact=True)).to_have_value("chat.send('Hello');")
