"""Comment attachment (spec §2.2): moves the comments the lexer kept as trivia into the syntax tree.

A comment belongs to the next declaration, statement, match arm, record field or enum variant, or to a block's
trailing value (its `Layout.comments_before`); without one, to the end of the enclosing block, `match`, record, enum or
script (`end_comments`). A comment that starts on the line where the previous one of these ends is a trailing comment
of that one (`Layout.comments_after`): `x += 1;   // why`. A comment anywhere else inside one of them (between the
arguments of a call, in an interpolation, …) moves to the front of the innermost one that contains it.

Empty lines are kept as flags (`blank_line_before`); several empty lines count as one, and an empty line right after a
`{` or at the start of the script is dropped.
"""

import dataclasses
from collections.abc import Iterator
from collections.abc import Mapping
from collections.abc import Sequence
from typing import Final
from typing import cast
from typing import final

from chatbot2k.scripting import ast
from chatbot2k.scripting.lexer import Token
from chatbot2k.scripting.source import Span

# The nodes that carry a `Layout` (besides a block's trailing value).
_HOLDERS: Final = (
    ast.ImportDeclaration,
    ast.FunctionDeclaration,
    ast.RecordDeclaration,
    ast.EnumDeclaration,
    ast.ConstDeclaration,
    ast.StoreDeclaration,
    ast.SignalDeclaration,
    ast.LetStatement,
    ast.AssignStatement,
    ast.ExpressionStatement,
    ast.ForStatement,
    ast.WhileStatement,
    ast.BreakStatement,
    ast.ContinueStatement,
    ast.ReturnStatement,
    ast.SpawnStatement,
    ast.MatchArm,
    ast.FieldDeclaration,
    ast.VariantDeclaration,
)

type _Container = ast.Script | ast.Block | ast.MatchExpression | ast.RecordDeclaration | ast.EnumDeclaration
type _Node = object  # Any AST dataclass.


def attach_comments(script: ast.Script, tokens: Sequence[Token]) -> ast.Script:
    """Return `script` with the comments of `tokens` (the tokens it was parsed from) attached."""
    comments: Final = _collect_comments(tokens)
    if not comments and not _has_blank_lines(script, tokens):
        return script
    attacher: Final = _Attacher(tokens)
    for comment in comments:
        attacher.assign(script, comment)
    return cast(ast.Script, attacher.rebuild(script))


def _collect_comments(tokens: Sequence[Token]) -> list[ast.Comment]:
    comments: Final[list[ast.Comment]] = []
    for index, token in enumerate(tokens):
        previous_end_line = tokens[index - 1].span.end.line if index > 0 else None
        for trivia in token.leading_trivia:
            blank = previous_end_line is not None and trivia.span.start.line - previous_end_line >= 2
            comments.append(ast.Comment(text=trivia.text, blank_line_before=blank, span=trivia.span))
            previous_end_line = trivia.span.end.line
    return comments


def _has_blank_lines(script: ast.Script, tokens: Sequence[Token]) -> bool:
    lines: Final = [token.span.start.line for token in tokens if token.span.start_offset < script.span.end_offset]
    return any(b - a >= 2 for a, b in zip(lines, lines[1:], strict=False))


@final
class _Attacher:
    def __init__(self, tokens: Sequence[Token]) -> None:
        self._tokens: Final = tokens
        self._token_at: Final[Mapping[int, int]] = {token.span.start_offset: i for i, token in enumerate(tokens)}
        self._before: Final[dict[int, list[ast.Comment]]] = {}
        self._after: Final[dict[int, list[ast.Comment]]] = {}
        self._end: Final[dict[int, list[ast.Comment]]] = {}

    # Assigning comments to nodes.

    def assign(self, script: ast.Script, comment: ast.Comment) -> None:
        offset: Final = comment.span.start_offset
        container: _Container = script
        while True:
            children = _holder_children(container)
            inside = next((child for child in children if _contains(child, offset)), None)
            if inside is not None:
                nested = _find_container(inside, offset)
                if nested is None:
                    # Inside a statement (or arm, …) but in no block of it: move it to the statement's front.
                    self._before.setdefault(id(inside), []).append(
                        dataclasses.replace(comment, blank_line_before=False)
                    )
                    return
                container = nested
                continue
            previous = next((c for c in reversed(children) if _span(c).end_offset <= offset), None)
            if previous is not None and _span(previous).end.line == comment.span.start.line:
                self._after.setdefault(id(previous), []).append(dataclasses.replace(comment, blank_line_before=False))
                return
            following = next((c for c in children if _span(c).start_offset >= offset), None)
            if following is not None:
                self._before.setdefault(id(following), []).append(comment)
            else:
                self._end.setdefault(id(container), []).append(comment)
            return

    # Rebuilding the tree with the comments.

    def rebuild(self, node: _Node) -> _Node:
        if not dataclasses.is_dataclass(node) or isinstance(node, ast.Name | ast.Comment | ast.Layout):
            return node
        changes: Final[dict[str, object]] = {}
        for field in dataclasses.fields(node):
            if field.name == "span":
                continue
            value = getattr(node, field.name)
            rebuilt = self._rebuild_value(value)
            if rebuilt is not value:
                changes[field.name] = rebuilt
        if isinstance(node, _HOLDERS):
            changes["layout"] = self._layout(node)
        if isinstance(node, ast.Block) and node.value is not None:
            changes["value_layout"] = self._layout(node.value)
        if isinstance(node, ast.Script | ast.Block | ast.MatchExpression | ast.RecordDeclaration | ast.EnumDeclaration):
            changes["end_comments"] = tuple(self._end.get(id(node), ()))
            changes.update(self._normalize_first(node, changes))
        return dataclasses.replace(node, **changes) if changes else node  # pyright: ignore[reportArgumentType, reportUnknownVariableType]

    def _rebuild_value(self, value: object) -> object:
        if isinstance(value, tuple):
            items: Final = cast(tuple[object, ...], value)
            rebuilt: Final = tuple(self._rebuild_value(item) for item in items)
            return rebuilt if any(a is not b for a, b in zip(rebuilt, items, strict=True)) else items
        return self.rebuild(value)

    def _layout(self, node: _Node) -> ast.Layout:
        return ast.Layout(
            comments_before=tuple(self._before.get(id(node), ())),
            blank_line_before=self._blank_line_before(_span(node).start_offset),
            comments_after=tuple(self._after.get(id(node), ())),
        )

    def _blank_line_before(self, offset: int) -> bool:
        """Whether an empty line separates the token at `offset` from the token or comment before it."""
        index: Final = self._token_at.get(offset)
        if index is None:
            return False
        token: Final = self._tokens[index]
        if token.leading_trivia:
            previous_line = token.leading_trivia[-1].span.end.line
        elif index > 0:
            previous_line = self._tokens[index - 1].span.end.line
        else:
            return False
        return token.span.start.line - previous_line >= 2

    def _normalize_first(self, container: _Container, changes: dict[str, object]) -> dict[str, object]:
        """Drop the empty line before the first thing after the opening `{` (or at the start of the script)."""
        match container:
            case ast.Script():
                field = "items"
            case ast.Block():
                field = "statements"
            case ast.MatchExpression():
                field = "arms"
            case ast.RecordDeclaration():
                field = "fields"
            case ast.EnumDeclaration():
                field = "variants"
        children = cast(tuple[_Node, ...], changes.get(field, getattr(container, field)))
        if children:
            first = children[0]
            layout = cast(ast.Layout, getattr(first, "layout"))  # noqa: B009
            return {field: (dataclasses.replace(first, layout=_drop_first_blank(layout)), *children[1:])}  # pyright: ignore[reportArgumentType]
        if isinstance(container, ast.Block) and container.value is not None:
            layout = cast(ast.Layout, changes.get("value_layout", container.value_layout))
            return {"value_layout": _drop_first_blank(layout)}
        end = cast(tuple[ast.Comment, ...], changes.get("end_comments", ()))
        if end:
            return {"end_comments": (dataclasses.replace(end[0], blank_line_before=False), *end[1:])}
        return {}


def _drop_first_blank(layout: ast.Layout) -> ast.Layout:
    if layout.comments_before:
        first: Final = dataclasses.replace(layout.comments_before[0], blank_line_before=False)
        return dataclasses.replace(layout, comments_before=(first, *layout.comments_before[1:]))
    return dataclasses.replace(layout, blank_line_before=False)


def _span(node: _Node) -> Span:
    return cast(Span, getattr(node, "span"))  # noqa: B009


def _contains(node: _Node, offset: int) -> bool:
    span: Final = _span(node)
    return span.start_offset <= offset < span.end_offset


def _holder_children(container: _Container) -> tuple[_Node, ...]:
    match container:
        case ast.Script(items=items):
            return items
        case ast.Block(statements=statements, value=value):
            return statements if value is None else (*statements, value)
        case ast.MatchExpression(arms=arms):
            return arms
        case ast.RecordDeclaration(fields=fields):
            return fields
        case ast.EnumDeclaration(variants=variants):
            return variants


def _inner_start(container: _Container) -> int:
    """Where the part of `container` that holds its children starts (after the `{`)."""
    match container:
        case ast.Script():
            return 0
        case ast.Block():
            return container.span.start_offset + 1
        case ast.MatchExpression(scrutinee=scrutinee):
            return scrutinee.span.end_offset
        case ast.RecordDeclaration(name=name) | ast.EnumDeclaration(name=name):
            return name.span.end_offset


def _find_container(node: _Node, offset: int) -> _Container | None:
    """The outermost block, `match`, record or enum declaration in `node` (itself included) whose children part holds
    `offset`."""
    if (
        isinstance(node, ast.Block | ast.MatchExpression | ast.RecordDeclaration | ast.EnumDeclaration)
        and _inner_start(node) <= offset < node.span.end_offset
    ):
        return node
    for child in _children(node):
        if _contains(child, offset):
            found = _find_container(child, offset)
            if found is not None:
                return found
    return None


def _children(node: _Node) -> Iterator[_Node]:
    if not dataclasses.is_dataclass(node):
        return
    for field in dataclasses.fields(node):
        value: object = getattr(node, field.name)
        items = cast(tuple[object, ...], value) if isinstance(value, tuple) else (value,)
        for item in items:
            if dataclasses.is_dataclass(item) and hasattr(item, "span") and not isinstance(item, ast.Name):
                yield item
