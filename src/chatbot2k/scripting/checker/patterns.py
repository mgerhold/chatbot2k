"""Exhaustiveness and reachability of patterns (spec §3.6, §4.9).

- A `match` must be exhaustive. The checker knows the variants of enums (the script's, libraries', built-in ones,
  `Option` and the `Trigger` enum) and of `Bool`; `Int` and `String` literals and `Int` ranges take part, but those
  types (and every other one) are open, so they need a final `_` or binding arm. The generated `Role` enum (#505) is
  non-exhaustive: roles can be added at any time, so a `match` on it needs a final `_` arm too.
- An arm that can never match because earlier arms cover it is an error ("unreachable pattern"); so is an alternative
  of `A | B` that earlier arms or alternatives cover. There are no guards, so every arm counts fully.
- `let` with a variant pattern is only allowed if the pattern is irrefutable.

The algorithm is the usefulness check of pattern matrices (Maranget, "Warnings for pattern matching"): a pattern is
useful after some rows if a value exists that it matches and none of the rows does; a `match` is exhaustive if `_` is
useless after all its arms. `Int` patterns are intervals, split at each other's bounds.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting import ast
from chatbot2k.scripting.checker.declarations import DeclarationCheck
from chatbot2k.scripting.checker.expressions import ExpressionCheck
from chatbot2k.scripting.checker.types import BOOL
from chatbot2k.scripting.checker.types import INT
from chatbot2k.scripting.checker.types import STRING
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.checker.types import OptionType
from chatbot2k.scripting.checker.types import Type
from chatbot2k.scripting.checker.types import describe
from chatbot2k.scripting.checker.walk import descendants
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.diagnostics import DiagnosticCode

C: Final = DiagnosticCode


# Patterns, normalized against the matched type.


@final
@dataclass(frozen=True, slots=True)
class _Wild:
    pass


@final
@dataclass(frozen=True, slots=True)
class _Constructor:
    """A variant of an enum or `Option`, or a `Bool` value (`"true"`, `"false"`)."""

    name: str
    arguments: tuple["_Pattern", ...]


@final
@dataclass(frozen=True, slots=True)
class _Ints:
    """The integers `low <= n < high` (empty if `high <= low`)."""

    low: int
    high: int


@final
@dataclass(frozen=True, slots=True)
class _Text:
    value: str


@final
@dataclass(frozen=True, slots=True)
class _Or:
    alternatives: tuple["_Pattern", ...]


type _Pattern = _Wild | _Constructor | _Ints | _Text | _Or

_WILD: Final = _Wild()


@final
class _Mismatch(Exception):  # noqa: N818 (control flow, not an error)
    """A pattern doesn't fit the type; the expression checker has reported it, so the match isn't checked."""


@final
@dataclass(frozen=True, slots=True)
class _Signature:
    """The constructors of a closed type: name, how to write it, and the types of its data."""

    constructors: tuple[tuple[str, str, tuple[Type, ...]], ...]


def _signature(type_: Optional[Type]) -> Optional[_Signature]:
    """The constructors of an enum, `Option` or `Bool`; `None` for open types (`Int`, `String`, records, …)."""
    if isinstance(type_, OptionType):
        return _Signature((("Some", "Option::Some", (type_.inner,)), ("None", "Option::None", ())))
    if type_ == BOOL:
        return _Signature((("true", "true", ()), ("false", "false", ())))
    if isinstance(type_, EnumType):
        prefix: Final = describe(type_)
        variants: Final = tuple(
            (
                variant.name,
                f"{prefix}::{variant.name}",
                tuple(field.type for field in variant.fields or ()),
            )
            for variant in type_.variants
        )
        # A non-exhaustive enum (`Role`) has a constructor no pattern can name: the variants added later.
        return _Signature(variants if type_.exhaustive else (*variants, _LATER))
    return None


# The variants a non-exhaustive enum gets later; only `_` (or a binding) matches them.
_LATER: Final = ("", "_", ())


def _normalize(pattern: ast.Pattern, type_: Optional[Type]) -> _Pattern:  # noqa: PLR0911
    match pattern:
        case ast.WildcardPattern() | ast.BindingPattern():
            return _WILD
        case ast.IntPattern(value=value) if type_ == INT:
            return _Ints(value, value + 1)
        case ast.RangePattern(low=low, high=high, inclusive=inclusive) if type_ == INT:
            return _Ints(low, high + 1 if inclusive else high)
        case ast.StringPattern(value=value) if type_ == STRING:
            return _Text(value)
        case ast.BoolPattern(value=value) if type_ == BOOL:
            return _Constructor("true" if value else "false", ())
        case ast.AlternativePattern(alternatives=alternatives):
            return _Or(tuple(_normalize(alternative, type_) for alternative in alternatives))
        case ast.VariantPattern(variant=variant, arguments=arguments):
            signature = _signature(type_)
            found = (
                None
                if signature is None or pattern.enum.text != (type_.name if isinstance(type_, EnumType) else "Option")
                else next((c for c in signature.constructors if c[0] == variant.text), None)
            )
            if found is None or len(arguments or ()) != len(found[2]):
                raise _Mismatch
            return _Constructor(
                variant.text,
                tuple(_normalize(argument, field) for argument, field in zip(arguments or (), found[2], strict=True)),
            )
        case _:
            raise _Mismatch


# The usefulness check.

type _Row = tuple[_Pattern, ...]


def _expand(rows: Sequence[_Row]) -> list[_Row]:
    """The rows with alternatives in their first column split into one row each."""
    expanded: Final[list[_Row]] = []
    for row in rows:
        if isinstance(row[0], _Or):
            expanded.extend(_expand([(alternative, *row[1:]) for alternative in row[0].alternatives]))
        else:
            expanded.append(row)
    return expanded


def _specialize(rows: Sequence[_Row], name: str, arity: int) -> list[_Row]:
    """The rows that match constructor `name`, with its data as new leading columns."""
    result: Final[list[_Row]] = []
    for row in rows:
        head = row[0]
        if isinstance(head, _Wild):
            result.append((*(_WILD,) * arity, *row[1:]))
        elif isinstance(head, _Constructor) and head.name == name:
            result.append((*head.arguments, *row[1:]))
    return result


def _default(rows: Sequence[_Row]) -> list[_Row]:
    return [row[1:] for row in rows if isinstance(row[0], _Wild)]


def _segments(ints: _Ints, rows: Sequence[_Row]) -> list[_Ints]:
    """`ints` split at the bounds of the rows' intervals, so each piece is either inside or outside each of them."""
    if ints.high <= ints.low:
        return []
    points: Final = {ints.low, ints.high}
    for row in rows:
        head = row[0]
        if isinstance(head, _Ints):
            points.update(p for p in (head.low, head.high) if ints.low < p < ints.high)
    ordered: Final = sorted(points)
    return [_Ints(low, high) for low, high in zip(ordered, ordered[1:], strict=False) if low < high]


def _inside(piece: _Ints, rows: Sequence[_Row]) -> list[_Row]:
    return [
        row[1:]
        for row in rows
        if isinstance(row[0], _Wild) or isinstance(row[0], _Ints) and row[0].low <= piece.low < row[0].high
    ]


def _useful(rows: Sequence[_Row], vector: _Row, types: Sequence[Optional[Type]]) -> bool:
    """Whether some value matches `vector` but none of `rows`."""
    if not vector:
        return not rows
    head: Final = vector[0]
    if isinstance(head, _Or):
        return any(_useful(rows, (alternative, *vector[1:]), types) for alternative in head.alternatives)
    rows_: Final = _expand(rows)
    rest: Final = vector[1:]
    match head:
        case _Constructor(name=name, arguments=arguments):
            fields = _fields(types[0], name)
            return _useful(_specialize(rows_, name, len(arguments)), (*arguments, *rest), [*fields, *types[1:]])
        case _Ints():
            return any(_useful(_inside(piece, rows_), rest, types[1:]) for piece in _segments(head, rows_))
        case _Text():
            matching = [row[1:] for row in rows_ if isinstance(row[0], _Wild) or row[0] == head]
            return _useful(matching, rest, types[1:])
        case _Wild():
            signature = _signature(types[0])
            used = {row[0].name for row in rows_ if isinstance(row[0], _Constructor)}
            if signature is not None and all(c[0] in used for c in signature.constructors):
                return any(
                    _useful(_specialize(rows_, c[0], len(c[2])), (*(_WILD,) * len(c[2]), *rest), [*c[2], *types[1:]])
                    for c in signature.constructors
                )
            return _useful(_default(rows_), rest, types[1:])


def _fields(type_: Optional[Type], name: str) -> tuple[Type, ...]:
    signature: Final = _signature(type_)
    found: Final = None if signature is None else next((c for c in signature.constructors if c[0] == name), None)
    return () if found is None else found[2]


def _missing(rows: Sequence[_Row], types: Sequence[Optional[Type]]) -> Optional[list[str]]:
    """A value (written as patterns, one per column) that none of `rows` matches; `None` if they cover everything."""
    if not types:
        return None if rows else []
    rows_: Final = _expand(rows)
    signature: Final = _signature(types[0])
    if signature is not None:
        for name, written, fields in signature.constructors:
            found = _missing(_specialize(rows_, name, len(fields)), [*fields, *types[1:]])
            if found is not None:
                data = found[: len(fields)]
                head = f"{written}({', '.join(data)})" if fields else written
                return [head, *found[len(fields) :]]
        return None
    found_: Final = _missing(_default(rows_), types[1:])
    return None if found_ is None else ["_", *found_]


# The phase.


def check_patterns(
    script: ast.Script, declarations: DeclarationCheck, expressions: ExpressionCheck
) -> list[Diagnostic]:
    """Exhaustiveness and unreachable arms of every `match`, and irrefutable `let` patterns."""
    diagnostics: Final[list[Diagnostic]] = []
    for node in descendants(script):
        if isinstance(node, ast.MatchExpression):
            _match(node, expressions.types.get(node.scrutinee), diagnostics)
        elif isinstance(node, ast.LetStatement) and isinstance(node.target, ast.VariantPattern):
            annotated = None if node.type is None else declarations.annotations.get(node.type)
            _let(node.target, annotated or expressions.types.get(node.value), diagnostics)
    return diagnostics


def _match(match: ast.MatchExpression, type_: Optional[Type], diagnostics: list[Diagnostic]) -> None:
    if type_ is None:
        return
    try:
        arms: Final = [_normalize(arm.pattern, type_) for arm in match.arms]
    except _Mismatch:
        return
    types: Final = [type_]
    rows: Final[list[_Row]] = []
    for arm, pattern in zip(match.arms, arms, strict=True):
        if not _useful(rows, (pattern,), types):
            diagnostics.append(
                Diagnostic.at(
                    C.UNREACHABLE_PATTERN,
                    "unreachable pattern: the arms before it already match every value it matches",
                    arm.pattern.span,
                )
            )
        elif isinstance(pattern, _Or) and isinstance(arm.pattern, ast.AlternativePattern):
            earlier = list(rows)
            for alternative, written in zip(pattern.alternatives, arm.pattern.alternatives, strict=True):
                if not _useful(earlier, (alternative,), types):
                    diagnostics.append(
                        Diagnostic.at(
                            C.UNREACHABLE_PATTERN,
                            "unreachable pattern: the arms and alternatives before it already match every value "
                            + "it matches",
                            written.span,
                        )
                    )
                earlier.append((alternative,))
        rows.append((pattern,))
    missing: Final = _missing(rows, types)
    if missing is not None:
        open_ = missing[0] == "_"
        diagnostics.append(
            Diagnostic.at(
                C.NON_EXHAUSTIVE_MATCH,
                f"this `match` doesn't cover every `{describe(type_)}`: "
                + (
                    "add a final `_` arm (roles can be added at any time, so the variants of `Role` are never "
                    + "complete)"
                    if open_ and isinstance(type_, EnumType) and not type_.exhaustive
                    else "add a final `_` or binding arm"
                    if open_
                    else f"`{missing[0]}` is missing (add an arm for it, or a final `_` arm)"
                ),
                match.span._replace(end_offset=match.scrutinee.span.end_offset, end=match.scrutinee.span.end),
            )
        )


def _let(pattern: ast.VariantPattern, type_: Optional[Type], diagnostics: list[Diagnostic]) -> None:
    if type_ is None:
        return
    try:
        normalized: Final = _normalize(pattern, type_)
    except _Mismatch:
        return
    missing: Final = _missing([(normalized,)], [type_])
    if missing is not None:
        diagnostics.append(
            Diagnostic.at(
                C.REFUTABLE_LET,
                f"`let` needs a pattern that always matches, but `{missing[0]}` doesn't match it: "
                + "use `match` or `if let`",
                pattern.span,
            )
        )


def missing_constructors(match: ast.MatchExpression, type_: Optional[Type]) -> list[tuple[str, int]]:
    """The variants (or `Bool` values) of the matched type that the arms don't cover completely, with their number of
    fields, in declaration order (the block editor's "add missing arms", §8.2). Empty for open types and for arms that
    don't fit the type."""
    signature: Final = _signature(type_)
    if signature is None:
        return []
    try:
        rows: Final[list[_Row]] = [(_normalize(arm.pattern, type_),) for arm in match.arms]
    except _Mismatch:
        return []
    return [
        (name, len(fields))
        for name, _, fields in signature.constructors
        if name and _useful(rows, (_Constructor(name, (_WILD,) * len(fields)),), [type_])
    ]
