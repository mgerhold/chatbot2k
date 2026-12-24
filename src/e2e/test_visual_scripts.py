"""End-to-end tests for the editor for visual scripting (#436): the "Blocks | Code" tabs of the event script editor
page. The blocks show the code, edits of the blocks change the code, switching the tabs moves nothing, and on small
screens there is only the code field."""

import os
import re
import time
from typing import Final
from typing import Optional

from playwright.sync_api import Browser
from playwright.sync_api import FloatRect
from playwright.sync_api import Locator
from playwright.sync_api import Page
from playwright.sync_api import expect

from e2e.helpers import E2EData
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
    page.goto("/admin/scripts/event/new")
    editor = page.get_by_test_id("event-script-editor")
    code = editor.get_by_label("Script", exact=True)
    blocks_tab = editor.get_by_role("tab", name="Blocks")
    if viewport.is_mobile:
        # Desktop only: on small screens there is only the code field (and Blockly isn't loaded).
        expect(blocks_tab).to_be_hidden()
        expect(editor.get_by_text("On larger screens, the script can also be built from blocks.")).to_be_visible()
        expect(code).to_be_visible()
        return
    expect(editor.get_by_text("On larger screens")).to_be_hidden()
    code.fill(_SCRIPT)

    blocks_tab.click()
    expect(blocks_tab).to_have_attribute("aria-selected", "true")
    workspace = editor.get_by_test_id("blocks-workspace")
    expect(workspace.locator(".blocklyMainBackground")).to_be_visible()
    expect(code).to_be_hidden()
    canvas = workspace.locator(".blocklyBlockCanvas")
    expect(canvas.get_by_text("chat.send(", exact=True)).to_be_visible()
    expect(canvas.get_by_text("event_field(", exact=True)).to_be_visible()
    expect(canvas.get_by_text("event_user()", exact=True)).to_be_visible()
    # The quoted script call is a "call" block with the script's name.
    expect(canvas.get_by_text("!other", exact=True)).to_be_visible()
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
    field_editor = page.locator(".blocklyHtmlInput")
    expect(field_editor).to_be_visible()
    field_editor.fill("Danke")
    field_editor.press("Enter")
    # The context menu of the IF block adds an ELSE IF branch.
    canvas.get_by_text("if", exact=True).click(button="right")
    page.get_by_role("menuitem", name="Add “else if”").click()
    expect(canvas.get_by_text("else if", exact=True)).to_be_visible()
    editor.get_by_role("tab", name="Code").click()
    expect(code).to_be_visible()
    expect(code).to_have_value(re.compile(r"tts\.say\('Danke'\);"))
    expect(code).to_have_value(re.compile(r"\} ELSE IF  \{"))
    expect(code).to_have_value(re.compile(r"'!other'\(\);$"))

    # Code with errors can't be opened as blocks.
    code.fill("LET x = ;")
    blocks_tab.click()
    expect(editor.get_by_role("alert")).to_contain_text("The code can't be opened as blocks until this is fixed")
    expect(editor.get_by_role("tab", name="Code")).to_have_attribute("aria-selected", "true")
    expect(code).to_be_visible()


def test_saving_from_the_blocks_tab_saves_the_code(page: Page, viewport: Viewport) -> None:
    if viewport.is_mobile:
        return
    page.goto("/admin/scripts/event/new")
    editor = page.get_by_test_id("event-script-editor")
    editor.get_by_label("Name").fill("thanks")
    editor.get_by_label("Follow").check()
    editor.get_by_label("Script", exact=True).fill("chat.send('Hi');")
    editor.get_by_role("tab", name="Blocks").click()
    canvas = editor.get_by_test_id("blocks-workspace").locator(".blocklyBlockCanvas")
    canvas.get_by_text("Hi", exact=True).click()
    field_editor = page.locator(".blocklyHtmlInput")
    field_editor.fill("Hello")
    field_editor.press("Enter")
    # Saved right away, before the code field was updated: the editor writes the code first.
    editor.get_by_role("button", name="Add event script").click()
    expect(page.get_by_role("status").filter(has_text="thanks added.")).to_be_visible()
    expect(page.get_by_role("heading", name="Edit thanks")).to_be_visible()
    # The last used tab is remembered: the script's page opens with the blocks.
    expect(editor.get_by_role("tab", name="Blocks")).to_have_attribute("aria-selected", "true")
    expect(editor.get_by_test_id("blocks-workspace").locator(".blocklySvg .blocklyBlockCanvas")).to_contain_text(
        "Hello"
    )
    editor.get_by_role("tab", name="Code").click()
    expect(editor.get_by_label("Script", exact=True)).to_have_value("chat.send('Hello');")

    # Saving keeps the page as it is: the blocks stay open.
    editor.get_by_role("tab", name="Blocks").click()
    canvas.get_by_text("Hello", exact=True).click()
    field_editor.fill("Hallo")
    field_editor.press("Enter")
    editor.get_by_role("button", name="Save event script").click()
    expect(page.get_by_role("status").filter(has_text="thanks saved.")).to_be_visible()
    expect(editor.get_by_role("tab", name="Blocks")).to_have_attribute("aria-selected", "true")
    expect(page).to_have_url(re.compile(r"/admin/scripts/event/edit\?name=thanks$"))


def _open_blocks(page: Page, source: str) -> Locator:
    page.goto("/admin/scripts/event/new")
    editor = page.get_by_test_id("event-script-editor")
    # The page opens with the tab used last (maybe by another test).
    code_tab = editor.get_by_role("tab", name="Code")
    code_tab.click()
    expect(code_tab).to_have_attribute("aria-selected", "true")
    editor.get_by_label("Script", exact=True).fill(source)
    editor.get_by_role("tab", name="Blocks").click()
    workspace = editor.get_by_test_id("blocks-workspace")
    expect(workspace.locator(".blocklyMainBackground")).to_be_visible()
    return workspace


def _boxes(page: Page) -> dict[str, tuple[float, float, float, float]]:
    """Where the parts of the editor page are."""
    boxes: dict[str, tuple[float, float, float, float]] = {}
    for name, selector in {
        "header": ".script-editor-header",
        "tabs": ".blocks-tabs",
        "surface": ".script-editor-surface",
        "status": ".script-editor-status",
        "side": ".script-editor-side",
    }.items():
        box = page.locator(selector).bounding_box()
        assert box is not None, name
        boxes[name] = (box["x"], box["y"], box["width"], box["height"])
    return boxes


def test_the_editor_page_has_one_layout_for_both_tabs(page: Page, viewport: Viewport) -> None:
    if viewport.is_mobile:
        return
    page.goto("/admin/scripts/event/new")
    editor = page.get_by_test_id("event-script-editor")
    expect(editor.get_by_label("Script", exact=True)).to_be_visible()
    # The page starts at the top, and the editor fills the window.
    assert page.evaluate("window.scrollY") == 0
    code_layout = _boxes(page)
    surface = code_layout["surface"]
    assert surface[3] > viewport.height / 2
    assert code_layout["status"][1] + code_layout["status"][3] <= viewport.height

    editor.get_by_role("tab", name="Blocks").click()
    expect(editor.get_by_test_id("blocks-workspace").locator(".blocklyMainBackground")).to_be_visible()
    # Switching the tabs moves nothing: only the editor surface shows something else.
    assert _boxes(page) == code_layout
    workspace = editor.get_by_test_id("blocks-workspace").bounding_box()
    assert workspace is not None
    assert (workspace["x"], workspace["y"], workspace["width"], workspace["height"]) == surface
    assert page.evaluate("window.scrollY") == 0
    editor.get_by_role("tab", name="Code").click()
    assert _boxes(page) == code_layout
    if _SCREENSHOTS:
        editor.get_by_role("tab", name="Blocks").click()
        page.wait_for_timeout(300)
        page.screenshot(path=f"{_SCREENSHOTS}/blocks-editor-page.png")


def test_the_blocks_editor_scrolls_with_the_wheel(page: Page, viewport: Viewport) -> None:
    if viewport.is_mobile:
        return
    # Long enough to scroll.
    workspace = _open_blocks(page, "\n".join(f"chat.send('Line {line}');" for line in range(40)))

    # Closing a toolbox category hides its flyout's scrollbar too (regression: it stayed over the blocks).
    flyout_scrollbar = workspace.locator(".blocklyFlyoutScrollbar.blocklyScrollbarVertical")
    workspace.get_by_role("treeitem", name="Event").click()
    expect(workspace.locator(".blocklyToolboxFlyout")).to_be_visible()
    workspace.get_by_role("treeitem", name="Event").click()
    expect(workspace.locator(".blocklyToolboxFlyout")).to_be_hidden()
    expect(flyout_scrollbar).to_be_hidden()

    # The wheel scrolls the workspace instead of zooming it; Ctrl + wheel zooms.
    # The scale and the vertical offset of the blocks.
    before = page.evaluate(_TRANSFORM)
    area = workspace.bounding_box()
    assert area is not None
    page.mouse.move(area["x"] + area["width"] / 2, area["y"] + area["height"] / 2)
    page.mouse.wheel(0, 120)
    page.wait_for_timeout(100)
    scrolled = page.evaluate(_TRANSFORM)
    assert scrolled[0] == before[0]
    assert scrolled[1] != before[1]
    page.keyboard.down("Control")
    page.mouse.wheel(0, -120)
    page.keyboard.up("Control")
    page.wait_for_timeout(100)
    zoomed = page.evaluate(_TRANSFORM)
    assert zoomed[0] > before[0]


_CANVAS: Final = "document.querySelector('[data-testid=blocks-workspace] .blocklySvg .blocklyBlockCanvas')"
# The scale and the vertical offset of the blocks.
_TRANSFORM: Final = f"(() => {{ const m = {_CANVAS}.transform.baseVal.consolidate().matrix; return [m.a, m.f]; }})()"


def _assert_near(box: Optional[FloatRect], x: float, y: float) -> None:
    """The menu or tooltip appears next to the point (within a few pixels of one of its corners)."""
    assert box is not None
    corners = [(box["x"] + dx, box["y"] + dy) for dx in (0, box["width"]) for dy in (0, box["height"])]
    assert min(abs(cx - x) + abs(cy - y) for cx, cy in corners) < 60, (box, x, y)


def test_menus_and_tooltips_appear_at_the_block(page: Page, viewport: Viewport) -> None:
    if viewport.is_mobile:
        return
    workspace = _open_blocks(page, "overlay.hide('x');")
    block = workspace.locator(".blocklyBlockCanvas").get_by_text("overlay.hide(", exact=True)
    # Scrolled, and with another zoom level of the workspace: the menu still opens where the block was clicked
    # (regression: menus and tooltips appeared at page coordinates).
    page.evaluate("window.scrollTo(0, 120)")
    assert page.evaluate("window.scrollY") > 0
    area = workspace.bounding_box()
    assert area is not None
    page.mouse.move(area["x"] + area["width"] / 2, area["y"] + area["height"] / 2)
    page.keyboard.down("Control")
    page.mouse.wheel(0, -120)
    page.keyboard.up("Control")
    page.wait_for_timeout(200)
    box = block.bounding_box()
    assert box is not None
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.click(x, y, button="right")
    menu = page.get_by_role("menu")
    expect(menu).to_be_visible()
    _assert_near(menu.bounding_box(), x, y)
    page.keyboard.press("Escape")
    expect(menu).to_be_hidden()

    # The tooltip: next to the pointer, with the signature highlighted like code.
    page.mouse.move(x, y)
    page.mouse.move(x + 2, y + 1)
    tooltip = page.locator(".blocklyTooltipDiv")
    expect(tooltip).to_be_visible()
    expect(tooltip).to_contain_text("overlay.hide")
    expect(tooltip.locator(".blocks-token-function")).to_have_text("overlay.hide")
    expect(tooltip.locator(".blocks-token-type").first).to_be_visible()
    _assert_near(tooltip.bounding_box(), x + 2, y + 1)
    if _SCREENSHOTS:
        page.screenshot(path=f"{_SCREENSHOTS}/blocks-editor-tooltip.png")


def test_menus_appear_at_the_block_with_the_browser_zoomed(
    browser: Browser, base_url: str, data: E2EData, viewport: Viewport
) -> None:
    del data  # An empty database.
    if viewport.is_mobile:
        return
    # 125 % browser zoom of a 1280 × 900 window: a smaller CSS viewport with more device pixels per CSS pixel.
    context = browser.new_context(base_url=base_url, viewport={"width": 1024, "height": 720}, device_scale_factor=1.25)
    try:
        page = context.new_page()
        workspace = _open_blocks(page, "overlay.hide('x');")
        page.evaluate("window.scrollTo(0, 80)")
        block = workspace.locator(".blocklyBlockCanvas").get_by_text("overlay.hide(", exact=True)
        box = block.bounding_box()
        assert box is not None
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        page.mouse.click(x, y, button="right")
        menu = page.get_by_role("menu")
        expect(menu).to_be_visible()
        _assert_near(menu.bounding_box(), x, y)
    finally:
        context.close()


def test_a_block_can_be_shown_in_the_toolbox(page: Page, viewport: Viewport) -> None:
    if viewport.is_mobile:
        return
    workspace = _open_blocks(page, "overlay.hide('x');")
    canvas = workspace.locator(".blocklyBlockCanvas")
    canvas.get_by_text("overlay.hide(", exact=True).click(button="right")
    menu = page.get_by_role("menu")
    # The generated blocks have help (the README section) and their types and description as tooltip.
    expect(menu.get_by_role("menuitem", name="Help")).to_be_visible()
    menu.get_by_role("menuitem", name="Show in toolbox").click()
    expect(workspace.get_by_role("treeitem", name="Overlay")).to_have_attribute("aria-selected", "true")
    flyout = workspace.locator(".blocklyToolboxFlyout")
    expect(flyout).to_be_visible()
    expect(flyout.locator(".blocklySelected")).to_contain_text("overlay.hide(")
    # Using Blockly's menu doesn't scroll the page.
    page.wait_for_timeout(200)
    assert page.evaluate("window.scrollY") == 0
    if _SCREENSHOTS:
        page.screenshot(path=f"{_SCREENSHOTS}/blocks-editor-show-in-toolbox.png")


def test_the_whole_language_opens_as_blocks(page: Page, viewport: Viewport) -> None:
    if viewport.is_mobile:
        return
    source: Final = "\n".join(
        [
            "STORE count = 0;",
            "LET l: list<number> = [];",
            "LET nums = [1, 2];",
            "LET big = for nums as n if n > 1 yeet n * 2;",
            "LET total = fold nums as 0, acc, n with acc + n;",
            "PRINT #min(1, 2, 3) + (count > 0 ? 'yes' : 'no') + join(split('a b'), ',');",
            "'!greet'('Alice');",
        ]
    )
    workspace = _open_blocks(page, source)
    canvas = workspace.locator(".blocklySvg .blocklyBlockCanvas")
    # No raw code blocks: everything has its block.
    for label in ("store", "for each", "only if", "fold", "starting with", "text of", "split", "join", "call"):
        expect(canvas.get_by_text(label, exact=True).first).to_be_visible()
    expect(canvas.get_by_text("code", exact=True)).to_have_count(0)
    code = page.get_by_test_id("event-script-editor").get_by_label("Script", exact=True)

    # A list grows and shrinks from its context menu; the empty slot is a problem until it is filled.
    canvas.get_by_text("list", exact=True).nth(1).click(button="right")
    page.get_by_role("menuitem", name="Add item").click()
    status = page.get_by_test_id("script-editor-status")
    expect(status).to_contain_text("A block has an empty slot")
    canvas.get_by_text("list", exact=True).nth(1).click(button="right")
    page.get_by_role("menuitem", name="Remove last item").click()
    expect(status).not_to_contain_text("A block has an empty slot")
    page.get_by_test_id("event-script-editor").get_by_role("tab", name="Code").click()
    expect(code).to_have_value(source)


def test_records_and_maps_open_as_blocks(page: Page, viewport: Viewport) -> None:
    if viewport.is_mobile:
        return
    source: Final = "\n".join(
        [
            "TYPE Entry = {name: string, amount: number};",
            "STORE totals: map<string, number> = [:];",
            "LET e = Entry {name: 'Bob', amount: 3};",
            "LET m = ['a': 1, 'b': 2];",
            "m['c'] = e.amount;",
            "totals[e.name] = get(m, 'a', 0);",
            "PRINT #e.amount;",
        ]
    )
    workspace = _open_blocks(page, source)
    canvas = workspace.locator(".blocklySvg .blocklyBlockCanvas")
    # No raw code blocks: the declaration, the literals, the fields and the assignments have their blocks.
    for label in ("type", "store", "set", "get("):
        expect(canvas.get_by_text(label, exact=True).first).to_be_visible()
    expect(canvas.get_by_text("code", exact=True)).to_have_count(0)
    status = page.get_by_test_id("script-editor-status")
    code = page.get_by_test_id("event-script-editor").get_by_label("Script", exact=True)

    # A record's fields grow and shrink from its context menu (`{` is only the record's label).
    for item in ("Add field", "Remove last field"):
        canvas.get_by_text("{", exact=True).first.click(button="right")
        page.get_by_role("menuitem", name=item).click()
        if item.startswith("Add"):
            expect(status).to_contain_text("A block has an empty slot")
    expect(status).not_to_contain_text("A block has an empty slot")
    page.get_by_test_id("event-script-editor").get_by_role("tab", name="Code").click()
    expect(code).to_have_value(source)

    # So do a map's entries.
    map_source: Final = "LET m = ['a': 1];"
    canvas = _open_blocks(page, map_source).locator(".blocklySvg .blocklyBlockCanvas")
    for item in ("Add entry", "Remove last entry"):
        canvas.get_by_text("[", exact=True).click(button="right")
        page.get_by_role("menuitem", name=item).click()
        if item.startswith("Add"):
            expect(status).to_contain_text("A block has an empty slot")
    expect(status).not_to_contain_text("A block has an empty slot")
    page.get_by_test_id("event-script-editor").get_by_role("tab", name="Code").click()
    expect(code).to_have_value(map_source)


def test_every_editor_has_the_blocks_of_its_trigger_and_the_tab_used_last(page: Page, viewport: Viewport) -> None:
    if viewport.is_mobile:
        return
    page.goto("/admin/scripts/command/new")
    editor = page.get_by_test_id("command-script-editor")
    expect(editor.get_by_role("tab", name="Code")).to_have_attribute("aria-selected", "true")
    with page.expect_response(re.compile(r"/admin/scripts/blocks/view$")):
        editor.get_by_role("tab", name="Blocks").click()
    workspace = editor.get_by_test_id("blocks-workspace")
    # Chat commands may not call the functions of events, rewards, TTS or Discord: the toolbox doesn't offer them.
    expect(workspace.get_by_role("treeitem", name="Chat")).to_be_visible()
    for category in ("Event", "Redeem", "TTS", "Discord"):
        expect(workspace.get_by_role("treeitem", name=category, exact=True)).to_have_count(0)

    # The server remembers the tab: the next editor page opens with the blocks too.
    page.goto("/admin/scripts/event/new")
    editor = page.get_by_test_id("event-script-editor")
    expect(editor.get_by_role("tab", name="Blocks")).to_have_attribute("aria-selected", "true")
    workspace = editor.get_by_test_id("blocks-workspace")
    expect(workspace.get_by_role("treeitem", name="Event", exact=True)).to_be_visible()
    expect(workspace.get_by_role("treeitem", name="Redeem", exact=True)).to_have_count(0)
    with page.expect_response(re.compile(r"/admin/scripts/blocks/view$")):
        editor.get_by_role("tab", name="Code").click()
    page.reload()
    expect(editor.get_by_role("tab", name="Code")).to_have_attribute("aria-selected", "true")
    expect(editor.get_by_label("Script", exact=True)).to_be_visible()


def test_the_blocks_open_where_they_were_left(page: Page, viewport: Viewport, data: E2EData) -> None:
    if viewport.is_mobile:
        return
    page.goto("/admin/scripts/event/new")
    editor = page.get_by_test_id("event-script-editor")
    editor.get_by_label("Name").fill("thanks")
    editor.get_by_label("Follow").check()
    editor.get_by_label("Script", exact=True).fill("chat.send('first');\nchat.send('second');")
    editor.get_by_role("tab", name="Blocks").click()
    canvas = editor.get_by_test_id("blocks-workspace").locator(".blocklyBlockCanvas")
    top_blocks = canvas.locator(":scope > g.blocklyDraggable")
    expect(top_blocks).to_have_count(1)

    # The second block becomes a stack of its own (below and to the right: the code stays the same), and the first
    # one is collapsed.
    # By the label left of the text "second".
    box = canvas.get_by_text("second", exact=True).bounding_box()
    assert box is not None
    page.mouse.move(box["x"] - 60, box["y"] + box["height"] / 2)
    page.mouse.down()
    page.mouse.move(box["x"] + 90, box["y"] + 120, steps=10)
    page.mouse.up()
    expect(top_blocks).to_have_count(2)
    canvas.get_by_text("chat.send(", exact=True).first.click(button="right")
    page.get_by_role("menuitem", name="Collapse Block").click()
    expect(canvas.locator(".blocklyCollapsed")).to_have_count(1)

    editor.get_by_role("button", name="Add event script").click()
    expect(page.get_by_role("heading", name="Edit thanks")).to_be_visible()
    script = data.database.get_script("thanks")
    assert script is not None and script.source_code == "chat.send('first');\nchat.send('second');"
    assert script.blocks_layout is not None
    # The script's page opens with the blocks as they were left.
    expect(editor.get_by_role("tab", name="Blocks")).to_have_attribute("aria-selected", "true")
    expect(top_blocks).to_have_count(2)
    expect(canvas.locator(".blocklyCollapsed")).to_have_count(1)

    # Code changed in the Code tab: the blocks open in one stack again.
    editor.get_by_role("tab", name="Code").click()
    editor.get_by_label("Script", exact=True).fill("chat.send('first');\nchat.send('third');")
    editor.get_by_role("tab", name="Blocks").click()
    expect(top_blocks).to_have_count(1)
    expect(canvas.locator(".blocklyCollapsed")).to_have_count(0)


def test_names_and_event_fields_are_chosen_from_lists(page: Page, viewport: Viewport) -> None:
    if viewport.is_mobile:
        return
    page.goto("/admin/scripts/event/new")
    editor = page.get_by_test_id("event-script-editor")
    editor.get_by_label("Cheers").check()
    code = editor.get_by_label("Script", exact=True)
    code.fill("LET total = 1;\nLET bits = event_field('bits');\nPRINT total;")
    editor.get_by_role("tab", name="Blocks").click()
    canvas = editor.get_by_test_id("blocks-workspace").locator(".blocklyBlockCanvas")
    menu = page.locator(".blocklyDropDownDiv")

    # The variables the script defines.
    dropdowns = canvas.locator(".blocklyDropdownText")
    dropdowns.filter(has_text="total").click()
    expect(menu.get_by_role("option")).to_have_text(["bits", "total"])
    menu.get_by_role("option", name="bits").click()
    # The fields of the chosen events (cheers): no raiders.
    dropdowns.filter(has_text="bits").first.click()
    options = menu.get_by_role("option")
    expect(options.filter(has_text=re.compile(r"^message$"))).to_have_count(1)
    expect(options.filter(has_text=re.compile(r"^viewers$"))).to_have_count(0)
    menu.get_by_role("option", name="message", exact=True).click()

    editor.get_by_role("tab", name="Code").click()
    expect(code).to_have_value("LET total = 1;\nLET bits = event_field('message');\nPRINT bits;")


def test_the_blocks_follow_the_light_theme(page: Page, viewport: Viewport) -> None:
    if viewport.is_mobile:
        return
    workspace = _open_blocks(page, "LET who = event_user();")
    let_block = workspace.locator(".blocklyBlockCanvas .blocklyPath").first
    # #474: the surface tinted with the category's colour (22 % of the warning colour in the dark theme, 12 % in the
    # light one), with an edge in that colour.
    expect(let_block).to_have_attribute("fill", "#4b3f3b")
    expect(let_block).to_have_attribute("stroke", "#f7ce8b")
    page.evaluate("document.documentElement.dataset.theme = 'light'")
    expect(let_block).to_have_attribute("fill", "#efeae1")
    expect(let_block).to_have_attribute("stroke", "#795008")
    if _SCREENSHOTS:
        page.screenshot(path=f"{_SCREENSHOTS}/blocks-editor-light.png")


def test_large_scripts_open_quickly(page: Page, viewport: Viewport) -> None:
    if viewport.is_mobile:
        return
    statements = [
        f"LET v{index} = event_field('bits') + '{index}';\n"
        + f"IF v{index} == 'x' {{\n    chat.send('Hi ' + v{index});\n}} ELSE {{\n    PRINT [1, 2, 3][0] * {index};\n}}"
        for index in range(150)
    ]
    source = "\n".join(statements)
    page.goto("/admin/scripts/event/new")
    editor = page.get_by_test_id("event-script-editor")
    code = editor.get_by_label("Script", exact=True)
    code.fill(source)
    started = time.monotonic()
    editor.get_by_role("tab", name="Blocks").click()
    canvas = editor.get_by_test_id("blocks-workspace").locator(".blocklyBlockCanvas")
    expect(canvas.get_by_text("chat.send(", exact=True)).to_have_count(150, timeout=15_000)
    opened = time.monotonic() - started
    # About 2 s locally (most of it Blockly rendering some 2000 blocks); the limit leaves room for slower machines.
    assert opened < 8, f"Opening {len(source.splitlines())} lines as blocks took {opened:.1f} s."
    # A change of the blocks writes the code back.
    canvas.get_by_text("Hi ", exact=True).first.click()
    field_editor = page.locator(".blocklyHtmlInput")
    field_editor.fill("Hello ")
    field_editor.press("Enter")
    expect(code).to_have_value(
        re.compile(r"^LET v0 = event_field\('bits'\) \+ '0';\nIF v0 == 'x' \{\n    chat\.send\('Hello ' \+ v0\);")
    )


def test_a_reward_script_that_decides_in_a_ternary_opens_as_blocks(page: Page, viewport: Viewport) -> None:
    # #454: functions without a result, called as values by their quoted name, have no value block; they become raw
    # code blocks instead of keeping the whole script from opening.
    if viewport.is_mobile:
        return
    source: Final = "\n".join(
        [
            "LET text = 'redeem_user'() + ' sagt: ' + 'redeem_input'();",
            "LET result = 'tts_say'(text);",
            "PRINT result == 'played'",
            "    ? 'redeem_fulfill'()",
            "    : 'redeem_refund'('Sorry, that did not work (' + result + ').');",
        ]
    )
    page.goto("/admin/twitch-channel/connect")
    expect(page).to_have_url("/admin/twitch-channel?result=connected")
    page.goto("/admin/reward-scripts/new")
    editor = page.get_by_test_id("reward-script-editor")
    code = editor.get_by_label("Script", exact=True)
    code.fill(source)
    blocks_tab = editor.get_by_role("tab", name="Blocks")
    blocks_tab.click()
    expect(blocks_tab).to_have_attribute("aria-selected", "true")
    canvas = editor.get_by_test_id("blocks-workspace").locator(".blocklySvg .blocklyBlockCanvas")
    expect(canvas.get_by_text("code", exact=True)).to_have_count(2)
    expect(editor.get_by_role("alert")).to_have_count(0)
    editor.get_by_role("tab", name="Code").click()
    expect(code).to_have_value(source)


def test_an_unknown_block_leaves_the_code_tab_usable(page: Page, viewport: Viewport) -> None:
    # Should the server ever make a block the editor doesn't know, the editor says so and keeps the code (#454).
    if viewport.is_mobile:
        return
    page.route(
        re.compile(r"/admin/scripts/blocks/from-code$"),
        lambda route: route.fulfill(
            json={"workspace": {"blocks": {"languageVersion": 0, "blocks": [{"type": "fn_nope_stmt"}]}}}
        ),
    )
    page.goto("/admin/scripts/event/new")
    editor = page.get_by_test_id("event-script-editor")
    code = editor.get_by_label("Script", exact=True)
    code.fill(_SCRIPT)
    editor.get_by_role("tab", name="Blocks").click()
    expect(editor.get_by_role("alert")).to_contain_text("the block editor doesn't know the block fn_nope_stmt")
    expect(editor.get_by_role("tab", name="Code")).to_have_attribute("aria-selected", "true")
    expect(code).to_be_visible()
    expect(code).to_have_value(_SCRIPT)


def test_blocks_read_like_their_code(page: Page, viewport: Viewport) -> None:
    # #466: a block shows the function's name as the code writes it, with the parameters' names, and `;` on statements.
    if viewport.is_mobile:
        return
    source: Final = "chat.send('Hi');\nchat_send('Ho');\nLET who = event_user();\nPRINT min(1, 2, 3);"
    workspace = _open_blocks(page, source)
    canvas = workspace.locator(".blocklySvg .blocklyBlockCanvas")
    expect(canvas.get_by_text("chat.send(", exact=True)).to_have_count(1)
    # The flat name, as written.
    expect(canvas.get_by_text("chat_send(", exact=True)).to_have_count(1)
    expect(canvas.get_by_text(");", exact=True)).to_have_count(2)
    expect(canvas.get_by_text("event_user()", exact=True)).to_be_visible()
    # The arguments of a variadic function are inside the parentheses.
    min_box = canvas.get_by_text("min(", exact=True).bounding_box()
    closing_box = canvas.get_by_text(")", exact=True).bounding_box()
    three_box = canvas.get_by_text("3", exact=True).bounding_box()
    assert min_box is not None and closing_box is not None and three_box is not None
    assert min_box["x"] < three_box["x"] < closing_box["x"]
    # A duplicate keeps the name as written.
    canvas.get_by_text("chat_send(", exact=True).click(button="right")
    page.get_by_role("menuitem", name="Duplicate").click()
    expect(canvas.get_by_text("chat_send(", exact=True)).to_have_count(2)
    # The flyout: the category's name on top, and one block per function (#474): the checks of texts as values, the
    # actions as statements (with `;`).
    workspace.get_by_role("treeitem", name="Text checks").click()
    flyout = workspace.locator(".blocklyToolboxFlyout")
    expect(flyout.locator(".blocks-flyout-heading")).to_have_text("Text checks")
    expect(flyout.get_by_text("text.language(", exact=True)).to_have_count(1)
    expect(flyout.get_by_text(");", exact=True)).to_have_count(0)
    workspace.get_by_role("treeitem", name="TTS").click()
    expect(flyout.get_by_text("tts.say(", exact=True)).to_have_count(1)
    expect(flyout.get_by_text(");", exact=True)).to_have_count(1)
    page.get_by_test_id("event-script-editor").get_by_role("tab", name="Code").click()
    code = page.get_by_test_id("event-script-editor").get_by_label("Script", exact=True)
    expect(code).to_have_value(
        re.compile(r"^chat\.send\('Hi'\);\nchat_send\('Ho'\);.*\nchat_send\('Ho'\);$", re.DOTALL)
    )


def _drag(page: Page, source: Locator, target_x: float, target_y: float) -> None:
    """Drags a block by its first label so that its left edge ends near the target."""
    box = source.bounding_box()
    assert box is not None
    page.mouse.move(box["x"] + 14, box["y"] + box["height"] / 2)
    page.mouse.down()
    page.mouse.move(target_x + 10, target_y, steps=20)
    page.mouse.up()


def test_an_open_category_stays_open(page: Page, viewport: Viewport) -> None:
    # #466: the flyout stays open while blocks are taken from it; it closes with its close button, a click on the
    # category, or Esc.
    if viewport.is_mobile:
        return
    workspace = _open_blocks(page, "LET x = 1;")
    canvas = workspace.locator(".blocklySvg .blocklyBlockCanvas")
    flyout = workspace.locator(".blocklyToolboxFlyout")
    close = workspace.get_by_role("button", name="Close the category")
    expect(close).to_be_hidden()
    category = workspace.get_by_role("treeitem", name="Text checks")
    category.click()
    expect(flyout).to_be_visible()
    expect(close).to_be_visible()

    # The block of `text.language` docks into the LET (the value `1` is replaced and left beside it).
    one = canvas.get_by_text("1", exact=True).bounding_box()
    assert one is not None
    language = flyout.locator(".blocklyDraggable").filter(has=page.get_by_text("text.language(", exact=True))
    _drag(page, language, one["x"], one["y"] + one["height"] / 2)
    code = page.get_by_test_id("event-script-editor").get_by_label("Script", exact=True)
    expect(canvas.get_by_text("text.language(", exact=True)).to_have_count(1)
    expect(flyout).to_be_visible()
    expect(category).to_have_attribute("aria-selected", "true")
    page.get_by_test_id("event-script-editor").get_by_role("tab", name="Code").click()
    expect(code).to_have_value(re.compile(r"^LET x = text\.language\(''\);"))
    page.get_by_test_id("event-script-editor").get_by_role("tab", name="Blocks").click()

    # A click on the workspace leaves it open; the close button closes it.
    expect(flyout).to_be_visible()
    area = workspace.bounding_box()
    assert area is not None
    page.mouse.click(area["x"] + area["width"] - 60, area["y"] + area["height"] - 30)
    expect(flyout).to_be_visible()
    close.click()
    expect(flyout).to_be_hidden()
    expect(close).to_be_hidden()
    expect(category).to_have_attribute("aria-selected", "false")
    # A click on the open category closes it, as does Esc.
    category.click()
    expect(flyout).to_be_visible()
    category.click()
    expect(flyout).to_be_hidden()
    category.click()
    expect(flyout).to_be_visible()
    page.keyboard.press("Escape")
    expect(flyout).to_be_hidden()


def _code(page: Page) -> str:
    """The code the blocks wrote (after the editor's delay)."""
    page.wait_for_timeout(600)
    return page.get_by_test_id("event-script-editor").get_by_label("Script", exact=True).input_value()


def test_a_function_block_is_a_value_or_a_statement_where_it_is_dropped(page: Page, viewport: Viewport) -> None:
    # #474: one block per function. It is a value in an input and a statement (with `;`) in a stack, and switches when
    # it is moved from one to the other.
    if viewport.is_mobile:
        return
    workspace = _open_blocks(page, "LET x = 1;\nPRINT x;")
    canvas = workspace.locator(".blocklySvg .blocklyBlockCanvas")
    flyout = workspace.locator(".blocklyToolboxFlyout")
    workspace.get_by_role("treeitem", name="Text checks").click()
    one = canvas.get_by_text("1", exact=True).bounding_box()
    assert one is not None
    # From the toolbox into the LET: a value.
    language = flyout.locator(".blocklyDraggable").filter(has=page.get_by_text("text.language(", exact=True))
    _drag(page, language, one["x"], one["y"] + one["height"] / 2)
    expect(canvas.get_by_text("text.language(", exact=True)).to_have_count(1)
    assert _code(page) == "LET x = text.language('');\nPRINT x;"
    expect(canvas.get_by_text(");", exact=True)).to_have_count(0)
    workspace.get_by_role("button", name="Close the category").click()

    # Out of the LET, below the PRINT: a statement.
    label = canvas.get_by_text("text.language(", exact=True)
    print_box = canvas.get_by_text("print", exact=True).bounding_box()
    assert print_box is not None
    _drag(page, label, print_box["x"] - 12, print_box["y"] + 30)
    expect(canvas.get_by_text(");", exact=True)).to_have_count(1)
    assert _code(page) == "LET x = ;\nPRINT x;\ntext.language('');"

    # Back into the empty LET: a value again.
    let_box = canvas.get_by_text("let", exact=True).bounding_box()
    equals_box = canvas.get_by_text("=", exact=True).bounding_box()
    assert let_box is not None and equals_box is not None
    _drag(page, label, equals_box["x"] + equals_box["width"] + 4, let_box["y"] + let_box["height"] / 2)
    expect(canvas.get_by_text(");", exact=True)).to_have_count(0)
    assert _code(page) == "LET x = text.language('');\nPRINT x;"

    # An action comes from the toolbox as a statement, and becomes a value in an input too.
    workspace.get_by_role("treeitem", name="TTS").click()
    say = flyout.locator(".blocklyDraggable").filter(has=page.get_by_text("tts.say(", exact=True))
    expect(say.get_by_text(");", exact=True)).to_have_count(1)
    print_box = canvas.get_by_text("print", exact=True).bounding_box()
    x_box = canvas.locator(".blocklyDropdownText").filter(has_text="x").bounding_box()
    assert print_box is not None and x_box is not None
    _drag(page, say, x_box["x"] - 4, print_box["y"] + print_box["height"] / 2)
    assert _code(page) == "LET x = text.language('');\nPRINT tts.say('');"
    expect(canvas.get_by_text(");", exact=True)).to_have_count(0)


def test_a_dragged_block_can_be_dropped_on_the_trash_can(page: Page, viewport: Viewport) -> None:
    # #474: the trash can shows while a block is dragged; dropping the block on it deletes it.
    if viewport.is_mobile:
        return
    workspace = _open_blocks(page, "PRINT 1;\nPRINT 2;")
    canvas = workspace.locator(".blocklySvg .blocklyBlockCanvas")
    trash = workspace.locator(".blocklyTrash")
    expect(trash).to_be_hidden()
    block = canvas.get_by_text("2", exact=True)
    box = block.bounding_box()
    assert box is not None
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down()
    page.mouse.move(box["x"] + 40, box["y"] + 40, steps=5)
    expect(trash).to_be_visible()
    if _SCREENSHOTS:
        page.screenshot(path=f"{_SCREENSHOTS}/blocks-editor-trash.png")
    trash_box = trash.bounding_box()
    assert trash_box is not None
    page.mouse.move(trash_box["x"] + trash_box["width"] / 2, trash_box["y"] + trash_box["height"] / 2, steps=20)
    page.mouse.up()
    expect(trash).to_be_hidden()
    expect(canvas.get_by_text("2", exact=True)).to_have_count(0)
    assert _code(page) == "PRINT 1;\nPRINT ;"


_BLOCK_COLOURS: Final = """async (url) => {
    const { Blockly } = await import(url);
    const workspace = Blockly.getMainWorkspace();
    const text = workspace.getParentSvg().querySelector(".blocklyBlockCanvas .blocklyText");
    const styles = workspace.getTheme().blockStyles;
    // The categories of frontend/blocks_editor.js (the theme has Blockly's own ones too).
    const categories = ["control", "logic", "variable", "math", "text", "event", "action", "function", "list",
        "comment", "raw"];
    return {
        text: getComputedStyle(text).fill,
        fills: Object.fromEntries(
            categories.flatMap((name) => [
                [name, styles[`${name}_blocks`].colourPrimary],
                [`${name} (empty value)`, styles[`${name}_blocks`].colourSecondary],
            ]),
        ),
    };
}"""


def test_the_block_texts_are_readable(page: Page, viewport: Viewport) -> None:
    # #474: the texts on the blocks of every category have a contrast of at least 4.5:1 (WCAG AA), in both themes.
    if viewport.is_mobile:
        return
    workspace = _open_blocks(page, "PRINT 1;")
    url = page.locator("[data-blocks-editor]").get_attribute("data-bundle-url")
    for theme in ("dark", "light"):
        page.evaluate(f"document.documentElement.dataset.theme = '{theme}'")
        page.wait_for_timeout(100)
        colours = page.evaluate(_BLOCK_COLOURS, url)
        assert len(colours["fills"]) >= 22
        for name, fill in colours["fills"].items():
            assert _contrast(colours["text"], _rgb(fill)) >= 4.5, (theme, name, fill, colours["text"])
        if _SCREENSHOTS:
            workspace.screenshot(path=f"{_SCREENSHOTS}/blocks-editor-colours-{theme}.png")


def _rgb(colour: str) -> str:
    """ "#rrggbb" as "rgb(r, g, b)"."""
    return f"rgb({int(colour[1:3], 16)}, {int(colour[3:5], 16)}, {int(colour[5:7], 16)})"


# Every value block of the palette (with a definition: the frontend's `cb_if` is a statement) docks into the untyped
# value inputs, and into the inputs of its own type (#466); the adaptive ones (#474) dock below a statement too.
_DOCKING: Final = """async (url) => {
    const { Blockly } = await import(url);
    const workspace = Blockly.getMainWorkspace();
    // Untyped inputs, and one input per type.
    const untyped = [["cb_let", "VALUE"], ["cb_assign", "VALUE"], ["cb_print", "VALUE"], ["cb_arithmetic", "A"],
        ["cb_compare", "B"], ["cb_ternary", "THEN"], ["cb_list", null]];
    const typed = { String: ["fn_upper", "ARG0"], Number: ["cb_negate", "VALUE"], Boolean: ["cb_not", "VALUE"] };
    const failures = [];
    let checked = 0;
    // Only trying: no events (the editor would write the code).
    Blockly.Events.disable();
    function tryInput(valueType, [targetType, inputName]) {
        const target = workspace.newBlock(targetType);
        if (inputName === null) {
            target.loadExtraState({ itemCount: 1 });
            inputName = "ITEM0";
        }
        const value = workspace.newBlock(valueType);
        target.initSvg();
        value.initSvg();
        const input = target.getInput(inputName).connection;
        if (workspace.connectionChecker.canConnect(input, value.outputConnection, true)) {
            input.connect(value.outputConnection);
        }
        if (input.targetBlock() !== value) {
            failures.push(`${valueType} → ${targetType}.${inputName}`);
        }
        checked += 1;
        value.dispose();
        target.dispose();
    }
    // An adaptive block (#474) as a statement: below another statement.
    function tryStack(type) {
        const above = workspace.newBlock("cb_print");
        const statement = workspace.newBlock(type);
        statement.loadExtraState({ ...statement.saveExtraState(), statement: true });
        above.initSvg();
        statement.initSvg();
        if (
            statement.outputConnection ||
            !workspace.connectionChecker.canConnect(above.nextConnection, statement.previousConnection, true)
        ) {
            failures.push(`${type} as a statement`);
        } else {
            above.nextConnection.connect(statement.previousConnection);
        }
        adaptive += 1;
        statement.dispose();
        above.dispose();
    }
    let adaptive = 0;
    for (const type of Object.keys(Blockly.Blocks).filter((type) => /^(cb|fn)_/.test(type))) {
        const probe = workspace.newBlock(type);
        const output = probe.outputConnection;
        const check = output?.getCheck();
        const isAdaptive = typeof probe.setStatement_ === "function";
        probe.dispose();
        if (isAdaptive) {
            tryStack(type);
        }
        if (!output) {
            continue;
        }
        for (const target of untyped) {
            tryInput(type, target);
        }
        for (const [typeName, target] of Object.entries(typed)) {
            if (!check || check.includes(typeName)) {
                tryInput(type, target);
            }
        }
    }
    Blockly.Events.enable();
    return { failures, checked, adaptive };
}"""


def test_every_value_block_docks_into_untyped_inputs_and_those_of_its_type(page: Page, viewport: Viewport) -> None:
    if viewport.is_mobile:
        return
    _open_blocks(page, "LET x = 1;")
    url = page.locator("[data-blocks-editor]").get_attribute("data-bundle-url")
    result = page.evaluate(_DOCKING, url)
    assert result["failures"] == []
    # All value blocks (some 70) in 7 untyped inputs, and the typed ones in theirs.
    assert result["checked"] > 500
    # The functions with a result and the calls of scripts are statements too.
    assert result["adaptive"] > 40


def _luminance(colour: str) -> float:
    channels = [float(value) / 255 for value in re.findall(r"[\d.]+", colour)[:3]]
    linear = [value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4 for value in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(foreground: str, background: str) -> float:
    lighter, darker = sorted((_luminance(foreground), _luminance(background)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


_COLOURS: Final = """(element) => {
    const style = getComputedStyle(element);
    return { color: style.color, background: style.backgroundColor, font: style.fontFamily, weight: style.fontWeight };
}"""


def test_the_field_editors_are_readable(page: Page, viewport: Viewport) -> None:
    # #465: the editors of text and number fields and the menus of dropdowns have readable colours (WCAG AA) in both
    # themes, in the font of the block texts.
    if viewport.is_mobile:
        return
    workspace = _open_blocks(page, "LET total = 1;\nPRINT total == 2 ? 'played' : 'no';")
    canvas = workspace.locator(".blocklySvg .blocklyBlockCanvas")
    field_editor = page.locator(".blocklyWidgetDiv .blocklyHtmlInput")
    for theme in ("dark", "light"):
        page.evaluate(f"document.documentElement.dataset.theme = '{theme}'")
        for text in ("played", "2"):
            canvas.get_by_text(text, exact=True).click()
            expect(field_editor).to_be_visible()
            # Not selected, as after typing.
            field_editor.press("End")
            colours = field_editor.evaluate(_COLOURS)
            assert _contrast(colours["color"], colours["background"]) >= 4.5, (theme, text, colours)
            assert "Inter" in colours["font"] and colours["weight"] == "600", colours
            if _SCREENSHOTS:
                page.screenshot(path=f"{_SCREENSHOTS}/blocks-editor-field-{theme}-{text}.png")
            page.keyboard.press("Escape")
            expect(field_editor).to_be_hidden()
        canvas.locator(".blocklyDropdownText").filter(has_text="==").click()
        menu = page.locator(".blocklyDropDownDiv")
        option = menu.get_by_role("option", name="!=")
        expect(option).to_be_visible()
        option_colours = option.evaluate(_COLOURS)
        menu_colours = menu.evaluate(_COLOURS)
        assert _contrast(option_colours["color"], menu_colours["background"]) >= 4.5, (theme, menu_colours)
        page.keyboard.press("Escape")
        expect(option).to_be_hidden()


def test_a_text_concatenation_block_adds_and_removes_inputs(page: Page, viewport: Viewport) -> None:
    # #479: a text chain opens as one block, also with brackets in it; ⊕ adds an input (with an empty text), ⊖ removes
    # the last one, down to two.
    if viewport.is_mobile:
        return
    workspace = _open_blocks(page, "LET name = 'you';\nPRINT 'Hi ' + (name + '!');")
    canvas = workspace.locator(".blocklySvg .blocklyBlockCanvas")
    expect(canvas.get_by_text("+", exact=True)).to_have_count(2)
    remove = canvas.locator('[aria-label="Remove the last input"]')
    add = canvas.locator('[aria-label="Add input"]')
    add.click()
    expect(canvas.get_by_text("+", exact=True)).to_have_count(3)
    assert _code(page) == "LET name = 'you';\nPRINT 'Hi ' + name + '!' + '';"
    remove.click()
    remove.click()
    expect(canvas.get_by_text("+", exact=True)).to_have_count(1)
    # The removed input's text stays on the workspace (left out of the code), and ⊖ is gone at two inputs.
    expect(canvas.get_by_text("!", exact=True)).to_be_visible()
    assert _code(page) == "LET name = 'you';\nPRINT 'Hi ' + name;"
    expect(remove).to_be_hidden()
    # Undo brings the input back with its text.
    page.keyboard.press("Control+z")
    expect(canvas.get_by_text("+", exact=True)).to_have_count(2)


def test_functions_open_as_blocks(page: Page, viewport: Viewport) -> None:
    """#331: functions, RETURN and calls of the script's functions have blocks; a call's arguments grow and shrink."""
    if viewport.is_mobile:
        return
    source: Final = "\n".join(
        [
            "FUNCTION thank(name: string) ~> string {",
            "    RETURN 'Thanks, ' + name + '!';",
            "}",
            "chat.send(thank(event().user.name));",
        ]
    )
    workspace = _open_blocks(page, source)
    canvas = workspace.locator(".blocklySvg .blocklyBlockCanvas")
    for label in ("function", "return"):
        expect(canvas.get_by_text(label, exact=True).first).to_be_visible()
    expect(canvas.get_by_text("code", exact=True)).to_have_count(0)
    status = page.get_by_test_id("script-editor-status")
    expect(status).not_to_contain_text("A block has an empty slot")
    code = page.get_by_test_id("event-script-editor").get_by_label("Script", exact=True)
    page.get_by_test_id("event-script-editor").get_by_role("tab", name="Code").click()
    expect(code).to_have_value(source)
