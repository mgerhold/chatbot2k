"""The canonical printer of the scripting language: syntax tree → source text.

`print_script(parse(s).script)` lays a script out in one canonical way, so printing is stable: printing the parse of
the printed text gives the same text again. Comments and empty lines (at most one in a row) are kept where the tree
holds them (`ast.Layout`, `end_comments`; attached by `comments.attach_comments`). The printer expects a tree without
syntax errors.

Layout rules:

- Indentation is 4 spaces; lines are at most 120 characters where the code allows it.
- Statements, declarations, match arms and comments each start on their own line. A trailing comment follows its node
  after two spaces.
- A block with statements, a `match` and a function body always span several lines. A block with only a value is
  written on one line (`{ none }`) if that fits.
- Lists in parentheses or brackets (arguments, parameters, list and map literals, variant fields) stay on one line if
  they fit. Otherwise their items move to one indented line of their own, and if that doesn't fit either, each item
  gets its own line and a trailing `,`. Lists in braces (record literals, record fields, enum variants) are
  either on one line (`{ a: 1, b: 2 }`) or one item per line with a trailing `,`. They get one item per line when
  they hold comments or were written over several lines (`multiline`), and otherwise when they don't fit.
- A match arm ends with `,` unless its body is block-like (a block, `if … else …`, `match`).
- Block-like statements (`if`, `match`, a block) have no `;`, except where it's needed to keep them statements.
- Parentheses are added only where the precedence table (§3.8) or the grammar needs them: around an operand that binds
  looser, around a record literal in a condition, around a block-like expression at the start of a longer statement,
  and around lambdas that aren't arguments or items.
- Numbers are written as in the source (`text`, with their `_` separators). In trees built without source text, they
  are written without separators, floats always with a `.` and no exponent. Strings are written with the shortest
  escapes (`\\n`, `\\"`, `{{`, …).
"""

from collections.abc import Iterable
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from enum import auto
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting import ast

INDENT: Final = 4
MAX_WIDTH: Final = 120
_TRAILING_COMMENT_GAP: Final = "  "


def print_script(script: ast.Script) -> str:
    """The canonical source text of `script` (ending with a line break unless it's empty)."""
    entries: Final = [_Entry(item.layout, _top_item(item)) for item in script.items]
    lines: Final = _lines(entries, script.end_comments)
    if not lines:
        return ""
    return _render(_join(_HARD, lines)) + "\n"


def print_expression(expression: ast.Expression) -> str:
    """The canonical source text of an expression (for tests and messages)."""
    return _render(_expression(expression))


# Documents: a small Wadler/Prettier-style layout language. A document is text, a concatenation (a list), a line
# break that is a space (or nothing) when its group fits on the line, a group, an indented part, or a choice between
# a broken and a flat form.


@final
class _LineKind(Enum):
    LINE = auto()  # A space, or a line break when the group is broken.
    SOFT = auto()  # Nothing, or a line break when the group is broken.
    HARD = auto()  # Always a line break.


@final
@dataclass(frozen=True, slots=True)
class _Line:
    kind: _LineKind


@final
@dataclass(frozen=True, slots=True)
class _Group:
    contents: "_Doc"
    broken: bool = False  # Always broken (it holds statements, comments, …).


@final
@dataclass(frozen=True, slots=True)
class _Nest:
    contents: "_Doc"


@final
@dataclass(frozen=True, slots=True)
class _IfBroken:
    broken: "_Doc"
    flat: "_Doc" = ""


@final
@dataclass(frozen=True, slots=True)
class _Flat:
    """Groups inside stay on one line (unless they are always broken): the code inside an interpolation."""

    contents: "_Doc"


type _Doc = str | list["_Doc"] | _Line | _Group | _Nest | _IfBroken | _Flat

_LINE: Final = _Line(_LineKind.LINE)
_SOFT: Final = _Line(_LineKind.SOFT)
_HARD: Final = _Line(_LineKind.HARD)


def _join(separator: _Doc, docs: Iterable[_Doc]) -> list[_Doc]:
    result: Final[list[_Doc]] = []
    for doc in docs:
        if result:
            result.append(separator)
        result.append(doc)
    return result


def _always_breaks(doc: _Doc) -> bool:
    """Whether `doc` holds a line break in any layout."""
    match doc:
        case str():
            return "\n" in doc
        case list():
            return any(_always_breaks(part) for part in doc)
        case _Line(kind=kind):
            return kind is _LineKind.HARD
        case _Group(contents=contents, broken=broken):
            return broken or _always_breaks(contents)
        case _Nest(contents=contents) | _Flat(contents=contents):
            return _always_breaks(contents)
        case _IfBroken(broken=broken, flat=flat):
            return _always_breaks(broken) and _always_breaks(flat)


@final
class _Mode(Enum):
    FLAT = auto()
    BROKEN = auto()


type _Command = tuple[int, _Mode, bool, _Doc]  # Indentation, mode, inside `_Flat`, document.


def _render(doc: _Doc) -> str:
    output: Final[list[str]] = []
    column = 0
    stack: Final[list[_Command]] = [(0, _Mode.BROKEN, False, doc)]
    while stack:
        indent, mode, flat_only, current = stack.pop()
        match current:
            case str():
                output.append(current)
                newline = current.rfind("\n")
                column = len(current) - newline - 1 if newline >= 0 else column + len(current)
            case list():
                stack.extend((indent, mode, flat_only, part) for part in reversed(current))
            case _Line(kind=kind):
                if mode is _Mode.FLAT and kind is not _LineKind.HARD:
                    if kind is _LineKind.LINE:
                        output.append(" ")
                        column += 1
                else:
                    output.append("\n" + " " * indent)
                    column = indent
            case _Group(contents=contents, broken=broken):
                if broken:
                    group_mode = _Mode.BROKEN
                elif mode is _Mode.FLAT or flat_only:
                    group_mode = _Mode.FLAT
                else:
                    fits = _fits(MAX_WIDTH - column, (indent, _Mode.FLAT, flat_only, contents), stack)
                    group_mode = _Mode.FLAT if fits else _Mode.BROKEN
                stack.append((indent, group_mode, flat_only, contents))
            case _Nest(contents=contents):
                # A nested part only indents its line breaks when its group is broken: inside a group that stays on one
                # line, an always-broken block lines up with the statement it is in.
                stack.append((indent + INDENT if mode is _Mode.BROKEN else indent, mode, flat_only, contents))
            case _IfBroken(broken=broken, flat=flat):
                stack.append((indent, mode, flat_only, broken if mode is _Mode.BROKEN else flat))
            case _Flat(contents=contents):
                stack.append((indent, mode, True, contents))
    return "\n".join(line.rstrip() for line in "".join(output).split("\n"))


def _fits(width: int, command: _Command, rest: Sequence[_Command]) -> bool:
    """Whether `command`, and what follows it up to the next line break, fits into `width` columns."""
    pending: Final[list[_Command]] = [command]
    rest_index = len(rest) - 1
    remaining = width
    while remaining >= 0:
        if not pending:
            if rest_index < 0:
                return True
            pending.append(rest[rest_index])
            rest_index -= 1
            continue
        indent, mode, flat_only, current = pending.pop()
        match current:
            case str():
                newline = current.find("\n")
                if newline >= 0:
                    return remaining - newline >= 0
                remaining -= len(current)
            case list():
                pending.extend((indent, mode, flat_only, part) for part in reversed(current))
            case _Line(kind=kind):
                if mode is _Mode.BROKEN or kind is _LineKind.HARD:
                    return True
                if kind is _LineKind.LINE:
                    remaining -= 1
            case _Group(contents=contents, broken=broken):
                pending.append((indent, _Mode.BROKEN if broken else mode, flat_only, contents))
            case _Nest(contents=contents) | _Flat(contents=contents):
                pending.append((indent, mode, flat_only, contents))
            case _IfBroken(broken=broken, flat=flat):
                pending.append((indent, mode, flat_only, broken if mode is _Mode.BROKEN else flat))
    return False


# Lines of declarations, statements, arms, fields and variants with their comments.


@final
@dataclass(frozen=True, slots=True)
class _Entry:
    layout: ast.Layout
    doc: _Doc
    separator: _Doc = ""  # Right after the node, before trailing comments: the `,` of an arm or field.


def _has_comments(layout: ast.Layout) -> bool:
    return bool(layout.comments_before or layout.comments_after)


def _lines(entries: Sequence[_Entry], end_comments: Sequence[ast.Comment]) -> list[_Doc]:
    """One document per line; an empty string stands for an empty line."""
    lines: Final[list[_Doc]] = []

    def add(doc: _Doc, *, blank: bool) -> None:
        if blank and lines:
            lines.append("")
        lines.append(doc)

    for entry in entries:
        for comment in entry.layout.comments_before:
            add(comment.text, blank=comment.blank_line_before)
        trailing = [_TRAILING_COMMENT_GAP + " ".join(comment.text for comment in entry.layout.comments_after)]
        add(
            [entry.doc, entry.separator, *(trailing if entry.layout.comments_after else [])],
            blank=entry.layout.blank_line_before,
        )
    for comment in end_comments:
        add(comment.text, blank=comment.blank_line_before)
    return lines


def _braced_lines(entries: Sequence[_Entry], end_comments: Sequence[ast.Comment]) -> _Doc:
    """`{`, the lines indented, `}`; always broken."""
    lines: Final = _lines(entries, end_comments)
    if not lines:
        return "{}"
    return _Group(["{", _Nest([_HARD, *_join(_HARD, lines)]), _HARD, "}"], broken=True)


def _braced_items(
    entries: Sequence[_Entry],
    end_comments: Sequence[ast.Comment],
    *,
    multiline: bool,
    trailing_comma: bool = True,
) -> _Doc:
    """`{ a, b }` on one line, or one item per line with a trailing `,` (always, with comments or if the source had
    the items on several lines)."""
    if not entries and not end_comments:
        return "{}"
    broken: Final = multiline or bool(end_comments) or any(_has_comments(entry.layout) for entry in entries)
    parts: Final[list[_Doc]] = []
    for index, entry in enumerate(entries):
        last = index == len(entries) - 1
        comma: _Doc = "," if not last else _IfBroken(",") if trailing_comma else ""
        for comment in entry.layout.comments_before:
            parts.extend(_blank_if_broken(comment.blank_line_before and bool(parts)))
            parts.extend([comment.text, _HARD])
        parts.extend(_blank_if_broken(entry.layout.blank_line_before and bool(parts)))
        parts.extend([entry.doc, comma])
        if entry.layout.comments_after:
            parts.append(_TRAILING_COMMENT_GAP + " ".join(comment.text for comment in entry.layout.comments_after))
        if not last:
            parts.append(_LINE)
    for comment in end_comments:
        if parts:
            parts.append(_HARD)
        parts.extend(_blank_if_broken(comment.blank_line_before and bool(parts)))
        parts.append(comment.text)
    return _Group(["{", _Nest([_LINE, *parts]), _LINE, "}"], broken=broken)


def _blank_if_broken(blank: bool) -> list[_Doc]:
    return [_IfBroken(_HARD)] if blank else []


def _bracketed(opening: str, items: Sequence[_Doc], closing: str) -> _Doc:
    """`(a, b)` on one line; else the items on one indented line; else one per line with a trailing `,`."""
    if not items:
        return opening + closing
    inner: Final = _Group([*_join([",", _LINE], items), _IfBroken(",")])
    return _Group([opening, _Nest([_SOFT, inner]), _SOFT, closing])


# Top level.


def _exported(exported: bool) -> str:
    return "export " if exported else ""


def _top_item(item: ast.TopItem) -> _Doc:
    match item:
        case ast.ImportDeclaration(library=library, alias=alias):
            return f"import {library.text}{'' if alias is None else f' as {alias.text}'};"
        case ast.FunctionDeclaration():
            return _function(item)
        case ast.RecordDeclaration(exported=exported, name=name, fields=fields, end_comments=end_comments):
            entries = [_Entry(field.layout, _field(field)) for field in fields]
            braced = _braced_items(entries, end_comments, multiline=item.multiline)
            return [f"{_exported(exported)}record {name.text} ", braced]
        case ast.EnumDeclaration(exported=exported, name=name, variants=variants, end_comments=end_comments):
            entries = [_Entry(variant.layout, _variant(variant)) for variant in variants]
            braced = _braced_items(entries, end_comments, multiline=item.multiline)
            return [f"{_exported(exported)}enum {name.text} ", braced]
        case ast.ConstDeclaration(exported=exported, name=name, type=type_, value=value):
            return [f"{_exported(exported)}const {name.text}: {_type(type_)} = ", _expression(value), ";"]
        case ast.StoreDeclaration(exported=exported, name=name, per_user=per_user, type=type_, initial_value=value):
            per: Final = "per User " if per_user else ""
            return [f"{_exported(exported)}store {name.text}: {per}{_type(type_)} = ", _expression(value), ";"]
        case ast.SignalDeclaration(exported=exported, name=name):
            return f"{_exported(exported)}signal {name.text};"


def _function(function: ast.FunctionDeclaration) -> _Doc:
    parameters: Final = _bracketed("(", [_parameter(parameter) for parameter in function.parameters], ")")
    return_type: Final = "" if function.return_type is None else f" ~> {_type(function.return_type)}"
    return [
        f"{_exported(function.exported)}function {function.name.text}",
        parameters,
        return_type,
        " ",
        _block(function.body, always_broken=True),
    ]


def print_type(type_: ast.ParameterType) -> str:
    """A written type as source text, including bounded parameter types (for the block editor's palette)."""
    match type_:
        case ast.BoundedType(base=base, low=low, high=high, inclusive=inclusive):
            return f"{base.text}({_bound(low)}{'..=' if inclusive else '..<'}{_bound(high)})"
        case _:
            return _type(type_)


def _parameter(parameter: ast.Parameter) -> str:
    mutable: Final = "mutable " if parameter.mutable else ""
    return f"{mutable}{parameter.name.text}: {print_type(parameter.type)}"


def _bound(bound: ast.BoundValue) -> str:
    match bound:
        case ast.NumberBound(value=value, text=text):
            if text is not None:
                return f"-{text}" if value < 0 else text
            return _float(value) if isinstance(value, float) else str(value)
        case ast.ConstantBound(name=name):
            return name.text


def _field(field: ast.FieldDeclaration) -> str:
    return f"{field.name.text}: {_type(field.type)}"


def _variant(variant: ast.VariantDeclaration) -> _Doc:
    if variant.fields is None:
        return variant.name.text
    return [variant.name.text, _bracketed("(", [_field(field) for field in variant.fields], ")")]


def _type(type_: ast.TypeExpression) -> str:
    match type_:
        case ast.OptionalType(inner=inner):
            return f"{_type(inner)}?"
        case ast.NamedType(library=library, name=name, arguments=arguments):
            prefix = "" if library is None else f"{library.text}."
            suffix = f"<{', '.join(_type(argument) for argument in arguments)}>" if arguments else ""
            return f"{prefix}{name.text}{suffix}"


# Statements and blocks.


def _block(block: ast.Block, *, always_broken: bool = False) -> _Doc:
    if not block.statements and block.value is None and not block.end_comments:
        return "{}"
    if not block.statements and block.value is not None and not always_broken:
        value = _statement_start(block.value)
        if not _has_comments(block.value_layout) and not block.end_comments and not _always_breaks(value):
            return _Group(["{", _Nest([_LINE, value]), _LINE, "}"])
    entries: Final = [
        _Entry(statement.layout, _statement(statement, last=index == len(block.statements) - 1 and block.value is None))
        for index, statement in enumerate(block.statements)
    ]
    if block.value is not None:
        entries.append(_Entry(block.value_layout, _statement_start(block.value)))
    return _braced_lines(entries, block.end_comments)


def _statement(statement: ast.Statement, *, last: bool) -> _Doc:  # noqa: PLR0911 (one case per statement)
    match statement:
        case ast.LetStatement(mutable=mutable, target=target, type=type_, value=value):
            annotation = "" if type_ is None else f": {_type(type_)}"
            return [f"let {'mutable ' if mutable else ''}{_pattern(target)}{annotation} = ", _expression(value), ";"]
        case ast.AssignStatement(place=place, operator=operator, value=value):
            return [_place(place), f" {operator} ", _expression(value), ";"]
        case ast.ExpressionStatement(expression=expression):
            return [_statement_start(expression), ";" if _needs_semicolon(expression, last=last) else ""]
        case ast.ForStatement(first=first, second=second, iterable=iterable, body=body):
            names = first.text if second is None else f"{first.text}, {second.text}"
            return [f"for {names} in ", _expression(iterable, no_record=True), " ", _block(body, always_broken=True)]
        case ast.WhileStatement(condition=condition, body=body):
            return ["while ", _expression(condition, no_record=True), " ", _block(body, always_broken=True)]
        case ast.BreakStatement():
            return "break;"
        case ast.ContinueStatement():
            return "continue;"
        case ast.ReturnStatement(value=value):
            return "return;" if value is None else ["return ", _expression(value), ";"]
        case ast.SpawnStatement(call=call):
            return ["spawn ", _expression(call), ";"]


def _needs_semicolon(expression: ast.Expression, *, last: bool) -> bool:
    """Calls end with `;`. A block-like statement needs one only as the last thing in a block, where it would otherwise
    be the block's value (an `if` without `else` is always a statement)."""
    if not _is_block_like(expression):
        return True
    return last and not (isinstance(expression, ast.IfExpression) and expression.else_branch is None)


def _place(place: ast.Place) -> _Doc:
    name: Final = place.name.text if place.library is None else f"{place.library.text}.{place.name.text}"
    return [name, *(["[", _expression(index), "]"] for index in place.indices)]


# Expressions.


@final
class _Level:
    """Binding levels of §3.8 (higher binds tighter)."""

    LAMBDA: Final = 0  # A lambda's body reaches as far as possible: as an operand, it needs parentheses.
    UNARY: Final = 8
    POSTFIX: Final = 9
    PRIMARY: Final = 10


_BINARY_LEVELS: Final = {
    ast.BinaryOperator.OR: 1,
    ast.BinaryOperator.AND: 2,
    ast.BinaryOperator.EQUAL: 3,
    ast.BinaryOperator.NOT_EQUAL: 3,
    ast.BinaryOperator.LESS: 3,
    ast.BinaryOperator.LESS_EQUAL: 3,
    ast.BinaryOperator.GREATER: 3,
    ast.BinaryOperator.GREATER_EQUAL: 3,
    ast.BinaryOperator.RANGE_EXCLUSIVE: 4,
    ast.BinaryOperator.RANGE_INCLUSIVE: 4,
    ast.BinaryOperator.COALESCE: 5,
    ast.BinaryOperator.ADD: 6,
    ast.BinaryOperator.SUBTRACT: 6,
    ast.BinaryOperator.MULTIPLY: 7,
    ast.BinaryOperator.DIVIDE: 7,
    ast.BinaryOperator.REMAINDER: 7,
}
_LEFT_ASSOCIATIVE: Final = frozenset({1, 2, 6, 7})
_RIGHT_ASSOCIATIVE: Final = frozenset({5})
_RANGES: Final = frozenset({ast.BinaryOperator.RANGE_EXCLUSIVE, ast.BinaryOperator.RANGE_INCLUSIVE})


def _level(expression: ast.Expression) -> int:
    match expression:
        case ast.BinaryExpression(operator=operator):
            return _BINARY_LEVELS[operator]
        case ast.UnaryExpression():
            return _Level.UNARY
        case ast.Lambda():
            return _Level.LAMBDA
        case ast.Call() | ast.FieldAccess() | ast.Index():
            return _Level.POSTFIX
        case _:
            return _Level.PRIMARY


def _is_block_like(expression: ast.Expression) -> bool:
    return isinstance(expression, ast.Block | ast.IfExpression | ast.MatchExpression)


def _parenthesized(doc: _Doc) -> _Doc:
    return ["(", doc, ")"]


def _statement_start(expression: ast.Expression) -> _Doc:
    """An expression at the start of a statement, a block's value or a match arm's body: a block-like expression at
    its very start would end the statement there (`match x { … }.f()`), so it gets parentheses."""
    return _expression(expression, wrap_leading_block_like=True)


def _expression(  # noqa: C901, PLR0911, PLR0912 (one case per expression)
    expression: ast.Expression, *, no_record: bool = False, wrap_leading_block_like: bool = False
) -> _Doc:
    """`no_record`: a record literal at the outermost level needs parentheses (conditions, §3.5).
    `wrap_leading_block_like`: see `_statement_start`; applies to the leftmost operand only."""
    if wrap_leading_block_like and _is_block_like(expression):
        wrap_leading_block_like = False  # The whole statement is block-like: that's fine.
    match expression:
        case ast.IntLiteral(value=value, text=text):
            return str(value) if text is None else text
        case ast.FloatLiteral(value=value, text=text):
            return _float(value) if text is None else text
        case ast.DurationLiteral(value=value, text=text):
            return f"{value.amount}{value.unit}" if text is None else text
        case ast.BoolLiteral(value=value):
            return "true" if value else "false"
        case ast.NoneLiteral():
            return "none"
        case ast.StringLiteral(parts=parts, raw=raw):
            return _string(parts, raw=raw)
        case ast.NameReference(name=name):
            return name.text
        case ast.FieldAccess(target=target, field=field, optional=optional):
            return [_postfix_target(target, no_record, wrap_leading_block_like), "?." if optional else ".", field.text]
        case ast.Index(target=target, index=index):
            return [_postfix_target(target, no_record, wrap_leading_block_like), "[", _expression(index), "]"]
        case ast.Call(callee=callee, arguments=arguments):
            return [
                _postfix_target(callee, no_record, wrap_leading_block_like),
                _bracketed("(", [_expression(argument) for argument in arguments], ")"),
            ]
        case ast.Block():
            return _block(expression)
        case ast.IfExpression():
            return _if(expression)
        case ast.MatchExpression():
            return _match(expression)
        case ast.UnaryExpression(operator=operator, operand=operand):
            nested_negation = operator is ast.UnaryOperator.NEGATE and isinstance(operand, ast.UnaryExpression)
            operand_doc = _expression(operand, no_record=no_record)
            if _level(operand) < _Level.UNARY or nested_negation:
                operand_doc = _parenthesized(_expression(operand))
            return ["-" if operator is ast.UnaryOperator.NEGATE else "not ", operand_doc]
        case ast.BinaryExpression():
            return _binary(expression, no_record=no_record, wrap_leading_block_like=wrap_leading_block_like)
        case ast.VariantReference(library=library, enum=enum, variant=variant):
            return f"{_qualified(library, enum)}::{variant.text}"
        case ast.ListLiteral(elements=elements):
            return _bracketed("[", [_expression(element) for element in elements], "]")
        case ast.MapLiteral(entries=entries):
            if not entries:
                return "[:]"
            return _bracketed("[", [[_expression(e.key), ": ", _expression(e.value)] for e in entries], "]")
        case ast.RecordLiteral():
            record = _record_literal(expression)
            return _parenthesized(record) if no_record else record
        case ast.Lambda(parameters=parameters, body=body):
            return [
                f"|{', '.join(parameter.text for parameter in parameters)}| ",
                _expression(body, no_record=no_record),
            ]
        case ast.Cast(kind=kind, type=type_, argument=argument):
            return [f"{kind}<{_type(type_)}>(", _expression(argument), ")"]


def _postfix_target(target: ast.Expression, no_record: bool, wrap_leading_block_like: bool) -> _Doc:
    if _level(target) < _Level.POSTFIX or (wrap_leading_block_like and _is_block_like(target)):
        return _parenthesized(_expression(target))
    return _expression(target, no_record=no_record, wrap_leading_block_like=wrap_leading_block_like)


def _binary(expression: ast.BinaryExpression, *, no_record: bool, wrap_leading_block_like: bool) -> _Doc:
    level: Final = _BINARY_LEVELS[expression.operator]
    left: Final = expression.left
    right: Final = expression.right
    left_parentheses: Final = _level(left) < level or (_level(left) == level and level not in _LEFT_ASSOCIATIVE)
    right_parentheses: Final = _level(right) < level or (_level(right) == level and level not in _RIGHT_ASSOCIATIVE)
    if left_parentheses or (wrap_leading_block_like and _is_block_like(left)):
        left_doc: _Doc = _parenthesized(_expression(left))
    else:
        left_doc = _expression(left, no_record=no_record, wrap_leading_block_like=wrap_leading_block_like)
    right_doc: Final = (
        _parenthesized(_expression(right)) if right_parentheses else _expression(right, no_record=no_record)
    )
    operator: Final = str(expression.operator) if expression.operator in _RANGES else f" {expression.operator} "
    return [left_doc, operator, right_doc]


def _qualified(library: Optional[ast.Name], name: ast.Name) -> str:
    return name.text if library is None else f"{library.text}.{name.text}"


def _record_literal(record: ast.RecordLiteral) -> _Doc:
    items: Final[list[_Entry]] = [
        _Entry(
            ast.NO_LAYOUT, field.name.text if field.shorthand else [f"{field.name.text}: ", _expression(field.value)]
        )
        for field in record.fields
    ]
    if record.base is not None:
        items.append(_Entry(ast.NO_LAYOUT, ["..", _expression(record.base)]))
    return [
        f"{_qualified(record.library, record.name)} ",
        _braced_items(items, (), multiline=record.multiline, trailing_comma=record.base is None),
    ]


def _if(expression: ast.IfExpression) -> _Doc:
    condition: _Doc
    match expression.condition:
        case ast.LetCondition(pattern=pattern, value=value):
            condition = [f"let {_pattern(pattern)} = ", _expression(value, no_record=True)]
        case _:
            condition = _expression(expression.condition, no_record=True)
    parts: Final[list[_Doc]] = ["if ", condition, " ", _block(expression.then_block)]
    match expression.else_branch:
        case None:
            pass
        case ast.IfExpression() as else_if:
            parts.extend([" else ", _if(else_if)])
        case ast.Block() as else_block:
            parts.extend([" else ", _block(else_block)])
    return parts


def _match(expression: ast.MatchExpression) -> _Doc:
    entries: Final = [_arm(arm) for arm in expression.arms]
    return [
        "match ",
        _expression(expression.scrutinee, no_record=True),
        " ",
        _braced_lines(entries, expression.end_comments),
    ]


def _arm(arm: ast.MatchArm) -> _Entry:
    body: Final = arm.body
    block_like: Final = _is_block_like(body) and not (isinstance(body, ast.IfExpression) and not _has_final_else(body))
    if block_like:
        body_doc: _Doc = _expression(body)
    elif _starts_with_block_like_before_minus(body):
        # `if c { a } else { b } - 1`: in an arm, `-` after a block-like body starts the next arm's pattern.
        body_doc = _statement_start(body)
    else:
        body_doc = _expression(body)
    return _Entry(arm.layout, [_pattern(arm.pattern), " => ", body_doc], "" if block_like else ",")


def _starts_with_block_like_before_minus(expression: ast.Expression) -> bool:
    """Whether the leftmost operand of `expression` is block-like and directly followed by a binary `-`."""
    current = expression
    while True:
        match current:
            case ast.BinaryExpression(left=left, operator=operator):
                if _is_block_like(left):
                    return operator is ast.BinaryOperator.SUBTRACT
                current = left
            case ast.Call(callee=target) | ast.FieldAccess(target=target) | ast.Index(target=target):
                current = target
            case _:
                return False


def _has_final_else(expression: ast.IfExpression) -> bool:
    branch: Final = expression.else_branch
    if branch is None:
        return False
    return isinstance(branch, ast.Block) or _has_final_else(branch)


# Literals.


def _float(value: float) -> str:
    """A float literal: digits, `.`, digits; no exponent (the language has none, §2.6)."""
    text = repr(value)
    if "e" in text or "E" in text:
        text = format(Decimal(text), "f")
    if "." not in text:
        text += ".0"
    return text


_ESCAPES: Final = {
    "\\": "\\\\",
    '"': '\\"',
    "\n": "\\n",
    "\t": "\\t",
    "\r": "\\r",
    "\0": "\\0",
    "{": "{{",
    "}": "}}",
}


def escape_text(text: str) -> str:
    """`text` as the inside of a normal string literal: escapes for `\\`, `"`, control characters and braces."""
    result: Final[list[str]] = []
    for char in text:
        escaped = _ESCAPES.get(char)
        if escaped is not None:
            result.append(escaped)
        elif ord(char) < 0x20 or ord(char) == 0x7F:  # noqa: PLR2004 (control characters)
            result.append(f"\\u{{{ord(char):X}}}")
        else:
            result.append(char)
    return "".join(result)


def _string(parts: Sequence["str | ast.Interpolation"], *, raw: bool) -> _Doc:
    if raw:
        return f"'{''.join(part for part in parts if isinstance(part, str))}'"
    docs: Final[list[_Doc]] = ['"']
    for part in parts:
        if isinstance(part, str):
            docs.append(escape_text(part))
            continue
        inner = _Flat(_expression(part.expression))
        # `{{` would be a literal brace: an interpolated block needs a space after the `{`.
        padding = " " if _leftmost(part.expression) is not None else ""
        docs.extend(["{", padding, inner, ":?" if part.debug else "", padding, "}"])
    docs.append('"')
    return docs


def _leftmost(expression: ast.Expression) -> Optional[ast.Block]:
    """The block that `expression` starts with, if it starts with `{`."""
    current = expression
    while True:
        match current:
            case ast.Block():
                return current
            case ast.BinaryExpression(left=target) | ast.Call(callee=target) | ast.FieldAccess(target=target):
                current = target
            case ast.Index(target=target):
                current = target
            case _:
                return None


# Patterns.


def _pattern(pattern: ast.Pattern) -> str:
    match pattern:
        case ast.WildcardPattern():
            return "_"
        case ast.BindingPattern(name=name):
            return name.text
        case ast.VariantPattern(library=library, enum=enum, variant=variant, arguments=arguments):
            head = f"{_qualified(library, enum)}::{variant.text}"
            if arguments is None:
                return head
            return f"{head}({', '.join(_pattern(argument) for argument in arguments)})"
        case ast.IntPattern(value=value, text=text):
            return _signed(value, text)
        case ast.StringPattern(value=value, raw=raw):
            return f"'{value}'" if raw else f'"{escape_text(value)}"'
        case ast.BoolPattern(value=value):
            return "true" if value else "false"
        case ast.RangePattern(low=low, high=high, inclusive=inclusive, low_text=low_text, high_text=high_text):
            return f"{_signed(low, low_text)}{'..=' if inclusive else '..<'}{_signed(high, high_text)}"
        case ast.AlternativePattern(alternatives=alternatives):
            return " | ".join(_pattern(alternative) for alternative in alternatives)


def _signed(value: int, text: Optional[str]) -> str:
    """An Int in a pattern: as written (`text` holds the digits without the sign) if known."""
    if text is None:
        return str(value)
    return f"-{text}" if value < 0 else text
