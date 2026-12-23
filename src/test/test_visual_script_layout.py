"""Tests for the layout of a script's blocks (#436, `chatbot2k.visual_scripts.layout`): the stacks and the collapsed
blocks are kept for the code they were saved with."""

import copy
import json
from typing import Final
from typing import cast

from chatbot2k.visual_scripts.blocks_to_code import blocks_to_code
from chatbot2k.visual_scripts.code_to_blocks import code_to_blocks
from chatbot2k.visual_scripts.layout import apply_layout
from chatbot2k.visual_scripts.layout import layout_from_form
from chatbot2k.visual_scripts.layout import layout_of
from chatbot2k.visual_scripts.palette import Json

_SOURCE: Final = "\n".join(
    [
        "LET who = event_user();",
        "IF who == 'x' {",
        "    chat.send('a');",
        "    chat.send(upper('b'));",
        "}",
        "chat.send('Hi ' + who);",
        "tts.say('Thanks');",
    ]
)

type _Block = dict[str, Json]


def _tops(workspace: dict[str, Json]) -> list[_Block]:
    return cast(list[_Block], cast(_Block, workspace["blocks"])["blocks"])


def _next(block: _Block) -> _Block:
    return cast(_Block, cast(_Block, block["next"])["block"])


def _input(block: _Block, name: str) -> _Block:
    return cast(_Block, cast(_Block, cast(_Block, block["inputs"])[name])["block"])


def _arranged() -> dict[str, Json]:
    """The blocks of `_SOURCE` as the user left them: in three stacks (the first two statements, then one, then one;
    the second stack is to the right of the first), with the IF block and a value block inside it collapsed."""
    workspace: Final = code_to_blocks(_SOURCE)
    (let,) = _tops(workspace)
    condition = _next(let)
    send = _next(condition)
    say = _next(send)
    del condition["next"]
    del send["next"]
    condition["collapsed"] = True
    upper_call = _input(_input(_next(_input(condition, "DO0")), "ARG0"), "ARG0")
    upper_call["collapsed"] = True
    let["x"], let["y"] = 24, 24
    send["x"], send["y"] = 400, 30
    say["x"], say["y"] = 24, 300
    _tops(workspace).extend([say, send])
    return workspace


def test_the_layout_is_kept_for_the_code() -> None:
    arranged: Final = _arranged()
    # The stacks run from top to bottom: the code is the same.
    assert blocks_to_code(arranged).code == blocks_to_code(code_to_blocks(_SOURCE)).code

    layout: Final = layout_of(arranged, _SOURCE)
    assert layout is not None
    assert json.loads(layout)["stacks"] == [
        {"x": 24, "y": 24, "statements": 2},
        {"x": 400, "y": 30, "statements": 1},
        {"x": 24, "y": 300, "statements": 1},
    ]
    assert json.loads(layout)["collapsed"] == [[["", 1]], [["", 1], ["DO0", 1], ["ARG0", 0], ["ARG0", 0]]]

    reopened: Final = apply_layout(code_to_blocks(_SOURCE), layout)
    # The same blocks, where they were (the stacks in the order of the code).
    expected: Final = copy.deepcopy(arranged)
    _tops(expected).sort(key=lambda block: (cast(float, block["y"]), cast(float, block["x"])))
    assert reopened == expected
    assert blocks_to_code(reopened).code == blocks_to_code(arranged).code


def test_the_layout_ignores_the_formatting_of_the_code() -> None:
    layout: Final = layout_of(_arranged(), _SOURCE)
    assert layout is not None
    reformatted: Final = _SOURCE.replace("\n", "\n\n").replace("    ", "  ")
    assert len(_tops(apply_layout(code_to_blocks(reformatted), layout))) == 3
    # Blocks the form sends as JSON.
    assert layout_from_form(json.dumps(_arranged()), reformatted) == layout


def test_changed_code_opens_in_one_stack() -> None:
    layout: Final = layout_of(_arranged(), _SOURCE)
    assert layout is not None
    changed: Final = _SOURCE.replace("'Thanks'", "'Danke'")
    workspace: Final = code_to_blocks(changed)
    assert apply_layout(copy.deepcopy(workspace), layout) == workspace


def test_blocks_that_dont_stand_for_the_code_have_no_layout() -> None:
    assert layout_of(_arranged(), _SOURCE + "\nPRINT 1;") is None
    assert layout_of(_arranged(), "PRINT") is None
    assert layout_from_form("{", _SOURCE) is None


def test_a_code_block_with_two_statements_has_no_layout() -> None:
    # The code made from it opens as two blocks: the layout wouldn't fit them.
    workspace: Final[dict[str, Json]] = {
        "blocks": {"languageVersion": 0, "blocks": [{"type": "cb_raw_statement", "x": 0, "y": 0, "fields": {}}]}
    }
    raw: Final = _tops(workspace)[0]
    raw["fields"] = {"CODE": "PRINT 1;\nPRINT 2;"}
    assert blocks_to_code(workspace).code == "PRINT 1;\nPRINT 2;"
    assert layout_of(workspace, "PRINT 1;\nPRINT 2;") is None


def test_unreadable_layouts_are_ignored() -> None:
    workspace: Final = code_to_blocks(_SOURCE)
    for layout in ("", "{", "[]", json.dumps({"version": 2, "code": "x", "stacks": []})):
        assert apply_layout(copy.deepcopy(workspace), layout) == workspace
