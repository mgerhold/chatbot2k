"""The layout of a script's blocks (#436): where its stacks are on the workspace and which blocks are collapsed.

The code is the truth: the blocks are made from it each time they are opened (`code_to_blocks`), in one stack. The
layout is stored with the script, besides its code, so that the blocks open as they were left. It belongs to the code
it was saved with: if the code changed since (e.g. in the Code tab), the blocks open in one stack again.

The stacks run from top to bottom, then left to right (like the code, see `blocks_to_code`): the layout says how many
of the script's statements each stack has, and where it is. Collapsed blocks are found by their path: the statement's
index, then for each level the input's name and the index in its chain of blocks (0 for a value).
"""

import hashlib
import json
from collections.abc import Iterator
from typing import Final
from typing import Literal
from typing import Optional
from typing import cast

from pydantic import BaseModel
from pydantic import Field
from pydantic import ValidationError

from chatbot2k.visual_scripts.blocks_to_code import blocks_to_code
from chatbot2k.visual_scripts.blocks_to_code import is_statement_block
from chatbot2k.visual_scripts.code_to_blocks import NotConvertibleError
from chatbot2k.visual_scripts.code_to_blocks import code_to_blocks
from chatbot2k.visual_scripts.palette import Json

# A layout is ignored if the script has more blocks than this, or the layout more stacks or collapsed blocks.
_MAX_ITEMS: Final = 10_000

type _Object = dict[str, Json]
# The path of a block: ("", statement index), then (input name, index in the input's chain) for each level.
type BlockPath = list[tuple[str, int]]


class _Stack(BaseModel):
    x: float
    y: float
    statements: int = Field(ge=1)


class _Layout(BaseModel):
    version: Literal[1] = 1
    # The SHA-256 of the code the layout belongs to, as the blocks write it (`blocks_to_code`).
    code: str
    stacks: list[_Stack] = Field(max_length=_MAX_ITEMS)
    collapsed: list[BlockPath] = Field(default=[], max_length=_MAX_ITEMS)


def _code_key(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def _top_blocks(workspace: object) -> list[_Object]:
    blocks: Final = _object(_object(workspace).get("blocks")).get("blocks")
    return [_object(block) for block in cast(list[object], blocks)] if isinstance(blocks, list) else []


def _object(value: object) -> _Object:
    return cast(_Object, value) if isinstance(value, dict) else {}


def _number(value: object) -> float:
    return float(value) if isinstance(value, int | float) else 0.0


def _chain(block: Optional[_Object]) -> Iterator[_Object]:
    """The block and the blocks below it."""
    while block:
        yield block
        block = _object(_object(block.get("next")).get("block")) or None


def _input_block(block: _Object, name: str) -> Optional[_Object]:
    return _object(_object(_object(block.get("inputs")).get(name)).get("block")) or None


def _collapsed_paths(block: _Object, path: BlockPath) -> Iterator[BlockPath]:
    if block.get("collapsed") is True:
        yield path
    for name in _object(block.get("inputs")):
        for index, child in enumerate(_chain(_input_block(block, name))):
            yield from _collapsed_paths(child, [*path, (name, index)])


def layout_of(workspace: object, source_code: str) -> Optional[str]:
    """The layout (JSON) of the blocks of `workspace` (as Blockly saves it), or `None` if they don't stand for
    `source_code`: the code the form sends, which the blocks wrote (or which they were made from)."""
    try:
        made: Final = code_to_blocks(source_code)
    except NotConvertibleError:
        return None
    written: Final = blocks_to_code(made).code
    if blocks_to_code(workspace).code != written:
        return None
    tops: Final = sorted(
        (block for block in _top_blocks(workspace) if is_statement_block(block)),
        key=lambda block: (_number(block.get("y")), _number(block.get("x"))),
    )
    stacks: Final[list[_Stack]] = []
    collapsed: Final[list[BlockPath]] = []
    statement_count = 0
    for top in tops:
        chain = list(_chain(top))
        stacks.append(_Stack(x=_number(top.get("x")), y=_number(top.get("y")), statements=len(chain)))
        for index, block in enumerate(chain, start=statement_count):
            collapsed.extend(_collapsed_paths(block, [("", index)]))
        statement_count += len(chain)
    # The blocks the code makes must be the ones laid out (e.g. a "code" block with two statements becomes two).
    made_tops: Final = _top_blocks(made)
    if statement_count != (len(list(_chain(made_tops[0]))) if made_tops else 0):
        return None
    return _Layout(code=_code_key(written), stacks=stacks, collapsed=collapsed).model_dump_json()


def layout_from_form(workspace_json: str, source_code: str) -> Optional[str]:
    """The layout of the blocks the editor sent with a saved script (`blocks_layout`: the workspace as JSON)."""
    try:
        workspace: Final[object] = json.loads(workspace_json)
    except ValueError:
        return None
    return layout_of(workspace, source_code)


def apply_layout(workspace: dict[str, Json], layout_json: str) -> dict[str, Json]:
    """The blocks made from the code (`code_to_blocks`: one stack) laid out as `layout_json` says, if it belongs to
    their code; else as they are."""
    try:
        layout: Final = _Layout.model_validate_json(layout_json)
    except ValidationError:
        return workspace
    tops: Final = _top_blocks(workspace)
    if len(tops) != 1 or layout.code != _code_key(blocks_to_code(workspace).code):
        return workspace
    statements: Final = list(_chain(tops[0]))
    if len(statements) > _MAX_ITEMS or sum(stack.statements for stack in layout.stacks) != len(statements):
        return workspace
    for path in layout.collapsed:
        block = _block_at(statements, path)
        if block is not None:
            block["collapsed"] = True
    stack_tops: Final[list[Json]] = []
    start = 0
    for stack in layout.stacks:
        if start > 0:
            del statements[start - 1]["next"]
        top = statements[start]
        top["x"] = stack.x
        top["y"] = stack.y
        stack_tops.append(top)
        start += stack.statements
    return {"blocks": {"languageVersion": 0, "blocks": stack_tops}}


def _block_at(statements: list[_Object], path: BlockPath) -> Optional[_Object]:
    if not path or path[0][0] != "" or not 0 <= path[0][1] < len(statements):
        return None
    block: Optional[_Object] = statements[path[0][1]]
    for name, index in path[1:]:
        chain = list(_chain(_input_block(block, name))) if block else []
        block = chain[index] if 0 <= index < len(chain) else None
    return block
