"""The syntax tree of the scripting language (spec §3, "Grammar").

Every node is an immutable dataclass with the `span` of the source it was parsed from. The tree keeps the source's
structure (e.g. `x += 1` stays a compound assignment); names are kept with their spans as `Name`, so later phases can
point at them. Naming rules, types and scopes aren't checked here: that's the checker's job.

Parentheses aren't kept: `(a + b) * c` is a `BinaryExpression` whose left operand is the sum. The printer adds the
parentheses that precedence (§3.8) needs.

Comments are kept (§2.2): declarations, statements, match arms, record fields, enum variants and a block's trailing
value carry a `Layout` with the comments before them, the comments after them on the same line and whether an empty
line precedes them. Comments before a closing `}` (or the end of the script) are the `end_comments` of the enclosing
node. Comments elsewhere inside an expression move to the enclosing statement's `comments_before`.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Final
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


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class Comment:
    """A comment as written, delimiters included: `// …` (without the line break) or `/* … */`."""

    text: str
    blank_line_before: bool  # An empty line separates it from what precedes it.
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class Layout:
    """The comments and empty lines around a declaration, statement, match arm, field, variant or block value."""

    comments_before: tuple[Comment, ...] = ()  # Each on its own line(s) before the node.
    blank_line_before: bool = False  # An empty line right before the node (after `comments_before`).
    comments_after: tuple[Comment, ...] = ()  # After the node, starting on its last line.


NO_LAYOUT: Final = Layout()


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
    text: Optional[str] = None  # As written (without the sign), for the printer; `None` in built trees.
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
    text: Optional[str] = None  # As written (`1_000`), for the printer; `None` in built trees.
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class FloatLiteral:
    value: float
    text: Optional[str] = None  # As written (`1_000.5`), for the printer; `None` in built trees.
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class DurationLiteral:
    value: DurationValue
    text: Optional[str] = None  # As written (`1_500ms`), for the printer; `None` in built trees.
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
    value_layout: Layout = NO_LAYOUT  # The comments around `value`.
    end_comments: tuple[Comment, ...] = ()  # Before the closing `}`.
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class LetCondition:
    """The condition of `if let pattern = value { … }`."""

    pattern: "Pattern"
    value: "Expression"
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class IfExpression:
    """`if condition { … } [else { … } | else if …]`; with a `LetCondition`, an `if let`."""

    condition: "Expression | LetCondition"
    then_block: Block
    else_branch: Optional["Block | IfExpression"]
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class MatchArm:
    """`pattern => body`; a block body is a `Block`."""

    pattern: "Pattern"
    body: "Expression"
    layout: Layout = NO_LAYOUT
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class MatchExpression:
    """`match scrutinee { arms }`, at least one arm (no guards, §3.6)."""

    scrutinee: "Expression"
    arms: tuple[MatchArm, ...]
    end_comments: tuple[Comment, ...] = ()  # Before the closing `}` (or the end of the script).
    span: Span


@final
class UnaryOperator(StrEnum):
    NEGATE = "-"
    NOT = "not"


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class UnaryExpression:
    """`-operand` or `not operand`."""

    operator: UnaryOperator
    operand: "Expression"
    span: Span


@final
class BinaryOperator(StrEnum):
    """The binary operators of §3.8, loosest first (the ranges `..<` and `..=` included)."""

    OR = "or"
    AND = "and"
    EQUAL = "=="
    NOT_EQUAL = "!="
    LESS = "<"
    LESS_EQUAL = "<="
    GREATER = ">"
    GREATER_EQUAL = ">="
    RANGE_EXCLUSIVE = "..<"
    RANGE_INCLUSIVE = "..="
    COALESCE = "??"
    ADD = "+"
    SUBTRACT = "-"
    MULTIPLY = "*"
    DIVIDE = "/"
    REMAINDER = "%"


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class BinaryExpression:
    """`left operator right`, including ranges (`0..<n`)."""

    left: "Expression"
    operator: BinaryOperator
    right: "Expression"
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class VariantReference:
    """`Enum::Variant` or `lib.Enum::Variant` (also `Option::Some`); a variant with data is the callee of a `Call`."""

    library: Optional[Name]
    enum: Name
    variant: Name
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class ListLiteral:
    """`[a, b]`, `[]`."""

    elements: tuple["Expression", ...]
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class MapEntry:
    key: "Expression"
    value: "Expression"
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class MapLiteral:
    """`[k: v, …]`, `[:]`."""

    entries: tuple[MapEntry, ...]
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class FieldInitializer:
    """`name: value` in a record literal; with `shorthand`, `name` alone (`value` is then a `NameReference` to it)."""

    name: Name
    value: "Expression"
    shorthand: bool
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class RecordLiteral:
    """`Name { field: value, …, ..base }` or `lib.Name { … }`; `base` is the update source after `..`."""

    library: Optional[Name]
    name: Name
    fields: tuple[FieldInitializer, ...]
    base: Optional["Expression"]
    multiline: bool = False  # Written over several lines: the printer keeps one item per line.
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class Lambda:
    """`|a, b| body` (only as an argument of built-ins; checked later). A block body is a `Block`."""

    parameters: tuple[Name, ...]
    body: "Expression"
    span: Span


@final
class CastKind(StrEnum):
    AS = "as"
    PARSE = "parse"


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class Cast:
    """`as<T>(argument)` or `parse<T>(argument)`."""

    kind: CastKind
    type: TypeExpression
    argument: "Expression"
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
    | MatchExpression
    | UnaryExpression
    | BinaryExpression
    | VariantReference
    | ListLiteral
    | MapLiteral
    | RecordLiteral
    | Lambda
    | Cast
)

# Expressions that may be statements without `;` (§3.4 `block_like_expr`).
type BlockLikeExpression = Block | IfExpression | MatchExpression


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


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class IntPattern:
    """An Int literal pattern; `value` includes a leading `-`."""

    value: int
    text: Optional[str] = None  # As written (without the sign), for the printer; `None` in built trees.
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class StringPattern:
    """A string literal pattern without interpolation: normal (`raw=False`, escapes resolved) or raw."""

    value: str
    raw: bool
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class BoolPattern:
    value: bool
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class RangePattern:
    """`low..<high` or `low..=high` over Int literals (each may have a leading `-`)."""

    low: int
    high: int
    inclusive: bool
    low_text: Optional[str] = None  # The bounds as written (without signs), for the printer.
    high_text: Optional[str] = None
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class AlternativePattern:
    """`A | B | …`, at least two alternatives; they bind no names."""

    alternatives: tuple["Pattern", ...]
    span: Span


type Pattern = (
    WildcardPattern
    | BindingPattern
    | VariantPattern
    | IntPattern
    | StringPattern
    | BoolPattern
    | RangePattern
    | AlternativePattern
)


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
    layout: Layout = NO_LAYOUT
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class AssignStatement:
    place: Place
    operator: AssignOperator
    value: Expression
    layout: Layout = NO_LAYOUT
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class ExpressionStatement:
    """A call or a block-like expression used as a statement; `semicolon` tells whether a `;` follows."""

    expression: Expression
    semicolon: bool
    layout: Layout = NO_LAYOUT
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class ForStatement:
    """`for item in iterable { … }` or, over a map, `for key, value in map { … }` (`second` is `value`)."""

    first: Name
    second: Optional[Name]
    iterable: Expression
    body: Block
    layout: Layout = NO_LAYOUT
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class WhileStatement:
    condition: Expression
    body: Block
    layout: Layout = NO_LAYOUT
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class BreakStatement:
    layout: Layout = NO_LAYOUT
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class ContinueStatement:
    layout: Layout = NO_LAYOUT
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class ReturnStatement:
    value: Optional[Expression]
    layout: Layout = NO_LAYOUT
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class SpawnStatement:
    """`spawn call;`."""

    call: Call
    layout: Layout = NO_LAYOUT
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
    layout: Layout = NO_LAYOUT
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
    layout: Layout = NO_LAYOUT
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class FieldDeclaration:
    """A field of a record or of an enum variant: `name: Type`."""

    name: Name
    type: TypeExpression
    layout: Layout = NO_LAYOUT
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class RecordDeclaration:
    exported: bool
    name: Name
    fields: tuple[FieldDeclaration, ...]
    end_comments: tuple[Comment, ...] = ()  # Before the closing `}` (or the end of the script).
    layout: Layout = NO_LAYOUT
    multiline: bool = False  # Written over several lines: the printer keeps one item per line.
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class VariantDeclaration:
    """`Name` or `Name(field: Type, …)`; `fields` is `None` without parentheses and never empty with them."""

    name: Name
    fields: Optional[tuple[FieldDeclaration, ...]]
    layout: Layout = NO_LAYOUT
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class EnumDeclaration:
    exported: bool
    name: Name
    variants: tuple[VariantDeclaration, ...]  # At least one.
    end_comments: tuple[Comment, ...] = ()  # Before the closing `}` (or the end of the script).
    layout: Layout = NO_LAYOUT
    multiline: bool = False  # Written over several lines: the printer keeps one item per line.
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class ConstDeclaration:
    exported: bool
    name: Name
    type: TypeExpression
    value: Expression
    layout: Layout = NO_LAYOUT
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
    layout: Layout = NO_LAYOUT
    span: Span


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class SignalDeclaration:
    exported: bool
    name: Name
    layout: Layout = NO_LAYOUT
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
    end_comments: tuple[Comment, ...] = ()  # Before the closing `}` (or the end of the script).
    span: Span
