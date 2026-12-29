"""End-to-end tests for the code editor of the script editors (#634): CodeMirror in place of the code field, with the
v3 highlighting, indentation and the keyboard shortcuts decided in #634."""

import re
from typing import Final

from playwright.sync_api import Locator
from playwright.sync_api import Page
from playwright.sync_api import expect

from e2e.helpers import E2EData
from e2e.helpers import assert_accessible

_CODE: Final = 'function main() {\n    let a = 1;\n    let b = 2;\n    chat.reply("{a} {b}");\n}\n'


def _open(page: Page, code: str = _CODE) -> tuple[Locator, Locator]:
    """Opens "Add command" with `code`; returns the hidden code field and the editor's content."""
    page.goto("/admin/scripts/command/new")
    editor: Final = page.get_by_test_id("command-script-editor")
    field: Final = editor.get_by_label("Script", exact=True)
    content: Final = editor.locator(".cm-content")
    expect(content).to_be_visible()
    field.fill(code)
    expect(content).to_contain_text(code.splitlines()[-1])
    return field, content


def _go_to_line(page: Page, content: Locator, line: int) -> None:
    content.locator(".cm-line").nth(line - 1).click()
    page.keyboard.press("End")


def test_the_editor_replaces_the_code_field(page: Page, data: E2EData) -> None:
    field, content = _open(page)
    expect(field).to_have_class(re.compile("code-editor-source"))
    # Highlighting: keywords, strings and the interpolation have colours of their own.
    keyword: Final = content.locator("span", has_text=re.compile(r"^function$")).first
    string: Final = content.locator("span", has_text=re.compile(r'^"$')).first
    expect(keyword).to_be_visible()
    keyword_color: Final = keyword.evaluate("element => getComputedStyle(element).color")
    string_color: Final = string.evaluate("element => getComputedStyle(element).color")
    plain_color: Final = content.evaluate("element => getComputedStyle(element).color")
    assert len({keyword_color, string_color, plain_color}) == 3  # noqa: PLR2004
    assert_accessible(page)

    # Typing in the editor reaches the form's field.
    _go_to_line(page, content, 3)
    page.keyboard.type(" // b")
    expect(field).to_have_value(re.compile(r"let b = 2; // b\n"))


def test_enter_indents_and_tab_indents_and_outdents(page: Page, data: E2EData) -> None:
    field, content = _open(page, "function main() {\n}\n")
    _go_to_line(page, content, 1)
    page.keyboard.press("Enter")
    page.keyboard.type("log(1);")
    expect(field).to_have_value("function main() {\n    log(1);\n}\n")
    page.keyboard.press("Tab")
    expect(field).to_have_value("function main() {\n        log(1);\n}\n")
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Shift+Tab")
    expect(field).to_have_value("function main() {\nlog(1);\n}\n")


def test_comment_undo_and_redo(page: Page, data: E2EData) -> None:
    field, content = _open(page)
    _go_to_line(page, content, 2)
    page.keyboard.press("Control+/")
    expect(field).to_have_value(re.compile(r"\n    // let a = 1;\n"))
    page.keyboard.press("Control+z")
    expect(field).to_have_value(_CODE)
    page.keyboard.press("Control+Shift+Z")  # (Shift makes it a capital Z, as on a keyboard.)
    expect(field).to_have_value(re.compile(r"\n    // let a = 1;\n"))
    page.keyboard.press("Control+/")
    expect(field).to_have_value(_CODE)


def test_line_shortcuts(page: Page, data: E2EData) -> None:
    field, content = _open(page)
    _go_to_line(page, content, 2)
    page.keyboard.press("Alt+ArrowDown")
    expect(field).to_have_value(re.compile(r"let b = 2;\n    let a = 1;\n"))
    page.keyboard.press("Alt+ArrowUp")
    expect(field).to_have_value(_CODE)
    page.keyboard.press("Control+d")
    expect(field).to_have_value(re.compile(r"let a = 1;\n    let a = 1;\n    let b = 2;"))
    page.keyboard.press("Control+y")
    expect(field).to_have_value(_CODE)


def test_find(page: Page, data: E2EData) -> None:
    _, content = _open(page)
    _go_to_line(page, content, 1)
    page.keyboard.press("Control+f")
    search: Final = page.locator(".cm-search input[name=search]")
    expect(search).to_be_focused()
    page.keyboard.type("let")
    expect(content.locator(".cm-searchMatch")).to_have_count(2)
    page.keyboard.press("Escape")
    expect(search).to_have_count(0)


def test_format_and_save_shortcuts(page: Page, data: E2EData) -> None:
    field, content = _open(page, 'function main() { chat.reply("hi"); }\n')
    page.get_by_test_id("command-script-editor").get_by_label("Chat command").fill("!hi")
    _go_to_line(page, content, 1)
    page.keyboard.press("Shift+Alt+F")
    expect(field).to_have_value('function main() {\n    chat.reply("hi");\n}\n')
    content.click()
    page.keyboard.press("Control+s")
    expect(page).to_have_url(re.compile(r"/admin/scripts/command/edit\?name=hi$"))
    expect(page.get_by_role("status").filter(has_text="!hi added.")).to_be_visible()


def test_a_problem_selects_its_place_in_the_editor(page: Page, data: E2EData) -> None:
    _, content = _open(page, "function main() {\n    chat.reply(missing);\n}\n")
    problem: Final = page.get_by_test_id("script-diagnostic").get_by_role("button")
    expect(problem).to_have_text("Line 2, column 16")
    problem.click()
    expect(content).to_be_focused()
    selected: Final = page.evaluate("document.getSelection().toString()")
    assert selected == "missing"


def test_problems_are_underlined_with_their_message_and_fix(page: Page, data: E2EData) -> None:
    field, content = _open(page, 'function main() {\n    chat.reply("a } b");\n}\n')
    underline: Final = content.locator(".cm-lintRange-error")
    expect(underline).to_have_count(1)
    expect(underline).to_have_text("}")
    expect(page.locator(".cm-lint-marker-error")).to_have_count(1)
    underline.hover()
    tooltip: Final = page.locator(".cm-tooltip-lint")
    expect(tooltip).to_contain_text("`}}`")
    tooltip.get_by_role("button", name="Replace with }}").click()
    expect(field).to_have_value('function main() {\n    chat.reply("a }} b");\n}\n')
    expect(page.get_by_test_id("script-diagnostics")).to_contain_text("No problems found.")
    expect(underline).to_have_count(0)
