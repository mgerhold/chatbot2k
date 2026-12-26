"""The syntax tree of the scripting language (spec §3, "Grammar").

Every node is an immutable dataclass with the `span` of the source it was parsed from. The tree keeps the source's
structure (e.g. `x += 1` stays a compound assignment); names are kept with their spans as `Name`, so later phases can
point at them. Naming rules, types and scopes aren't checked here: that's the checker's job.

Expressions and patterns: this module holds the forms the parser understands so far (see `parser.py`); the remaining
forms of §3.5 and §3.6 are added together with their parsing.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Optional
from typing import final

from chatbot2k.scripting.lexer import DurationValue
from chatbot2k.scripting.source import Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class Name:
    """An identifier as written: a variable, function, type, variant, field, library, … name."""

    text: str
    span: Span


# Types (§3.3).


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class NamedType:
    """`Int`, `List<Int>`, `Map<String, Int>`, `lib.Entry`."""

    library: Optional[Name]  # `lib` in `lib.Entry`.
    name: Name
    arguments: tuple["TypeExpression", ...]
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class OptionalType:
    """`T?`. Nested (`T??`, `(T?)?`) only as written; the checker refuses it."""

    inner: "TypeExpression"
    span: Span


type TypeExpression = NamedType | OptionalType


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class NumberBound:
    """A number as a bound of a bounded type; `value` includes a leading `-`."""

    value: int | float
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class ConstantBound:
    """A constant as a bound of a bounded type: `Int(1..=MAX_AMOUNT)`."""

    name: Name
    span: Span


type BoundValue = NumberBound | ConstantBound


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class BoundedType:
    """`Int(1..=100)`, `Float(0.0..<1.0)`: a parameter type with a range (§5.4; only in `main`, checked later)."""

    base: Name  # `Int` or `Float`.
    low: BoundValue
    high: BoundValue
    inclusive: bool  # `..=` (True) or `..<` (False).
    span: Span


type ParameterType = TypeExpression | BoundedType


# Expressions (§3.5).


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class IntLiteral:
    value: int
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class FloatLiteral:
    value: float
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class DurationLiteral:
    value: DurationValue
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class BoolLiteral:
    value: bool
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class NoneLiteral:
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class Interpolation:
    """`{expression}` or `{expression:?}` inside a normal string."""

    expression: "Expression"
    debug: bool  # The debug form `{x:?}`.
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class StringLiteral:
    """A normal (`"…"`, `raw=False`) or raw (`'…'`, `raw=True`) string.

    `parts` holds the text (escapes and `{{`/`}}` resolved) and the interpolations in source order; a raw string has at
    most one text part, an empty string none.
    """

    parts: tuple["str | Interpolation", ...]
    raw: bool
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class NameReference:
    """A bare name in an expression: a variable, parameter, store, constant, function, library alias or namespace."""

    name: Name
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class FieldAccess:
    """`target.field` or, with `optional`, `target?.field`. Also library and namespace items (`chat.send`)."""

    target: "Expression"
    field: Name
    optional: bool
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class Index:
    """`target[index]`."""

    target: "Expression"
    index: "Expression"
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class Call:
    """`callee(arguments)`; methods and namespace functions are calls of a `FieldAccess`."""

    callee: "Expression"
    arguments: tuple["Expression", ...]
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class Block:
    """`{ statements… [value] }`: `value` is the trailing expression without `;`, the block's value."""

    statements: tuple["Statement", ...]
    value: Optional["Expression"]
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class IfExpression:
    """`if condition { … } [else { … } | else if …]`."""

    condition: "Expression"
    then_block: Block
    else_branch: Optional["Block | IfExpression"]
    span: Span


type Expression = (
    IntLiteral
    | FloatLiteral
    | DurationLiteral
    | BoolLiteral
    | NoneLiteral
    | StringLiteral
    | NameReference
    | FieldAccess
    | Index
    | Call
    | Block
    | IfExpression
)

# Expressions that may be statements without `;` (§3.4 `block_like_expr`).
type BlockLikeExpression = Block | IfExpression


# Patterns (§3.6).


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class WildcardPattern:
    """`_`."""

    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class BindingPattern:
    """A bare name: binds the matched value."""

    name: Name
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class VariantPattern:
    """`Enum::Variant`, `lib.Enum::Variant`, `Enum::Variant(p, …)`.

    `arguments` is `None` without parentheses; `Enum::Variant()` is a syntax error, so it's never empty.
    """

    library: Optional[Name]
    enum: Name
    variant: Name
    arguments: Optional[tuple["Pattern", ...]]
    span: Span


type Pattern = WildcardPattern | BindingPattern | VariantPattern


# Statements (§3.4).


@final
class AssignOperator(StrEnum):
    ASSIGN = "="
    ADD = "+="
    SUBTRACT = "-="
    MULTIPLY = "*="
    DIVIDE = "/="
    REMAINDER = "%="


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class Place:
    """The target of an assignment: `x`, `x[i][j]`, `points[user]`, `lib.s`, `lib.s[k]`.

    `name` is the variable or store; with `library`, it's the store `library.name` of an imported library.
    """

    library: Optional[Name]
    name: Name
    indices: tuple[Expression, ...]
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class LetStatement:
    """`let [mutable] target [: type] = value;`. `mutable` only with a `BindingPattern` target."""

    mutable: bool
    target: Pattern
    type: Optional[TypeExpression]
    value: Expression
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class AssignStatement:
    place: Place
    operator: AssignOperator
    value: Expression
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class ExpressionStatement:
    """A call or a block-like expression used as a statement; `semicolon` tells whether a `;` follows."""

    expression: Expression
    semicolon: bool
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class ForStatement:
    """`for item in iterable { … }` or, over a map, `for key, value in map { … }` (`second` is `value`)."""

    first: Name
    second: Optional[Name]
    iterable: Expression
    body: Block
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class WhileStatement:
    condition: Expression
    body: Block
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class BreakStatement:
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class ContinueStatement:
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class ReturnStatement:
    value: Optional[Expression]
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class SpawnStatement:
    """`spawn call;`."""

    call: Call
    span: Span


type Statement = (
    LetStatement
    | AssignStatement
    | ExpressionStatement
    | ForStatement
    | WhileStatement
    | BreakStatement
    | ContinueStatement
    | ReturnStatement
    | SpawnStatement
)


# Top level (§3.2).


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class ImportDeclaration:
    """`import library [as alias];`."""

    library: Name
    alias: Optional[Name]
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class Parameter:
    mutable: bool
    name: Name
    type: ParameterType
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class FunctionDeclaration:
    exported: bool
    name: Name
    parameters: tuple[Parameter, ...]
    return_type: Optional[TypeExpression]
    body: Block
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class FieldDeclaration:
    """A field of a record or of an enum variant: `name: Type`."""

    name: Name
    type: TypeExpression
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class RecordDeclaration:
    exported: bool
    name: Name
    fields: tuple[FieldDeclaration, ...]
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class VariantDeclaration:
    """`Name` or `Name(field: Type, …)`; `fields` is `None` without parentheses and never empty with them."""

    name: Name
    fields: Optional[tuple[FieldDeclaration, ...]]
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class EnumDeclaration:
    exported: bool
    name: Name
    variants: tuple[VariantDeclaration, ...]  # At least one.
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class ConstDeclaration:
    exported: bool
    name: Name
    type: TypeExpression
    value: Expression
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class StoreDeclaration:
    """`store name: [per User] Type = initial;`; `per_user` for `per User` (one value per user, §5.6)."""

    exported: bool
    name: Name
    per_user: bool
    type: TypeExpression
    initial_value: Expression
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class SignalDeclaration:
    exported: bool
    name: Name
    span: Span


type Declaration = (
    FunctionDeclaration | RecordDeclaration | EnumDeclaration | ConstDeclaration | StoreDeclaration | SignalDeclaration
)

type TopItem = ImportDeclaration | Declaration


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class Script:
    """A whole script: its top-level items in source order."""

    items: tuple[TopItem, ...]
    span: Span
