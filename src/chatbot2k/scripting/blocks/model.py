"""The JSON shapes of the blocks (spec §8.2): one block type per construct, in Blockly's serialization.

A block is `{"type": …, "fields": {…}, "inputs": {…}, "extraState": {…}, "next": {"block": …}}`. Value inputs hold
`{"block": …}`; a statement input holds the first block of a stack, chained through `next`. Names of fields and inputs
are upper case; numbered ones count from 0 (`ARG0`, `ARG1`, …, with their count in `extraState`).

- **Lists in declarations** (parameters, record fields, enum variants, match arms) are stacks of row blocks in a
  statement input (`PARAMS`, `FIELDS`, `VARIANTS`, `ARMS`). Lists in expressions (arguments, list and map items,
  record literal fields, text parts) are numbered inputs.
- **Bodies** (`{ … }` of functions, loops, `if` branches, block arms, lambdas): the statements are a stack in the
  input `NAME`, a trailing value without `;` is the value block in `NAME_VALUE`. The comments before the closing `}`
  and those of the value are kept in `extraState.bodies[NAME]` (`end`, `valueLayout`).
- **Adaptive blocks** (calls, `if`, `match`, blocks): `extraState.statement` is `true` where the block stands in a
  stack as a statement (§8.1).
- **Comments** (§8.2 "comment: attached to the next block"): a block's `extraState.layout` holds the comments before it
  (`before`: `[{"text": "// …", "blank": bool}]`, `text` with its delimiters, `blank` for an empty line before the
  comment), `blank` for an empty line right before the block, and the trailing comments on its last line (`after`:
  texts). Comments before a closing `}` are `end` (or `endComments` of records, enums and `match`; `endComments` of the
  workspace for the end of the script).
- **Types** are blocks too (the type picker): `v3_type` with `LIBRARY`, `NAME` and `ARG0…`; `v3_type_optional`;
  `v3_type_bounded` for `Int(1..=100)`.
- Numbers keep their text as written (`1_000`), so the printer keeps the separators.
"""

from collections.abc import Mapping
from typing import Final
from typing import Optional

from chatbot2k.scripting import ast
from chatbot2k.scripting.checker.types import TRIGGER_TYPE_NAME

type Json = dict[str, Json] | list[Json] | str | int | float | bool | None
type BlockJson = dict[str, Json]

# Binary operators by block type (§8.2 "arithmetic, compare, and/or, default, range").
OPERATOR_BLOCKS: Final[Mapping[ast.BinaryOperator, str]] = {
    **dict.fromkeys(
        (
            ast.BinaryOperator.ADD,
            ast.BinaryOperator.SUBTRACT,
            ast.BinaryOperator.MULTIPLY,
            ast.BinaryOperator.DIVIDE,
            ast.BinaryOperator.REMAINDER,
        ),
        "v3_arithmetic",
    ),
    **dict.fromkeys(
        (
            ast.BinaryOperator.EQUAL,
            ast.BinaryOperator.NOT_EQUAL,
            ast.BinaryOperator.LESS,
            ast.BinaryOperator.LESS_EQUAL,
            ast.BinaryOperator.GREATER,
            ast.BinaryOperator.GREATER_EQUAL,
        ),
        "v3_compare",
    ),
    ast.BinaryOperator.AND: "v3_logic",
    ast.BinaryOperator.OR: "v3_logic",
    ast.BinaryOperator.COALESCE: "v3_default",
    ast.BinaryOperator.RANGE_EXCLUSIVE: "v3_range",
    ast.BinaryOperator.RANGE_INCLUSIVE: "v3_range",
}
OPERATOR_BLOCK_TYPES: Final = frozenset(OPERATOR_BLOCKS.values())
UNARY_BLOCKS: Final[Mapping[ast.UnaryOperator, str]] = {
    ast.UnaryOperator.NOT: "v3_not",
    ast.UnaryOperator.NEGATE: "v3_negate",
}

# Declarations with an "export" checkbox.
EXPORTABLE: Final = frozenset({"v3_function", "v3_main", "v3_record", "v3_enum", "v3_const", "v3_store", "v3_signal"})


def comments_json(comments: tuple[ast.Comment, ...]) -> list[Json]:
    return [{"text": comment.text, "blank": comment.blank_line_before} for comment in comments]


def layout_json(layout: ast.Layout) -> BlockJson:
    """`extraState.layout` of a block; empty without comments and empty lines."""
    result: Final[BlockJson] = {}
    if layout.comments_before:
        result["before"] = comments_json(layout.comments_before)
    if layout.blank_line_before:
        result["blank"] = True
    if layout.comments_after:
        result["after"] = [comment.text for comment in layout.comments_after]
    return result


def trigger_parameter(function: ast.FunctionDeclaration) -> Optional[str]:
    """The name of `main`'s first parameter if its type is `Trigger` (§5.2); `None` otherwise."""
    first: Final = function.parameters[0] if function.parameters else None
    if function.name.text != "main" or first is None:
        return None
    type_: Final = first.type
    is_trigger: Final = isinstance(type_, ast.NamedType) and type_.library is None and type_.name.text == "Trigger"
    return first.name.text if is_trigger else None


def is_when_triggered(match: ast.MatchExpression, trigger: Optional[str]) -> bool:
    """Whether `match` is a "when triggered" block (§8.2): a `match` on `main`'s trigger parameter `trigger` with one
    arm per variant, each a plain `Trigger::Variant` pattern."""
    if trigger is None or not (isinstance(match.scrutinee, ast.NameReference) and match.scrutinee.name.text == trigger):
        return False
    variants: Final = [
        arm.pattern.variant.text
        for arm in match.arms
        if isinstance(arm.pattern, ast.VariantPattern)
        and arm.pattern.library is None
        and arm.pattern.enum.text == TRIGGER_TYPE_NAME
    ]
    return len(variants) == len(match.arms) == len(set(variants))
