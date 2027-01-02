"""End-to-end tests of the block editor of the new scripting language (#491, spec §8; PR 22), on the test-only page of
`e2e.blocks_v3_page` (the real script editors use the same bundle).

The blocks show the code and lose nothing of it (every spec example and every construct, comments included), edits
of the blocks write canonical code, the type picker, the pattern blocks, "add missing arms" and the naming help work,
typed inputs mark a block of the wrong type, and disabling a trigger asks first if its "when triggered" arm holds
blocks."""

import re
from typing import Final
from typing import Optional
from urllib.parse import urlencode

import pytest
from playwright.sync_api import Locator
from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.scripting.parser import parse
from chatbot2k.scripting.printer import print_script
from e2e.blocks_v3_page import PAGE_PATH
from e2e.helpers import Viewport
from test.scripting.spec_examples import ALL_EXAMPLES
from test.scripting.test_blocks_v3 import ALL_CONSTRUCTS
from test.scripting.test_blocks_v3 import COMMENTS

_BUNDLE: Final = "/static/js/blocks_editor_v3.bundle.js"

_EVENTS: Final = """\
function main(trigger: Trigger) {
    match trigger {
        Trigger::Follow(e) => {
            chat.send("Welcome, {e.user.name}!");
        }
        Trigger::Raid(_) => {}
    }
}
"""


def _canonical(source: str) -> str:
    parsed: Final = parse(source)
    assert not parsed.diagnostics, parsed.diagnostics
    return print_script(parsed.script)


def _open(page: Page, source: str, triggers: str = "") -> Locator:
    """Opens the test page with `source` and shows it as blocks; returns the workspace's block canvas."""
    page.goto(f"{PAGE_PATH}?{urlencode({'triggers': triggers, 'source': source})}")
    page.get_by_role("tab", name="Blocks").click()
    expect(page.get_by_role("tab", name="Blocks")).to_have_attribute("aria-selected", "true")
    canvas: Final = page.get_by_test_id("blocks-workspace").locator(".blocklyBlockCanvas")
    expect(canvas.locator(".blocklyDraggable").first).to_be_visible()
    return canvas


def _code(page: Page) -> str:
    page.get_by_role("tab", name="Code").click()
    code: Final = page.get_by_label("Script", exact=True)
    expect(code).to_be_visible()
    return code.input_value()


def _run(page: Page, script: str, argument: object = None) -> object:
    """Runs `script` (the body of an async function of `Blockly`, `workspace` and `argument`) in the page."""
    return page.evaluate(
        f"""async ([url, argument]) => {{
            const {{ Blockly }} = await import(url);
            const workspace = Blockly.getMainWorkspace();
            {script}
        }}""",
        [_BUNDLE, argument],
    )


def _touch(page: Page) -> None:
    """Moves the last top block a little, so the editor writes the code of the blocks; waits until it did."""
    with page.expect_response(re.compile(r"/scripts/v3/blocks/to-code$")) as response:
        _run(page, "workspace.getTopBlocks(true).at(-1).moveBy(1, 0);")
    assert response.value.ok
    page.wait_for_timeout(100)


def _desktop_only(viewport: Viewport) -> None:
    if viewport.is_mobile:
        pytest.skip("The block editor is only offered on large screens.")


def test_the_blocks_tab_is_desktop_only(page: Page, viewport: Viewport) -> None:
    page.goto(PAGE_PATH)
    blocks_tab: Final = page.get_by_role("tab", name="Blocks")
    if viewport.is_mobile:
        expect(blocks_tab).to_be_hidden()
        expect(page.get_by_label("Script", exact=True)).to_be_visible()
    else:
        expect(blocks_tab).to_be_visible()


@pytest.mark.parametrize(
    "source",
    [*ALL_EXAMPLES, ALL_CONSTRUCTS, COMMENTS],
    ids=[*(f"example-{index}" for index in range(len(ALL_EXAMPLES))), "all-constructs", "comments"],
)
def test_the_blocks_keep_the_code(page: Page, viewport: Viewport, source: str) -> None:
    # Code → blocks (in the browser) → code is the canonical code: the blocks keep everything of it.
    _desktop_only(viewport)
    _open(page, source)
    expect(page.get_by_test_id("script-editor-status")).not_to_contain_text("missing")
    _touch(page)
    assert _code(page) == _canonical(source)
    expect(page.locator(".blocks-problems")).to_have_count(0)


def test_editing_the_blocks_writes_canonical_code(page: Page, viewport: Viewport) -> None:
    _desktop_only(viewport)
    canvas: Final = _open(page, _EVENTS, "follow,raid")
    expect(canvas.get_by_text("when triggered", exact=True)).to_be_visible()
    expect(canvas.get_by_text("chat.send(", exact=True)).to_be_visible()
    # Opening the blocks doesn't change the code.
    expect(page.get_by_label("Script", exact=True)).to_have_value(_EVENTS)
    page.get_by_role("tab", name="Blocks").click()
    canvas.get_by_text("Welcome, ", exact=False).first.click()
    field: Final = page.locator(".blocklyHtmlInput")
    expect(field).to_be_visible()
    field.fill("Hello, ")
    field.press("Enter")
    expect(page.get_by_label("Script", exact=True)).to_have_value(
        re.compile(r'chat\.send\("Hello, \{e\.user\.name\}!"\);')
    )


def test_disabling_a_trigger_asks_before_deleting_an_arm_with_blocks(page: Page, viewport: Viewport) -> None:
    _desktop_only(viewport)
    _open(page, _EVENTS, "follow,raid")
    follow: Final = page.get_by_role("checkbox", name="Follow")
    follow.uncheck()
    dialog: Final = page.get_by_test_id("disable-trigger")
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text("The Follow arm contains blocks and will be deleted. Disable anyway?")
    # "Keep the trigger": nothing changes.
    dialog.get_by_role("button", name="Keep the trigger").click()
    expect(dialog).to_be_hidden()
    expect(follow).to_be_checked()
    expect(page.get_by_label("Script", exact=True)).to_have_value(re.compile(r"Trigger::Follow\(e\)"))

    follow.uncheck()
    expect(dialog).to_be_visible()
    dialog.get_by_role("button", name="Disable anyway").click()
    expect(dialog).to_be_hidden()
    expect(follow).not_to_be_checked()
    expect(page.get_by_label("Script", exact=True)).not_to_have_value(re.compile("Follow"))
    assert _code(page) == _canonical(
        "function main(trigger: Trigger) {\n    match trigger {\n        Trigger::Raid(_) => {}\n    }\n}\n"
    )


def test_an_empty_arm_is_removed_silently_and_enabling_adds_one(page: Page, viewport: Viewport) -> None:
    _desktop_only(viewport)
    _open(page, _EVENTS, "follow,raid")
    page.get_by_role("checkbox", name="Raid").uncheck()
    expect(page.get_by_label("Script", exact=True)).not_to_have_value(re.compile("Raid"))
    expect(page.get_by_test_id("disable-trigger")).to_have_count(0)
    page.get_by_role("checkbox", name="Subscribe").check()
    expect(page.get_by_label("Script", exact=True)).to_have_value(re.compile(r"Trigger::Subscribe\(_\) => \{\}"))
    # The toolbox follows the triggers: the Triggers category has the new payload's fields.
    workspace: Final = page.get_by_test_id("blocks-workspace")
    workspace.get_by_role("treeitem", name="Triggers").click()
    expect(page.locator(".blocklyFlyout").get_by_text("when triggered", exact=True)).to_be_visible()


def test_add_missing_arms(page: Page, viewport: Viewport) -> None:
    _desktop_only(viewport)
    source: Final = """\
enum Mood { Happy, Sad(reason: String) }

function main() {
    match Mood::Happy {
        Mood::Happy => {}
    }
}
"""
    canvas: Final = _open(page, source, "command")
    canvas.get_by_text("match", exact=True).click(button="right")
    page.get_by_role("menuitem", name="Add missing arms").click()
    expect(page.get_by_label("Script", exact=True)).to_have_value(re.compile(r"Mood::Sad\(_\) => \{\}"))


def test_naming_help_converts_names(page: Page, viewport: Viewport) -> None:
    _desktop_only(viewport)
    canvas: Final = _open(page, "function helper() {}\n", "command")
    canvas.get_by_text("helper", exact=True).click()
    field: Final = page.locator(".blocklyHtmlInput")
    field.fill("Show Card")
    field.press("Enter")
    expect(page.get_by_label("Script", exact=True)).to_have_value(re.compile(r"function show_card\(\)"))


def test_the_type_picker_adds_slots_for_generic_types(page: Page, viewport: Viewport) -> None:
    _desktop_only(viewport)
    _open(page, "const LIMIT: Int = 1;\n", "command")
    result: Final = _run(
        page,
        """const type = workspace.getAllBlocks(false).find((block) => block.type === "v3_type");
        type.setFieldValue("Map", "NAME");
        await new Promise((resolve) => setTimeout(resolve, 50));
        return type.inputList.filter((input) => input.name.startsWith("ARG")).length;""",
    )
    assert result == 2
    expect(page.locator(".blocks-problems")).to_contain_text("a type is missing")
    expect(page.get_by_label("Script", exact=True)).to_have_value(re.compile(r"const LIMIT: Map<_, _> = 1;"))


def _warning(page: Page, block_type: str) -> Optional[str]:
    return _run(
        page,
        """const block = workspace.getAllBlocks(false).find((candidate) => candidate.type === argument);
        return block.getIcon(Blockly.icons.WarningIcon.TYPE)?.getText() ?? null;""",
        block_type,
    )  # type: ignore[return-value]


def test_typed_inputs_mark_a_value_of_the_wrong_type(page: Page, viewport: Viewport) -> None:
    _desktop_only(viewport)
    _open(page, 'function main() {\n    chat.send(1);\n    chat.send("ok");\n}\n', "command")
    assert _warning(page, "v3_number") == "This is a Int, but String is expected here."
    assert _warning(page, "v3_text") is None


def test_pattern_blocks_choose_variants_of_the_enum(page: Page, viewport: Viewport) -> None:
    _desktop_only(viewport)
    source: Final = """\
enum Mood { Happy, Sad(reason: String) }

function main() {
    match Mood::Happy {
        Mood::Happy => {}
        _ => {}
    }
}
"""
    _open(page, source, "command")
    _run(
        page,
        """const pattern = workspace.getAllBlocks(false).find((block) => block.type === "v3_pattern_variant");
        pattern.setFieldValue("Sad", "VARIANT");""",
    )
    # The variant's field gets a slot (still empty: a problem until a pattern is put in).
    expect(page.get_by_label("Script", exact=True)).to_have_value(re.compile(r"Mood::Sad\(_\) => \{\}"))
    expect(page.locator(".blocks-problems")).to_contain_text("a pattern is missing")


def test_the_toolbox_is_trigger_aware(page: Page, viewport: Viewport) -> None:
    _desktop_only(viewport)
    _open(page, "function main() ~> Decision {\n    Decision::Fulfill\n}\n", "reward")
    workspace: Final = page.get_by_test_id("blocks-workspace")
    expect(workspace.get_by_role("treeitem", name="Declarations")).to_be_visible()
    expect(workspace.get_by_role("treeitem", name="Chat")).to_be_visible()
    workspace.get_by_role("treeitem", name="Triggers").click()
    flyout: Final = page.locator(".blocklyFlyout")
    expect(flyout.get_by_text("fulfill", exact=True)).to_be_visible()
    expect(flyout.get_by_text("refund, because", exact=True)).to_be_visible()


def test_code_with_errors_isnt_opened(page: Page, viewport: Viewport) -> None:
    _desktop_only(viewport)
    page.goto(f"{PAGE_PATH}?{urlencode({'source': 'function main( {'})}")
    page.get_by_role("tab", name="Blocks").click()
    expect(page.get_by_role("alert")).to_contain_text("The code can't be opened as blocks until this is fixed: line 1")
    expect(page.get_by_role("tab", name="Code")).to_have_attribute("aria-selected", "true")


def test_every_toolbox_block_is_known(page: Page, viewport: Viewport) -> None:
    # The toolbox comes from the server; every block in it has a definition here, and every category opens.
    _desktop_only(viewport)
    _open(page, "function main(trigger: Trigger) {}\n", "reward,follow")
    unknown: Final = _run(
        page,
        """const types = new Set();
        const toolbox = workspace.getToolbox();
        for (const item of toolbox.getToolboxItems()) {
            toolbox.setSelectedItem(item);
            for (const block of toolbox.getFlyout().getWorkspace().getTopBlocks(false)) {
                types.add(block.type);
            }
            for (const entry of item.getContents?.() ?? []) {
                if (entry.type && !Blockly.Blocks[entry.type]) {
                    types.add(`unknown: ${entry.type}`);
                }
            }
        }
        toolbox.clearSelection();
        return [...types].filter((type) => type.startsWith("unknown") || !type.startsWith("v3_"));""",
    )
    assert unknown == []


def test_comments_are_edited_with_the_comment_icon(page: Page, viewport: Viewport) -> None:
    _desktop_only(viewport)
    _open(page, "// Greets.\nfunction greet() {}\n", "command")
    comment: Final = _run(
        page,
        """const block = workspace.getTopBlocks(false)[0];
        const text = block.getCommentText();
        block.setCommentText("Greets everyone.\\n/* twice */");
        return text;""",
    )
    assert comment == "// Greets."
    expect(page.get_by_label("Script", exact=True)).to_have_value(
        "// Greets everyone.\n/* twice */\nfunction greet() {}\n"
    )


def test_if_gets_branches_from_its_context_menu(page: Page, viewport: Viewport) -> None:
    _desktop_only(viewport)
    canvas: Final = _open(
        page, 'function main(x: Int) {\n    if x > 1 {\n        chat.send("big");\n    }\n}\n', "command"
    )
    canvas.get_by_text("if", exact=True).click(button="right")
    page.get_by_role("menuitem", name="Add “else”").click()
    expect(page.get_by_label("Script", exact=True)).to_have_value(re.compile(r"\} else \{\s*\}"))


def test_main_uses_the_trigger_from_its_context_menu(page: Page, viewport: Viewport) -> None:
    _desktop_only(viewport)
    canvas: Final = _open(page, "function main() {}\n", "follow")
    canvas.get_by_text("main", exact=True).click(button="right")
    page.get_by_role("menuitem", name="Use the trigger").click()
    expect(page.get_by_label("Script", exact=True)).to_have_value("function main(trigger: Trigger) {}\n")


def test_a_let_that_shadows_a_name_is_marked(page: Page, viewport: Viewport) -> None:
    _desktop_only(viewport)
    canvas: Final = _open(
        page, "function main(count: Int) {\n    let count = count * 2;\n    let other = count;\n}\n", "command"
    )
    expect(canvas.get_by_text("(shadows an earlier name)", exact=True)).to_have_count(1)


def test_asset_arguments_are_a_dropdown_of_the_assets_names(page: Page, viewport: Viewport) -> None:
    """Scripts refer to assets by ID (#704): the block editor shows a dropdown of the assets' names that stores IDs."""
    _desktop_only(viewport)
    _open(page, 'function main() {\n    sound.play("as_chime");\n    chat.send("as_chime");\n}\n', "command")
    texts: Final = _run(
        page,
        """return workspace.getAllBlocks(true).filter((block) => block.type === "v3_text").map((block) => [
            block.getField("TEXT") instanceof Blockly.FieldDropdown,
            block.getField("TEXT").getText(),
            block.getFieldValue("TEXT"),
        ]);""",
    )
    # Only the asset argument is a dropdown; a text stays a text.
    assert texts == [[True, "chime", "as_chime"], [False, "as_chime", "as_chime"]]
    _run(
        page,
        """const block = workspace.getAllBlocks(true).find((block) => block.type === "v3_text");
        block.setFieldValue("as_pop", "TEXT");""",
    )
    expect(page.get_by_label("Script", exact=True)).to_have_value(re.compile(r'sound\.play\("as_pop"\);'))
