"""End-to-end tests for the code editor of the script editors (#634): CodeMirror in place of the code field, with the
v3 highlighting, indentation and the keyboard shortcuts decided in #634."""

import re
from typing import Final

from playwright.sync_api import Locator
from playwright.sync_api import Page
from playwright.sync_api import expect

from e2e.helpers import E2EData
from e2e.helpers import Viewport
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
    # Highlighting: keywords, strings and the interpolation have colors of their own.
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


def _wait_for_the_check(page: Page, field: Locator) -> None:
    """Waits until the live check has checked the field's code (its result is what the editor's analysis uses)."""
    page.wait_for_function(
        "field => field.scriptCheckResult?.text === field.value", arg=field.element_handle(), timeout=10_000
    )


def _complete(page: Page, content: Locator, line: int, text: str) -> Locator:
    """Types `text` at the end of `line` and opens the completion (Ctrl+Space); returns its list."""
    _go_to_line(page, content, line)
    page.keyboard.type(text)
    page.keyboard.press("Control+Space")
    completion: Final = page.locator(".cm-tooltip-autocomplete")
    expect(completion).to_be_visible()
    return completion


def test_completion_offers_namespaces_names_in_scope_and_members(page: Page, data: E2EData) -> None:
    field, content = _open(page, 'function main() {\n    let total = 1;\n    let word = "hi";\n    log(total);\n}\n')
    _wait_for_the_check(page, field)

    completion = _complete(page, content, 4, "\n    tot")
    expect(completion.get_by_role("option", name=re.compile("^total"))).to_contain_text("let total: Int")
    page.keyboard.press("Escape")
    expect(completion).to_have_count(0)

    page.keyboard.type(";\n    word.up")
    page.keyboard.press("Control+Space")
    upper: Final = completion.get_by_role("option", name=re.compile("^upper"))
    expect(upper).to_be_visible()
    page.wait_for_timeout(200)  # (CodeMirror ignores Enter right after the list opens.)
    page.keyboard.press("Enter")
    expect(field).to_have_value(re.compile(r"word\.upper\("))

    page.keyboard.press("End")
    page.keyboard.type(";\n    chat.")
    expect(completion.get_by_role("option", name=re.compile("^reply"))).to_contain_text("chat.reply(text: String)")
    # The selected built-in's description shows beside the list (#663).
    page.keyboard.type("rep")
    expect(page.locator(".cm-completionInfo")).to_contain_text("Answers the chat message that started the run")


def test_completion_offers_the_names_of_name_types(page: Page, data: E2EData) -> None:
    data.add_clip("airhorn")
    field, content = _open(page, "function main() {\n    log(1);\n}\n")
    _wait_for_the_check(page, field)
    completion: Final = _complete(page, content, 2, '\n    sound.clip("air')
    completion.get_by_role("option", name=re.compile("^airhorn")).click()
    expect(field).to_have_value(re.compile(r'sound\.clip\("airhorn'))


def test_assets_are_completed_by_name_and_inserted_by_id(page: Page, data: E2EData) -> None:
    """Scripts refer to assets by ID (#704): completion offers their names and inserts their IDs, pointing at an ID
    shows the asset's name and kind, and a name gets a quick fix with the ID."""
    field, content = _open(page, "function main() {\n    log(1);\n}\n")
    _wait_for_the_check(page, field)
    completion: Final = _complete(page, content, 2, '\n    sound.play("chi')
    option: Final = completion.get_by_role("option", name=re.compile("^chime"))
    expect(option).to_contain_text("Sound · as_chime")
    option.click()
    expect(field).to_have_value(re.compile(r'sound\.play\("as_chime'))

    field.fill('function main() {\n    sound.play("as_chime");\n    sound.play("pop");\n}\n')
    _wait_for_the_check(page, field)
    content.locator(".cm-line").nth(1).locator("span", has_text="as_chime").hover()
    hover: Final = page.locator(".cm-hover-help")
    expect(hover).to_contain_text("chime")
    expect(hover).to_contain_text("Sound asset")
    underline: Final = content.locator(".cm-lintRange-error")
    expect(underline).to_have_count(1)
    underline.hover()
    page.locator(".cm-tooltip-lint").get_by_role("button", name='Replace with "as_pop"').click()
    expect(field).to_have_value('function main() {\n    sound.play("as_chime");\n    sound.play("as_pop");\n}\n')
    expect(page.get_by_test_id("script-diagnostics")).to_contain_text("No problems found.")


def test_hover_shows_signatures_and_types(page: Page, data: E2EData) -> None:
    field, content = _open(page, 'function main() {\n    let word = "hi";\n    chat.reply(word);\n}\n')
    _wait_for_the_check(page, field)
    content.locator("span", has_text=re.compile("^reply$")).hover()
    hover: Final = page.locator(".cm-hover-help")
    expect(hover).to_contain_text("chat.reply(text: String)")
    expect(hover).to_contain_text("Effect.")
    # The built-in's description (#663) and where it may be called.
    expect(hover).to_contain_text("Answers the chat message that started the run")
    expect(hover).to_contain_text("Only in chat command and chat pattern scripts.")
    content.locator(".cm-line").nth(2).locator("span", has_text=re.compile("^word$")).hover()
    expect(hover).to_contain_text("let word: String")


def test_rename_renames_a_name_everywhere_it_is_used(page: Page, data: E2EData) -> None:
    field, content = _open(
        page, 'function main() {\n    let total = 1;\n    let x = total + 1;\n    log("{total} {x}");\n}\n'
    )
    _wait_for_the_check(page, field)
    expect(page.get_by_test_id("script-diagnostics")).to_contain_text("No problems found.")
    line: Final = content.locator(".cm-line").nth(2)
    line.locator("span", has_text=re.compile("^total$")).click()
    page.keyboard.press("F2")
    name: Final = page.locator(".cm-rename input")
    expect(name).to_be_focused()
    expect(name).to_have_value("total")
    name.fill("Sum")
    name.press("Enter")
    expect(page.locator(".cm-rename")).to_contain_text("snake_case")
    name.fill("sum")
    name.press("Enter")
    expect(page.locator(".cm-rename")).to_have_count(0)
    expect(field).to_have_value('function main() {\n    let sum = 1;\n    let x = sum + 1;\n    log("{sum} {x}");\n}\n')
    expect(content).to_be_focused()

    # Right after the change, rename waits for the live check of the new code.
    line.locator("span", has_text=re.compile("^x$")).click()
    page.keyboard.press("F2")
    name.fill("doubled")
    name.press("Enter")
    expect(field).to_have_value(re.compile(r'let doubled = sum \+ 1;\n    log\("\{sum\} \{doubled\}"\);'))

    # Not on a name the script declares.
    content.locator(".cm-line").nth(3).locator("span", has_text=re.compile("^log$")).click()
    page.keyboard.press("F2")
    expect(page.get_by_role("status").filter(has_text="Put the cursor on a name")).to_be_visible()


def _rename(page: Page, name: Locator, new_name: str) -> None:
    page.keyboard.press("F2")
    expect(name).to_be_focused()
    name.fill(new_name)
    name.press("Enter")


def test_rename_renames_types_fields_and_variants(page: Page, data: E2EData) -> None:
    field, content = _open(
        page,
        "record Entry { user: String, amount: Int }\n"
        + "enum Mood { Happy, Sad(reason: String) }\n"
        + "function main(user: String) {\n"
        + "    let e = Entry { user, amount: 1 };\n"
        + "    let m = Mood::Happy;\n"
        + '    log("{e.user} {e.amount} {m:?}");\n'
        + "}\n",
    )
    _wait_for_the_check(page, field)
    expect(page.get_by_test_id("script-diagnostics")).to_contain_text("No problems found.")
    lines: Final = content.locator(".cm-line")
    name: Final = page.locator(".cm-rename input")

    # A field: also where `Entry { user }` is short for `user: user`.
    lines.nth(0).locator("span", has_text=re.compile("^user$")).click()
    _rename(page, name, "login")
    expect(field).to_have_value(re.compile(r"record Entry \{ login: String"))
    expect(field).to_have_value(re.compile(r"Entry \{ login: user, amount: 1 \}"))
    expect(field).to_have_value(re.compile(r'log\("\{e\.login\} '))

    # A name that clashes is refused up front: nothing changes.
    _wait_for_the_check(page, field)
    lines.nth(5).locator("span", has_text=re.compile("^login$")).click()
    page.keyboard.press("F2")
    name.fill("amount")
    name.press("Enter")
    expect(page.locator(".cm-rename")).to_contain_text("There is already a field `amount` there.")
    expect(field).to_have_value(re.compile(r"record Entry \{ login: String, amount: Int \}"))
    name.press("Escape")

    # A record and a variant.
    lines.nth(3).locator("span", has_text=re.compile("^Entry$")).click()
    _rename(page, name, "Item")
    expect(field).to_have_value(re.compile(r"^record Item \{.*\n.*\n.*\n    let e = Item \{", re.DOTALL))
    _wait_for_the_check(page, field)
    lines.nth(4).locator("span", has_text=re.compile("^Happy$")).click()
    _rename(page, name, "Glad")
    expect(field).to_have_value(re.compile(r"enum Mood \{ Glad, Sad.*let m = Mood::Glad;", re.DOTALL))


def test_rename_refuses_a_name_that_would_hide_another(page: Page, data: E2EData) -> None:
    code: Final = 'function main() {\n    let total = 1;\n    let x = total + 1;\n    log("{total} {x}");\n}\n'
    field, content = _open(page, code)
    _wait_for_the_check(page, field)
    content.locator(".cm-line").nth(2).locator("span", has_text=re.compile("^x$")).click()
    page.keyboard.press("F2")
    name: Final = page.locator(".cm-rename input")
    name.fill("total")
    name.press("Enter")
    expect(page.locator(".cm-rename")).to_contain_text("`x` would hide the variable `total` where that's used.")
    expect(field).to_have_value(code)


def test_a_tap_on_underlined_code_shows_its_problem(page: Page, data: E2EData, viewport: Viewport) -> None:
    if not viewport.is_mobile:
        return  # (Hovering shows it: test_problems_are_underlined_with_their_message_and_fix.)
    field, content = _open(page, 'function main() {\n    chat.reply("a } b");\n}\n')
    underline: Final = content.locator(".cm-lintRange-error")
    expect(underline).to_have_count(1)
    underline.tap()
    problem: Final = page.locator(".cm-tap-diagnostics")
    expect(problem).to_contain_text("`}}`")
    problem.get_by_role("button", name="Replace with }}").tap()
    expect(field).to_have_value('function main() {\n    chat.reply("a }} b");\n}\n')
    expect(problem).to_have_count(0)


def test_f2_on_a_name_from_a_library_or_another_script_says_where_it_is_defined(page: Page, data: E2EData) -> None:
    field, content = _open(page, "import tools as t;\nfunction main() {\n    t.greet();\n    scripts.shoutout();\n}\n")
    _wait_for_the_check(page, field)
    lines: Final = content.locator(".cm-line")
    lines.nth(2).locator("span", has_text=re.compile("^greet$")).click()
    page.keyboard.press("F2")
    expect(
        page.get_by_role("status").filter(has_text="`greet` is defined in the library `tools`; rename it there.")
    ).to_be_visible()
    lines.nth(3).locator("span", has_text=re.compile("^shoutout$")).last.click()  # (Underlined: unknown script.)
    page.keyboard.press("F2")
    expect(
        page.get_by_role("status").filter(has_text="`shoutout` is another script's name: change it in that script's")
    ).to_be_visible()
    expect(page.locator(".cm-rename")).to_have_count(0)
