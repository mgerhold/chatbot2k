"""The "add missing arms" and "when triggered" logic of the block editor (spec §8.2).

- **Add missing arms:** for a `match` on an enum (also `Option`, `Bool`, `Trigger`), one new arm per variant that the
  arms don't cover completely, in declaration order. The type comes from the checker, so the script must parse.
- **When triggered:** a `match` on `main`'s trigger with one arm per enabled trigger kind (in the order of `Trigger`'s
  variants). When the triggers change, arms of kinds that are still enabled are kept as they are, arms of disabled
  kinds are removed and new kinds get a new arm. The result lists the removed arms and whether each is empty: the
  editor removes empty arms silently and asks before removing arms that hold blocks (#491, 2026-12-27).

New arms have empty bodies, and `_` for the variant's data: a binding would be an unused name (an error, §4.12) until
the body uses it.
"""

import copy
from collections.abc import Iterable
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Final
from typing import Optional
from typing import cast
from typing import final

from chatbot2k.scripting import ast
from chatbot2k.scripting.blocks.from_blocks import NO_SPAN
from chatbot2k.scripting.blocks.from_blocks import read_blocks
from chatbot2k.scripting.blocks.model import BlockJson
from chatbot2k.scripting.blocks.model import Json
from chatbot2k.scripting.blocks.to_blocks import arm_blocks
from chatbot2k.scripting.blocks.to_blocks import block
from chatbot2k.scripting.blocks.to_blocks import chain
from chatbot2k.scripting.blocks.to_blocks import child_object
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.checker.patterns import missing_constructors
from chatbot2k.scripting.checker.script import check_script
from chatbot2k.scripting.checker.types import BOOL
from chatbot2k.scripting.checker.types import TRIGGER_TYPE_NAME
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.checker.types import OptionType
from chatbot2k.scripting.checker.types import Type
from chatbot2k.scripting.checker.walk import descendants
from chatbot2k.scripting.parser import parse
from chatbot2k.scripting.printer import print_script


def _name(text: str) -> ast.Name:
    return ast.Name(text=text, span=NO_SPAN)


def _new_arm(pattern: ast.Pattern) -> ast.MatchArm:
    return ast.MatchArm(
        pattern=pattern, body=ast.Block(statements=(), value=None, span=NO_SPAN), layout=ast.NO_LAYOUT, span=NO_SPAN
    )


def _variant_pattern(library: Optional[str], enum: str, variant: str, field_count: int) -> ast.VariantPattern:
    return ast.VariantPattern(
        library=None if library is None else _name(library),
        enum=_name(enum),
        variant=_name(variant),
        arguments=tuple(ast.WildcardPattern(span=NO_SPAN) for _ in range(field_count)) or None,
        span=NO_SPAN,
    )


def _library_alias(script: ast.Script, library: str) -> str:
    """How `script` refers to `library`: its import alias, or its name."""
    for item in script.items:
        if isinstance(item, ast.ImportDeclaration) and item.library.text == library:
            return library if item.alias is None else item.alias.text
    return library


def missing_arms(script: ast.Script, match: ast.MatchExpression, context: CheckContext) -> tuple[ast.MatchArm, ...]:
    """New arms for the variants that the arms of `match` (a node of `script`, parsed with positions) don't cover."""
    type_: Final[Optional[Type]] = check_script(script, context).expressions.types.get(match.scrutinee)
    arms: Final[list[ast.MatchArm]] = []
    for name, field_count in missing_constructors(match, type_):
        if type_ == BOOL:
            pattern: ast.Pattern = ast.BoolPattern(value=name == "true", span=NO_SPAN)
        elif isinstance(type_, OptionType):
            pattern = _variant_pattern(None, "Option", name, field_count)
        else:
            enum = cast(EnumType, type_)
            library = None if enum.library is None else _library_alias(script, enum.library)
            pattern = _variant_pattern(library, enum.name, name, field_count)
        arms.append(_new_arm(pattern))
    return tuple(arms)


def missing_arm_blocks(workspace: object, match_block_id: str, context: CheckContext) -> Optional[list[BlockJson]]:
    """The blocks of the missing arms of the `match` block `match_block_id`, to add to its arms; `None` if its type
    can't be found because the blocks don't make valid code yet (or there's no such block)."""
    read: Final = read_blocks(workspace)
    match: Final = read.matches.get(match_block_id)
    if match is None or read.problems:
        return None
    # The checker needs positions: check the printed code and find the same `match` in it.
    built: Final = [node for node in descendants(read.script) if isinstance(node, ast.MatchExpression)]
    parsed: Final = parse(print_script(read.script))
    if parsed.diagnostics:
        return None
    reparsed: Final = [node for node in descendants(parsed.script) if isinstance(node, ast.MatchExpression)]
    index: Final = next(i for i, node in enumerate(built) if node is match)
    return arm_blocks(parsed.script, missing_arms(parsed.script, reparsed[index], context))


# When triggered.


def _trigger_arm(kind: TriggerKind) -> ast.MatchArm:
    return _new_arm(_variant_pattern(None, TRIGGER_TYPE_NAME, kind.variant_name, 0 if kind.payload is None else 1))


def _enabled(kinds: Iterable[TriggerKind]) -> list[TriggerKind]:
    chosen: Final = set(kinds)
    return [kind for kind in TriggerKind if kind in chosen]


_EMPTY_SCRIPT: Final = ast.Script(items=(), span=NO_SPAN)


def when_triggered_block(kinds: Iterable[TriggerKind], trigger: str = "trigger") -> Optional[BlockJson]:
    """A new "when triggered" block for a script with these trigger kinds (`None` for a library)."""
    enabled: Final = _enabled(kinds)
    if not enabled:
        return None
    arms: Final = arm_blocks(_EMPTY_SCRIPT, [_trigger_arm(kind) for kind in enabled])
    return block("v3_when_triggered", {"NAME": trigger}, {"ARMS": chain(arms)})


def _blocks(value: object) -> Iterator[dict[str, Json]]:
    """Every block in a block's inputs and `next`, depth first."""
    if not isinstance(value, dict):
        return
    current: Final = cast(dict[str, Json], value)
    for name in ("inputs", "next"):
        children = current.get(name)
        holders = (
            cast(dict[str, Json], children).values() if name == "inputs" and isinstance(children, dict) else [children]
        )
        for holder in holders:
            child = holder.get("block") if isinstance(holder, dict) else None
            if isinstance(child, dict):
                yield child
                yield from _blocks(child)


def _stack(first: Json) -> list[BlockJson]:
    result: Final[list[BlockJson]] = []
    current = first
    while isinstance(current, dict):
        result.append(current)
        following = current.pop("next", None)
        current = following.get("block") if isinstance(following, dict) else None
    return result


def _arm_variant(arm: BlockJson) -> Optional[str]:
    pattern: Final = cast(dict[str, Json], arm.get("inputs", {})).get("PATTERN")
    block_: Final = pattern.get("block") if isinstance(pattern, dict) else None
    fields: Final = block_.get("fields") if isinstance(block_, dict) else None
    return cast(Optional[str], fields.get("VARIANT")) if isinstance(fields, dict) else None


@final
@dataclass(frozen=True, slots=True)
class DroppedArm:
    """An arm of a "when triggered" block that regenerating removes, because its trigger kind is disabled.

    `empty`: it holds no blocks and no comments, so the editor removes it silently; otherwise it asks first (#491).
    """

    variant: str  # `Raid`, …
    empty: bool


@final
@dataclass(frozen=True, slots=True)
class RegeneratedWorkspace:
    workspace: object  # A copy of the workspace with the regenerated arms.
    dropped: tuple[DroppedArm, ...]  # In the order of the blocks.

    @property
    def needs_confirmation(self) -> bool:
        return any(not arm.empty for arm in self.dropped)


def regenerate_when_triggered(workspace: object, kinds: Iterable[TriggerKind]) -> RegeneratedWorkspace:
    """`workspace` (a copy) with the arms of every "when triggered" block in `main` regenerated for `kinds`, and the
    arms that are removed. The editor applies it right away if no removed arm holds blocks, and asks first otherwise."""
    enabled: Final = _enabled(kinds)
    result: Final[object] = copy.deepcopy(workspace)
    root: Final = _object(result)
    dropped: Final[list[DroppedArm]] = []
    if enabled and root is not None:
        _regenerate(root, enabled, dropped)
    return RegeneratedWorkspace(result, tuple(dropped))


def _object(value: object) -> Optional[dict[str, Json]]:
    return cast(dict[str, Json], value) if isinstance(value, dict) else None


def _is_empty_arm(arm: BlockJson) -> bool:
    inputs: Final = _object(arm.get("inputs")) or {}
    state: Final = _object(arm.get("extraState")) or {}
    return set(inputs) <= {"PATTERN"} and not state.get("bodies") and not state.get("layout")


def _regenerate(workspace: dict[str, Json], enabled: list[TriggerKind], dropped: list[DroppedArm]) -> None:
    top: Final = workspace.get("blocks")
    top_blocks: Final = top.get("blocks") if isinstance(top, dict) else None
    names: Final = {kind.variant_name for kind in enabled}
    for main in top_blocks if isinstance(top_blocks, list) else []:
        if not (isinstance(main, dict) and main.get("type") == "v3_main"):
            continue
        for found in _blocks(main):
            if found.get("type") != "v3_when_triggered":
                continue
            inputs = child_object(found, "inputs")
            arms_input = inputs.get("ARMS")
            old_arms = _stack(arms_input.get("block") if isinstance(arms_input, dict) else None)
            existing = {_arm_variant(arm): arm for arm in old_arms}
            dropped.extend(
                DroppedArm(variant or "", _is_empty_arm(arm))
                for variant, arm in existing.items()
                if variant not in names
            )
            arms = [
                existing.get(kind.variant_name) or arm_blocks(_EMPTY_SCRIPT, [_trigger_arm(kind)])[0]
                for kind in enabled
            ]
            inputs["ARMS"] = {"block": chain(arms)}
