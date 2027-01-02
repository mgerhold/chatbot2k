"""The expression checker (spec §2.7, §4.5–§4.8, §4.10, §4.13): bidirectional, local type inference.

`check_expressions()` runs after `check_declarations()`. Every expression is typed either with an *expected* type
(annotations, parameter types, return types, record fields, the elements of a collection whose type is expected,
`if`/`match` arms of an expression whose type is expected, lambda bodies) or without one (synthesis from its parts).
Implicit wrapping of a `T` into `T?` is the only conversion (`inference.accepts()`).

The statements inside blocks are walked only as far as expressions need it: a `let` gives its names their types, an
assignment checks its value against the place, a loop gives its variables their types, `return` checks its value. The
statement rules themselves (mutability, loops, unreachable code, every path returns, calls only as statements, …) are
the statement checker's (PR 8); purity, exhaustiveness and unused names come with PR 9.

A type of `None` means "unknown": an error was already reported, and nothing else is reported about it.

Items of an imported library (§5.5) are typed from its interface (`LibraryInterface`): `lib.CONST`, `lib.store`,
`lib.points[user]`, `lib.signal`, calls `lib.f(…)`, and UFCS on the library's types (`entry.describe()`, §4.11).
"""

from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting import ast
from chatbot2k.scripting.catalogue.functions import FREE_FUNCTIONS
from chatbot2k.scripting.catalogue.functions import NAMESPACE_FUNCTIONS
from chatbot2k.scripting.catalogue.methods import METHODS
from chatbot2k.scripting.catalogue.methods import ROLE_PLACEHOLDER
from chatbot2k.scripting.catalogue.methods import method as find_method
from chatbot2k.scripting.catalogue.methods import receiver_name
from chatbot2k.scripting.catalogue.records import BUILTIN_ENUMS
from chatbot2k.scripting.catalogue.signatures import ParameterMode
from chatbot2k.scripting.catalogue.signatures import Signature
from chatbot2k.scripting.checker.declarations import ROLE_NOT_PARSED
from chatbot2k.scripting.checker.declarations import AssetIds
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.checker.declarations import DeclarationCheck
from chatbot2k.scripting.checker.declarations import LibraryFunction
from chatbot2k.scripting.checker.declarations import LibraryInterface
from chatbot2k.scripting.checker.declarations import LibraryStore
from chatbot2k.scripting.checker.declarations import ufcs_library_function
from chatbot2k.scripting.checker.inference import NEVER
from chatbot2k.scripting.checker.inference import NONE_LITERAL
from chatbot2k.scripting.checker.inference import NOTHING
from chatbot2k.scripting.checker.inference import ORDERED
from chatbot2k.scripting.checker.inference import Bindings
from chatbot2k.scripting.checker.inference import accepts
from chatbot2k.scripting.checker.inference import arithmetic_result
from chatbot2k.scripting.checker.inference import bound_violation
from chatbot2k.scripting.checker.inference import cast_allowed
from chatbot2k.scripting.checker.inference import describe_bound
from chatbot2k.scripting.checker.inference import is_open
from chatbot2k.scripting.checker.inference import is_text_like
from chatbot2k.scripting.checker.inference import parse_allowed
from chatbot2k.scripting.checker.inference import substitute
from chatbot2k.scripting.checker.inference import unify
from chatbot2k.scripting.checker.inference import wraps
from chatbot2k.scripting.checker.scopes import Symbol
from chatbot2k.scripting.checker.scopes import SymbolKind
from chatbot2k.scripting.checker.scopes import closest
from chatbot2k.scripting.checker.types import ASSET
from chatbot2k.scripting.checker.types import BOOL
from chatbot2k.scripting.checker.types import DURATION
from chatbot2k.scripting.checker.types import FLOAT
from chatbot2k.scripting.checker.types import INT
from chatbot2k.scripting.checker.types import RANGE
from chatbot2k.scripting.checker.types import SIGNAL
from chatbot2k.scripting.checker.types import STRING
from chatbot2k.scripting.checker.types import USER
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.checker.types import FunctionType
from chatbot2k.scripting.checker.types import ListType
from chatbot2k.scripting.checker.types import MapType
from chatbot2k.scripting.checker.types import OptionType
from chatbot2k.scripting.checker.types import PrimitiveType
from chatbot2k.scripting.checker.types import RecordType
from chatbot2k.scripting.checker.types import StoreEntryType
from chatbot2k.scripting.checker.types import Type
from chatbot2k.scripting.checker.types import Variant
from chatbot2k.scripting.checker.types import describe
from chatbot2k.scripting.checker.types import is_valid_map_key
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.diagnostics import DiagnosticCode
from chatbot2k.scripting.printer import print_expression
from chatbot2k.scripting.source import Span

RUN_RESULT: Final = BUILTIN_ENUMS["RunResult"]  # What `scripts.<name>(…)` gives (§5.8).

C: Final = DiagnosticCode
Op: Final = ast.BinaryOperator

_ARITHMETIC: Final = frozenset({Op.ADD, Op.SUBTRACT, Op.MULTIPLY, Op.DIVIDE, Op.REMAINDER})
_EQUALITY: Final = frozenset({Op.EQUAL, Op.NOT_EQUAL})
_ORDERING: Final = frozenset({Op.LESS, Op.LESS_EQUAL, Op.GREATER, Op.GREATER_EQUAL})
_ORDERED_NAMES: Final = "`Int`, `Float`, `String`, `Duration` or `Timestamp`"
_ASSIGN_OPERATORS: Final = {
    ast.AssignOperator.ADD: Op.ADD,
    ast.AssignOperator.SUBTRACT: Op.SUBTRACT,
    ast.AssignOperator.MULTIPLY: Op.MULTIPLY,
    ast.AssignOperator.DIVIDE: Op.DIVIDE,
    ast.AssignOperator.REMAINDER: Op.REMAINDER,
}
_OPTION: Final = "Option"


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class ExpressionCheck:
    """The result of `check_expressions()`."""

    types: dict[ast.Expression, Type]  # The type of each typed expression (before implicit wrapping).
    wrapped: list[ast.Expression]  # The expressions whose value is wrapped into `Some`, in checking order.
    # The expressions whose value is discarded in statement position (not `if`/`match`/blocks themselves, but their
    # arm values), for the unused-result rules (PR 9).
    discarded: list[ast.Expression]
    diagnostics: tuple[Diagnostic, ...]  # Ordered by position.


def check_expressions(
    script: ast.Script, declarations: DeclarationCheck, context: Optional[CheckContext] = None
) -> ExpressionCheck:
    return _ExpressionChecker(script, declarations, context or CheckContext()).check()


def _text(expression: ast.Expression) -> str:
    """The expression as source text, for messages and suggestions."""
    return print_expression(expression)


def _short(expression: ast.Expression) -> str:
    text: Final = _text(expression)
    return text if len(text) <= 40 and "\n" not in text else "this expression"


def _is_option_none(expression: ast.Expression) -> bool:
    return (
        isinstance(expression, ast.VariantReference)
        and expression.library is None
        and expression.enum.text == _OPTION
        and expression.variant.text == "None"
    )


def _is_none_like(expression: ast.Expression) -> bool:
    return isinstance(expression, ast.NoneLiteral) or _is_option_none(expression)


def _needs_hint(expression: ast.Expression) -> bool:
    """Expressions whose type depends on an expected type: `none`, `Option::None`, `[]`, `[:]`, name literals."""
    match expression:
        case ast.ListLiteral(elements=()) | ast.MapLiteral(entries=()):
            return True
        case ast.StringLiteral(parts=parts):
            return all(isinstance(part, str) for part in parts)
        case _:
            return _is_none_like(expression)


def _target(expected: Optional[Type]) -> Optional[Type]:
    """The type a non-optional form should produce for `expected` (a `T` is wrapped into `T?` afterwards)."""
    return expected.inner if isinstance(expected, OptionType) else expected


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" + ("" if count == 1 else "s")


@final
class _ExpressionChecker:
    def __init__(self, script: ast.Script, declarations: DeclarationCheck, context: CheckContext) -> None:
        self._script: Final = script
        self._declarations: Final = declarations
        self._context: Final = context
        self._references: Final = declarations.references
        self._annotations: Final = declarations.annotations
        self._diagnostics: Final[list[Diagnostic]] = []
        self._types: Final[dict[ast.Expression, Type]] = {}
        self._wrapped: Final[list[ast.Expression]] = []
        self._returns: Final[list[Optional[Type]]] = []  # The expected `return` value of each enclosing function.
        self._functions: Final = {item.name: item for item in script.items if isinstance(item, ast.FunctionDeclaration)}
        # Expressions whose value is discarded in statement position (arm values of `if`/`match` statements, call
        # statements, …), for the unused-result rules of PR 9 (outcome enums, a dropped `Decision`).
        self._discarded: Final[list[ast.Expression]] = []

    def check(self) -> ExpressionCheck:
        for item in self._script.items:
            match item:
                case ast.FunctionDeclaration(parameters=parameters, body=body):
                    for parameter, type_ in zip(parameters, self._parameter_types(item), strict=True):
                        self._bind(parameter.name, type_)
                    result = self._return_type(item)
                    self._returns.append(result)
                    if result is None:
                        self._statement_value(body)  # The body's value is discarded.
                    else:
                        actual = self._infer(body, result)
                        # A body without a value is the statement checker's ("every path returns", PR 8).
                        if actual is not None and actual != NOTHING:
                            self._accept(actual, result, body)
                    self._returns.pop()
                case (
                    ast.ConstDeclaration(type=type_, value=value)
                    | ast.StoreDeclaration(type=type_, initial_value=value)
                ):
                    self._annotated(value, type_)
                case _:
                    pass
        return ExpressionCheck(
            types=self._types,
            wrapped=self._wrapped,
            discarded=self._discarded,
            diagnostics=tuple(sorted(self._diagnostics, key=lambda d: (d.line, d.column))),
        )

    # Helpers.

    def _report(self, code: DiagnosticCode, message: str, span: Span, suggestion: Optional[str] = None) -> None:
        self._diagnostics.append(Diagnostic.at(code, message, span, suggestion))

    def _parameter_types(self, function: ast.FunctionDeclaration) -> list[Optional[Type]]:
        types: Final[list[Optional[Type]]] = []
        for parameter in function.parameters:
            if isinstance(parameter.type, ast.BoundedType):
                types.append(INT if parameter.type.base.text == INT.name else FLOAT)
            else:
                types.append(self._annotations.get(parameter.type))
        return types

    def _return_type(self, function: ast.FunctionDeclaration) -> Optional[Type]:
        return None if function.return_type is None else self._annotations.get(function.return_type)

    def _annotated(self, value: ast.Expression, annotation: ast.TypeExpression) -> Optional[Type]:
        expected: Final = self._annotations.get(annotation)
        if expected is not None:
            return self.check_against(value, expected)
        if not _needs_hint(value):  # The annotation couldn't be resolved (already reported).
            self._value(value)
        return None

    def _bind(self, name: ast.Name, type_: Optional[Type]) -> None:
        symbol: Final = self._declarations.bindings.get(name)
        if symbol is not None:
            symbol.type = type_

    # Typing with and without an expected type.

    def check_against(self, expression: ast.Expression, expected: Optional[Type], note: str = "") -> Optional[Type]:
        """Types `expression` against `expected` (wrapping allowed); without one, it must have a value."""
        if expected is None:
            return self._value(expression)
        actual: Final = self._infer(expression, expected)
        self._accept(actual, expected, expression, note)
        return expected

    def _value(self, expression: ast.Expression, hint: Optional[Type] = None) -> Optional[Type]:
        """Types an expression whose value is used; `hint` guides `none`, `[]`, name literals (no check against it)."""
        type_: Final = self._infer(expression, hint)
        if type_ == NOTHING:
            self._no_value(expression)
            return None
        return type_

    def _infer(self, expression: ast.Expression, expected: Optional[Type]) -> Optional[Type]:
        type_: Final = self._dispatch(expression, expected)
        if type_ is not None:
            self._types[expression] = type_
        return type_

    def _accept(self, actual: Optional[Type], expected: Type, expression: ast.Expression, note: str = "") -> None:
        if actual is None or accepts(actual, expected):
            if actual is not None and actual != expected and wraps(actual, expected):
                self._wrapped.append(expression)
            return
        if actual == NOTHING:
            self._no_value(expression, f" (expected `{describe(expected)}`)")
            return
        message = f"expected `{describe(expected)}`, found `{describe(actual)}`"
        suggestion: Optional[str] = None
        if isinstance(expected, PrimitiveType) and expected.name_type and actual == STRING:
            message += (
                f": a `{expected.name}` is written as a string literal (checked when saving) "
                + f"or computed with `parse<{expected.name}>(…)`"
            )
        elif expected == FLOAT and isinstance(expression, ast.IntLiteral):
            suggestion = f"{expression.text or expression.value}.0"
            message += f": write `{suggestion}`"
        elif {expected, actual} == {INT, FLOAT}:
            message += f": convert with `as<{describe(expected)}>(…)`"
        self._report(C.TYPE_MISMATCH, message + note, expression.span, suggestion)

    def _no_value(self, expression: ast.Expression, note: str = "") -> None:
        match expression:
            case ast.IfExpression():
                message = "an `if` without `else` has no value: add an `else` branch"
            case ast.Call(callee=callee):
                message = f"`{_short(callee)}(…)` returns nothing, so it has no value"
            case ast.Block():
                message = "this block has no value"
            case ast.MatchExpression():
                message = "this `match` has no value: its arms have none"
            case _:
                message = "this expression has no value"
        self._report(C.NO_VALUE, message + note, expression.span)

    def _dispatch(self, expression: ast.Expression, expected: Optional[Type]) -> Optional[Type]:  # noqa: C901, PLR0911
        match expression:
            case ast.IntLiteral():
                return INT
            case ast.FloatLiteral():
                return FLOAT
            case ast.DurationLiteral():
                return DURATION
            case ast.BoolLiteral():
                return BOOL
            case ast.NoneLiteral():
                return self._none(expected, "`none`", expression)
            case ast.StringLiteral():
                return self._string(expression, expected)
            case ast.NameReference():
                return self._name(expression)
            case ast.FieldAccess() | ast.Index():
                return self._chain_end(expression)
            case ast.Call():
                return self._call(expression, expected)
            case ast.Block():
                return self._block(expression, expected)
            case ast.IfExpression():
                return self._if(expression, expected)
            case ast.MatchExpression():
                return self._match(expression, expected)
            case ast.UnaryExpression():
                return self._unary(expression)
            case ast.BinaryExpression():
                return self._binary(expression)
            case ast.VariantReference():
                return self._variant_value(expression, expected)
            case ast.ListLiteral():
                return self._list(expression, expected)
            case ast.MapLiteral():
                return self._map(expression, expected)
            case ast.RecordLiteral():
                return self._record(expression)
            case ast.Lambda():
                self._report(
                    C.MISPLACED_LAMBDA,
                    "lambdas can only be arguments of built-in functions and methods that take them",
                    expression.span,
                )
                return None
            case ast.Cast():
                return self._cast(expression)

    # Literals and names.

    def _none(self, expected: Optional[Type], what: str, expression: ast.Expression) -> Optional[Type]:
        if expected is None:
            self._report(
                C.NEEDS_EXPECTED_TYPE,
                f"{what} needs an expected type: annotate it, e.g. `let x: Int? = none;`",
                expression.span,
            )
            return None
        return expected if isinstance(expected, OptionType) else NONE_LITERAL

    def _string(self, literal: ast.StringLiteral, expected: Optional[Type]) -> Optional[Type]:
        for part in literal.parts:
            if isinstance(part, ast.Interpolation):
                self._interpolation(part)
        target: Final = _target(expected)
        if not (isinstance(target, PrimitiveType) and target.name_type):
            return STRING
        if any(isinstance(part, ast.Interpolation) for part in literal.parts):
            self._report(
                C.TYPE_MISMATCH,
                f"a `{target.name}` name must be a plain string literal: "
                + f"for a computed name, use `parse<{target.name}>(…)`",
                literal.span,
            )
            return None
        self._check_managed_name(target, "".join(part for part in literal.parts if isinstance(part, str)), literal)
        return target

    def _check_managed_name(self, type_: PrimitiveType, name: str, literal: ast.StringLiteral) -> None:
        if self._context.managed_names is None:
            return
        known: Final = self._context.managed_names.get(type_.name, frozenset())
        if name.lower() in {existing.lower() for existing in known}:
            return
        if type_ == ASSET:
            self._check_asset_id(name, known, literal)
            return
        suggestion: Final = closest(name, known)
        message: Final = f"there is no {type_.name.lower()} named `{name}`" + (
            "" if suggestion is None else f": did you mean `{suggestion}`?"
        )
        self._report(C.UNKNOWN_MANAGED_NAME, message, literal.span)

    def _check_asset_id(self, text: str, known: frozenset[str], literal: ast.StringLiteral) -> None:
        """Assets are referred to by their IDs (#704): an asset's name gets a quick fix with its ID."""
        ids_by_name: Final[Mapping[str, str]] = known.ids_by_name if isinstance(known, AssetIds) else {}
        asset_id: Final = ids_by_name.get(text.lower())
        if asset_id is not None:
            self._report(
                C.ASSET_NAME_NOT_ID,
                f'`{text}` is an asset\'s name, but assets are referred to by their ID: write `"{asset_id}"`',
                literal.span,
                f'"{asset_id}"',
            )
            return
        suggestion: Final = closest(text, ids_by_name.keys())
        hint: Final = "" if suggestion is None else f": did you mean `{ids_by_name[suggestion]}` ({suggestion})?"
        self._report(C.UNKNOWN_MANAGED_NAME, f"there is no asset with the ID `{text}`{hint}", literal.span)

    def _interpolation(self, interpolation: ast.Interpolation) -> None:
        type_: Final = self._value(interpolation.expression)
        if type_ is None or interpolation.debug or is_text_like(type_):
            return
        text: Final = _text(interpolation.expression)
        debug: Final = "{" + text + ":?}"
        if isinstance(type_, OptionType):
            message = (
                f"`{describe(type_)}` isn't text-like and can't be interpolated in plain form: "
                + f"write `{{{text} ?? …}}` or `{debug}`"
            )
        else:
            message = f"`{describe(type_)}` can't be interpolated in plain form: write `{debug}`"
        self._report(C.NOT_TEXT_LIKE, message, interpolation.span, debug)

    def _name(self, reference: ast.NameReference) -> Optional[Type]:
        symbol: Final = self._references.get(reference.name)
        if symbol is None:
            return None  # Already reported.
        name: Final = reference.name.text
        match symbol.kind:
            case SymbolKind.VARIABLE | SymbolKind.PARAMETER | SymbolKind.CONSTANT:
                return symbol.type
            case SymbolKind.STORE:
                if symbol.per_user:
                    self._report(
                        C.NOT_A_VALUE,
                        f"`{name}` is a per-user store: index it with a `User`, e.g. `{name}[user]`",
                        reference.span,
                    )
                    return None
                return symbol.type
            case SymbolKind.SIGNAL:
                return SIGNAL
            case SymbolKind.FUNCTION | SymbolKind.BUILTIN_FUNCTION:
                message = f"`{name}` is a {symbol.kind.value}, not a value: call it, e.g. `{name}(…)`"
            case SymbolKind.NAMESPACE:
                message = f"`{name}` is a built-in namespace, not a value: use one of its functions"
            case SymbolKind.IMPORT:
                message = f"`{name}` is an imported library, not a value: use one of its items, e.g. `{name}.item`"
        self._report(C.NOT_A_VALUE, message, reference.span)
        return None

    def _special_target(self, target: ast.Expression) -> Optional[Symbol]:
        """The namespace or import alias that `target` names, if it does (`chat` in `chat.send`)."""
        if not isinstance(target, ast.NameReference):
            return None
        symbol: Final = self._references.get(target.name)
        if symbol is not None and symbol.kind in (SymbolKind.NAMESPACE, SymbolKind.IMPORT):
            return symbol
        return None

    # Postfix chains: fields, indices, method calls, `?.`.

    def _chain_end(self, expression: ast.FieldAccess | ast.Index | ast.Call) -> Optional[Type]:
        """The type of a postfix chain: after a `?.`, the rest is evaluated only with a value, and the result is
        optional (`a?.b.c` is `Some(a.b.c)` or `none`; an optional result isn't wrapped again)."""
        type_, chained = self._link(expression)
        if not chained or type_ is None or isinstance(type_, OptionType) or type_ in (NOTHING, NEVER):
            return type_
        return OptionType(type_)

    def _is_link(self, expression: ast.Expression) -> bool:
        match expression:
            case ast.FieldAccess(target=target):
                return self._special_target(target) is None
            case ast.Index():
                return True
            case ast.Call(callee=ast.FieldAccess(target=target)):
                return self._special_target(target) is None
            case _:
                return False

    def _link_target(self, target: ast.Expression) -> tuple[Optional[Type], bool]:
        if isinstance(target, ast.FieldAccess | ast.Index | ast.Call) and self._is_link(target):
            type_, chained = self._link(target)
            if type_ == NOTHING:
                self._no_value(target)
                return None, chained
            if type_ is not None:
                self._types[target] = type_
            return type_, chained
        return self._value(target), False

    def _receiver(self, access: ast.FieldAccess, what: str) -> tuple[Optional[Type], bool]:
        """The type that `.field` or `?.field` applies to, and whether the chain is optional from here on."""
        base, chained = self._link_target(access.target)
        if base is None:
            return None, chained
        if access.optional:
            if not isinstance(base, OptionType):
                self._report(
                    C.NOT_OPTIONAL,
                    f"`?.` needs an optional value, but `{_short(access.target)}` is `{describe(base)}`: write `.`",
                    access.span,
                )
                return base, chained
            return base.inner, True
        if isinstance(base, OptionType) and not (what == "method" and find_method(base, access.field.text)):
            self._report(
                C.OPTIONAL_ACCESS,
                f"`{_short(access.target)}` is `{describe(base)}` and may be `none`: "
                + f"use `?.{access.field.text}`, `if let` or `??`",
                access.span,
            )
            return None, chained
        return base, chained

    def _link(self, expression: ast.FieldAccess | ast.Index | ast.Call) -> tuple[Optional[Type], bool]:
        match expression:
            case ast.FieldAccess(target=target) if (special := self._special_target(target)) is not None:
                return self._special_item(special, expression), False
            case ast.FieldAccess():
                receiver, chained = self._receiver(expression, "field")
                return (None if receiver is None else self._field(receiver, expression)), chained
            case ast.Index(target=target, index=index):
                store = self._per_user_store(target)
                if store is not None:
                    self.check_against(index, USER)
                    return store.type, False
                library_store = self._library_store(target)
                if library_store is not None and library_store.per_user:
                    self.check_against(index, USER)
                    return library_store.type, False
                base, chained = self._link_target(target)
                return (None if base is None else self._index(base, target, index, expression.span)), chained
            case ast.Call(callee=ast.FieldAccess() as callee, arguments=arguments):
                receiver, chained = self._receiver(callee, "method")
                if receiver is None:
                    self._skip(arguments)
                    return None, chained
                return self._method_call(receiver, callee, arguments, expression), chained
            case _:
                raise AssertionError(expression)

    def _per_user_store(self, target: ast.Expression) -> Optional[Symbol]:
        if isinstance(target, ast.NameReference):
            symbol = self._references.get(target.name)
            if symbol is not None and symbol.kind is SymbolKind.STORE and symbol.per_user:
                return symbol
        return None

    def _library(self, symbol: Symbol, span: Span) -> Optional[LibraryInterface]:
        """The interface of the library that an import alias names; reported if there is none (unless the import
        failed, which is reported at the import)."""
        interface: Final = self._context.libraries.get(symbol.library or "")
        if interface is None and symbol.library not in self._context.import_errors:
            self._report(C.UNKNOWN_LIBRARY, f"there is no library `{symbol.library}`", span)
        return interface

    def _library_store(self, target: ast.Expression) -> Optional[LibraryStore]:
        """The library store that `target` names (`lib.points`), if it does."""
        if not isinstance(target, ast.FieldAccess) or target.optional:
            return None
        special: Final = self._special_target(target.target)
        if special is None or special.kind is not SymbolKind.IMPORT:
            return None
        interface: Final = self._context.libraries.get(special.library or "")
        return None if interface is None else interface.stores.get(target.field.text)

    def _library_value(self, alias: str, interface: LibraryInterface, access: ast.FieldAccess) -> Optional[Type]:
        """`lib.CONST`, `lib.store`, `lib.signal` (§5.5)."""
        name: Final = access.field.text
        written: Final = f"{alias}.{name}"
        if name in interface.constants:
            return interface.constants[name]
        store: Final = interface.stores.get(name)
        if store is not None:
            if store.per_user:
                self._report(
                    C.NOT_A_VALUE,
                    f"`{written}` is a per-user store: index it with a `User`, e.g. `{written}[user]`",
                    access.span,
                )
                return None
            return store.type
        if name in interface.signals:
            return SIGNAL
        if name in interface.functions:
            self._report(
                C.NOT_A_VALUE,
                f"`{written}` is a library function, not a value: call it, e.g. `{written}(…)`",
                access.span,
            )
            return None
        if name in interface.types:
            self._report(C.NOT_A_VALUE, f"`{written}` is a type, not a value", access.span)
            return None
        self._unknown_library_item(alias, interface, access.field)
        return None

    def _unknown_library_item(self, alias: str, interface: LibraryInterface, name: ast.Name) -> None:
        suggestion: Final = closest(name.text, interface.item_names())
        message: Final = f"the library `{alias}` has no exported `{name.text}`" + (
            "" if suggestion is None else f": did you mean `{suggestion}`?"
        )
        self._report(C.UNKNOWN_NAME, message, name.span, suggestion)

    def _library_function(self, symbol: Symbol, callee: ast.FieldAccess) -> Optional[LibraryFunction]:
        """The exported function that `lib.f` names; reported if it isn't one."""
        interface: Final = self._library(symbol, callee.target.span)
        if interface is None:
            return None
        function: Final = interface.functions.get(callee.field.text)
        if function is not None:
            return function
        written: Final = f"{symbol.name}.{callee.field.text}"
        if callee.field.text in interface.item_names() | set(interface.types):
            self._report(C.NOT_CALLABLE, f"`{written}` isn't a function", callee.span)
        else:
            self._unknown_library_item(symbol.name, interface, callee.field)
        return None

    def _special_item(self, symbol: Symbol, access: ast.FieldAccess) -> Optional[Type]:
        """`chat.send` not called (an error), or an item of a library (`lib.item`)."""
        if symbol.kind is SymbolKind.IMPORT:
            interface = self._library(symbol, access.target.span)
            return None if interface is None else self._library_value(symbol.name, interface, access)
        if symbol.kind is SymbolKind.NAMESPACE:
            self._namespace_function(symbol.name, access)  # Reports an unknown member.
            if symbol.name in NAMESPACE_FUNCTIONS and access.field.text in NAMESPACE_FUNCTIONS[symbol.name]:
                self._report(
                    C.NOT_A_VALUE,
                    f"`{symbol.name}.{access.field.text}` is a built-in function, not a value: call it",
                    access.span,
                )
            elif symbol.name == "scripts":
                self._report(
                    C.NOT_A_VALUE,
                    f"`scripts.{access.field.text}` runs another script, it isn't a value: call it",
                    access.span,
                )
        return None

    def _namespace_function(self, namespace: str, access: ast.FieldAccess) -> Optional[Signature]:
        members: Final = NAMESPACE_FUNCTIONS.get(namespace, {})
        function: Final = members.get(access.field.text)
        if function is not None:
            return function.signature
        if namespace != "scripts":  # `scripts.<name>`: the called scripts (PR 18).
            suggestion = closest(access.field.text, members)
            message = f"the namespace `{namespace}` has no function `{access.field.text}`" + (
                "" if suggestion is None else f": did you mean `{suggestion}`?"
            )
            self._report(C.UNKNOWN_NAME, message, access.field.span, suggestion)
        return None

    def _field(self, receiver: Type, access: ast.FieldAccess) -> Optional[Type]:
        name: Final = access.field.text
        fields: dict[str, Type] = {}
        if isinstance(receiver, RecordType):
            fields = {field.name: field.type for field in receiver.fields}
        elif isinstance(receiver, StoreEntryType):
            fields = {"user": USER, "value": receiver.value}
        if name in fields:
            return fields[name]
        if find_method(receiver, name) is not None:
            method_message = f"`{name}` is a method of `{describe(receiver)}`, not a field: call it, e.g. `.{name}()`"
            self._report(C.NOT_A_VALUE, method_message, access.field.span)
            return None
        if not fields:
            self._report(C.UNKNOWN_FIELD, f"`{describe(receiver)}` has no fields", access.field.span)
            return None
        suggestion: Final = closest(name, fields)
        message: Final = f"`{describe(receiver)}` has no field `{name}`" + (
            "" if suggestion is None else f": did you mean `{suggestion}`?"
        )
        self._report(C.UNKNOWN_FIELD, message, access.field.span, suggestion)
        return None

    def _index(self, base: Type, target: ast.Expression, index: ast.Expression, span: Span) -> Optional[Type]:
        match base:
            case ListType(element=element):
                self.check_against(index, INT)
                return element
            case MapType(key=key, value=value):
                self.check_against(index, key)
                return value
            case _:
                self._value(index)
                hint = ": use `char_at` or `substring`" if base == STRING else ""
                self._report(C.NOT_INDEXABLE, f"a `{describe(base)}` can't be indexed{hint}", span)
                return None

    # Calls.

    def _skip(self, arguments: Sequence[ast.Expression]) -> None:
        """Checks the insides of arguments whose parameters are unknown."""
        for argument in arguments:
            if not isinstance(argument, ast.Lambda):
                self._value(argument)

    def _call(self, call: ast.Call, expected: Optional[Type]) -> Optional[Type]:
        callee: Final = call.callee
        match callee:
            case ast.VariantReference():
                return self._variant_call(call, callee, expected)
            case ast.FieldAccess(target=target) if (special := self._special_target(target)) is not None:
                if special.kind is SymbolKind.IMPORT:
                    function = self._library_function(special, callee)
                    if function is None:
                        self._skip(call.arguments)
                        return None
                    return self._library_call(function, call.arguments, call, f"`{_text(callee)}`")
                signature = self._namespace_function(special.name, callee)
                if signature is None and special.name == "scripts":
                    return self._script_call(callee, call)
                if signature is None:
                    self._skip(call.arguments)
                    return None
                return self._builtin_call(signature, call.arguments, {}, call, f"`{_text(callee)}`")
            case ast.FieldAccess():
                return self._chain_end(call)
            case ast.NameReference(name=name):
                symbol = self._references.get(name)
                if symbol is None:
                    self._skip(call.arguments)
                    return None
                if symbol.kind is SymbolKind.FUNCTION and symbol.declaration in self._functions:
                    return self._user_call(self._functions[symbol.declaration], call.arguments, call)
                if symbol.kind is SymbolKind.BUILTIN_FUNCTION and name.text in FREE_FUNCTIONS:
                    signature = FREE_FUNCTIONS[name.text].signature
                    return self._builtin_call(signature, call.arguments, {}, call, f"`{name.text}`")
                if symbol.kind is SymbolKind.FUNCTION:
                    self._skip(call.arguments)
                    return None
                kind = symbol.kind.value
                if symbol.kind in (SymbolKind.VARIABLE, SymbolKind.PARAMETER, SymbolKind.CONSTANT) and symbol.type:
                    kind += f" of type `{describe(symbol.type)}`"
                self._report(C.NOT_CALLABLE, f"`{name.text}` is a {kind}, not a function", callee.span)
                self._skip(call.arguments)
                return None
            case _:
                self._report(
                    C.NOT_CALLABLE,
                    "only functions, methods and enum variants with data can be called",
                    callee.span,
                )
                self._skip(call.arguments)
                return None

    def _script_call(self, callee: ast.FieldAccess, call: ast.Call) -> Optional[Type]:
        """`scripts.<name>(…)` (§5.8): another script with the trigger "called by scripts", whose `main`'s command
        parameters the arguments match (types and, for literals, bounds). Gives a `RunResult`."""
        name: Final = callee.field.text
        scripts: Final = self._context.scripts
        if scripts is None or (name in scripts and scripts[name] is None):  # Not checked here.
            self._skip(call.arguments)
            return RUN_RESULT
        interface: Final = scripts.get(name)
        if interface is None:
            suggestion = closest(name, scripts)
            message = f"there is no script `{name}` with the trigger “called by scripts”" + (
                "" if suggestion is None else f": did you mean `{suggestion}`?"
            )
            self._report(C.UNKNOWN_SCRIPT, message, callee.field.span, suggestion)
            self._skip(call.arguments)
            return RUN_RESULT
        parameters: Final = interface.parameters
        names: Final = [parameter.name for parameter in parameters]
        types: Final[list[Optional[Type]]] = [parameter.type for parameter in parameters]
        what: Final = f"`scripts.{name}`"
        result: Final = self._function_call(what, "a script", names, types, RUN_RESULT, call.arguments, call, None)
        for parameter, argument in zip(parameters, call.arguments, strict=False):
            literal = _number_literal(argument)
            if parameter.bounds is None or literal is None:
                continue
            low, high, inclusive = parameter.bounds
            if not (low <= literal <= high if inclusive else low <= literal < high):
                range_ = f"{low}{'..=' if inclusive else '..<'}{high}"
                self._report(
                    C.ARGUMENT_OUT_OF_BOUNDS,
                    f"{what} takes `{parameter.name}` in `{range_}`, not {literal}",
                    argument.span,
                )
        return result

    def _method_call(
        self, receiver: Type, callee: ast.FieldAccess, arguments: Sequence[ast.Expression], call: ast.Call
    ) -> Optional[Type]:
        name: Final = callee.field.text
        method: Final = find_method(receiver, name)
        if method is not None:
            bindings: Bindings = {}
            violation = None
            if unify(method.receiver, receiver, bindings):
                violation = bound_violation(bindings)
            if violation is not None or not bindings and method.receiver != receiver:
                wanted = method.text.split(".", 1)[0]
                self._report(
                    C.TYPE_BOUND,
                    f"`{name}` needs a `{wanted}`, but `{_short(callee.target)}` is `{describe(receiver)}`",
                    callee.field.span,
                )
                self._skip(arguments)
                return None
            if self._context.role is not None:
                bindings[ROLE_PLACEHOLDER] = self._context.role  # `User.has_role(role: Role)` (#505).
            return self._builtin_call(method.signature, arguments, bindings, call, f"`{name}`")
        # UFCS (§4.11): a function of the script whose first parameter accepts the receiver, then an exported function
        # of the library that declares the receiver's type.
        symbol: Final = self._declarations.scope.lookup_here(name)
        function: Final = (
            self._functions.get(symbol.declaration)
            if symbol is not None and symbol.kind is SymbolKind.FUNCTION and symbol.declaration is not None
            else None
        )
        if function is not None and function.parameters:
            first = self._parameter_types(function)[0]
            if first is None or accepts(receiver, first):
                return self._user_call(function, arguments, call, receiver=receiver)
        library_function: Final = ufcs_library_function(receiver, name, self._context.libraries)
        if library_function is not None:
            return self._library_call(library_function, arguments, call, f"`{name}`", receiver=receiver)
        candidates: Final = METHODS.get(receiver_name(receiver) or "", {})
        suggestion: Final = None if function is not None else closest(name, candidates)
        message: Final = (
            f"`{describe(receiver)}` has no method `{name}`"
            + (
                f", and the script's function `{name}` doesn't take a `{describe(receiver)}` as its first parameter"
                if function is not None
                else ""
            )
            + ("" if suggestion is None else f": did you mean `{suggestion}`?")
        )
        self._report(C.UNKNOWN_METHOD, message, callee.field.span, suggestion)
        self._skip(arguments)
        return None

    def _arity(
        self, what: str, given: int, total: int, required: int, span: Span, missing: Optional[str] = None
    ) -> bool:
        if required <= given <= total:
            return True
        if given > total:
            message = f"{what} takes {_plural(total, 'argument')}, but {given} were given"
        else:
            message = f"{what} needs {_plural(required, 'argument')}, but {given} were given" + (
                "" if missing is None else f": `{missing}` is missing"
            )
        self._report(C.WRONG_ARGUMENT_COUNT, message, span)
        return False

    def _builtin_call(
        self,
        signature: Signature,
        arguments: Sequence[ast.Expression],
        bindings: Bindings,
        call: ast.Call,
        what: str,
    ) -> Optional[Type]:
        """A built-in with its generics instantiated left to right (§4.7 rule 7) and lambdas typed from it."""
        parameters: Final = signature.parameters
        missing: Final = parameters[len(arguments)].name if len(arguments) < len(parameters) else None
        if not self._arity(what, len(arguments), len(parameters), signature.required_count, call.span, missing):
            self._skip(arguments)
            return None
        for parameter, argument in zip(parameters, arguments, strict=False):
            if parameter.mode is ParameterMode.PER_USER_STORE:
                store = self._per_user_store(argument)
                library_store = self._library_store(argument)
                store_type = store.type if store is not None else None
                if library_store is not None and library_store.per_user:
                    store_type = library_store.type
                elif store is None:
                    self._report(
                        C.TYPE_MISMATCH,
                        f"{what} takes a whole per-user store here, e.g. `points`",
                        argument.span,
                    )
                if store_type is not None:
                    unify(parameter.type, store_type, bindings)
                continue
            expected = substitute(parameter.type, bindings)
            if isinstance(expected, FunctionType):
                self._lambda(argument, expected, bindings, what)
            elif isinstance(argument, ast.Lambda):
                self._report(C.MISPLACED_LAMBDA, f"{what} doesn't take a lambda here", argument.span)
            elif not is_open(expected):
                self.check_against(argument, expected)
            else:
                actual = self._value(argument)
                if actual is not None and not unify(expected, actual, bindings):
                    self._report(
                        C.TYPE_MISMATCH,
                        f"expected `{describe(expected)}`, found `{describe(actual)}`",
                        argument.span,
                    )
        violation: Final = bound_violation(bindings)
        if violation is not None:
            parameter, bound = violation
            self._report(
                C.TYPE_BOUND,
                f"{what} needs {describe_bound(parameter)} for `{parameter.name}`, not `{describe(bound)}`",
                call.span,
            )
            return None
        if signature.result is None:
            return NOTHING
        result: Final = substitute(signature.result, bindings)
        return None if is_open(result) else result

    def _lambda(self, argument: ast.Expression, expected: FunctionType, bindings: Bindings, what: str) -> None:
        if not isinstance(argument, ast.Lambda):
            self._report(C.TYPE_MISMATCH, f"{what} takes a lambda here, e.g. `|x| …`", argument.span)
            self._value(argument)
            return
        count: Final = len(expected.parameters)
        if len(argument.parameters) != count:
            names = ", ".join("ab"[i] if i < 2 else f"p{i}" for i in range(count))
            self._report(
                C.LAMBDA_PARAMETERS,
                f"the lambda of {what} takes {_plural(count, 'parameter')} (`|{names}| …`), "
                + f"not {len(argument.parameters)}",
                argument.span,
            )
            return
        for name, type_ in zip(argument.parameters, expected.parameters, strict=True):
            self._bind(name, None if is_open(type_) else type_)
        result: Final = expected.result
        self._returns.append(None if is_open(result) else result)
        if not is_open(result):
            self.check_against(argument.body, result)
        else:
            actual = self._value(argument.body)
            if actual is not None and actual != NEVER:
                unify(result, actual, bindings)
        self._returns.pop()

    def _user_call(
        self,
        function: ast.FunctionDeclaration,
        arguments: Sequence[ast.Expression],
        call: ast.Call,
        receiver: Optional[Type] = None,
    ) -> Optional[Type]:
        """A call of the script's own function; trailing parameters of an optional type may be left out (§4.11)."""
        names: Final = [parameter.name.text for parameter in function.parameters]
        result: Final = NOTHING if function.return_type is None else self._return_type(function)
        what: Final = f"`{function.name.text}`"
        return self._function_call(
            what, "a function of the script", names, self._parameter_types(function), result, arguments, call, receiver
        )

    def _library_call(
        self,
        function: LibraryFunction,
        arguments: Sequence[ast.Expression],
        call: ast.Call,
        what: str,
        receiver: Optional[Type] = None,
    ) -> Optional[Type]:
        """A call of a library's exported function (§5.5), with the same rules as the script's own functions."""
        names: Final = [name for name, _ in function.parameters]
        types: Final = [type_ for _, type_ in function.parameters]
        result: Final = NOTHING if function.return_type is None else function.return_type
        return self._function_call(what, "a library function", names, types, result, arguments, call, receiver)

    def _function_call(  # noqa: PLR0913
        self,
        what: str,
        kind: str,
        names: list[str],
        types: list[Optional[Type]],
        result: Optional[Type],
        arguments: Sequence[ast.Expression],
        call: ast.Call,
        receiver: Optional[Type],
    ) -> Optional[Type]:
        offset: Final = 0 if receiver is None else 1
        types = types[offset:]
        required: Final = len(types) - next(
            (i for i, type_ in enumerate(reversed(types)) if not isinstance(type_, OptionType)), len(types)
        )
        missing: Final = names[len(arguments) + offset] if len(arguments) < len(types) else None
        if not self._arity(what, len(arguments), len(types), required, call.span, missing):
            self._skip(arguments)
            return None
        for argument, type_ in zip(arguments, types, strict=False):
            if isinstance(argument, ast.Lambda):
                self._report(
                    C.MISPLACED_LAMBDA,
                    f"lambdas can only be passed to built-ins; {what} is {kind}",
                    argument.span,
                )
            else:
                self.check_against(argument, type_)
        return result

    # Variants and records.

    def _resolve_type_name(
        self, library: Optional[ast.Name], name: ast.Name, what: str
    ) -> Optional[Type]:  # what: "enum" or "record"
        if library is not None:
            symbol = self._references.get(library)
            if symbol is None:
                return None  # Already reported.
            if symbol.kind is not SymbolKind.IMPORT:
                self._report(
                    C.UNKNOWN_LIBRARY,
                    f"`{library.text}` is a {symbol.kind.value} here, not an imported library",
                    library.span,
                )
                return None
            interface = self._library(symbol, library.span)
            if interface is None:
                return None
            found = interface.types.get(name.text)
            candidates = set(interface.types)
        else:
            found = self._declarations.types.get(name.text) or self._context.builtin_types.get(name.text)
            candidates = {*self._declarations.types, *self._context.builtin_types}
        if found is None:
            suggestion = closest(name.text, candidates)
            message = f"unknown type `{name.text}`" + ("" if suggestion is None else f": did you mean `{suggestion}`?")
            self._report(C.UNKNOWN_TYPE, message, name.span, suggestion)
            return None
        if what == "enum" and not isinstance(found, EnumType):
            hint = f": build it with `{name.text} {{ … }}`" if isinstance(found, RecordType) else ""
            self._report(C.UNKNOWN_TYPE, f"`{describe(found)}` isn't an enum{hint}", name.span)
            return None
        if what == "record" and not isinstance(found, RecordType):
            hint = f": write one of its variants, e.g. `{name.text}::…`" if isinstance(found, EnumType) else ""
            self._report(C.UNKNOWN_TYPE, f"`{describe(found)}` isn't a record{hint}", name.span)
            return None
        return found

    def _variant(
        self, library: Optional[ast.Name], enum_name: ast.Name, name: ast.Name
    ) -> Optional[tuple[EnumType, Variant]]:
        enum: Final = self._resolve_type_name(library, enum_name, "enum")
        if not isinstance(enum, EnumType):
            return None
        variant: Final = enum.variant(name.text)
        if variant is None:
            names = [v.name for v in enum.variants]
            suggestion = closest(name.text, names)
            message = f"`{describe(enum)}` has no variant `{name.text}`" + (
                "" if suggestion is None else f": did you mean `{suggestion}`?"
            )
            self._report(C.UNKNOWN_VARIANT, message, name.span, suggestion)
            return None
        return enum, variant

    def _is_option(self, library: Optional[ast.Name], enum: ast.Name) -> bool:
        return library is None and enum.text == _OPTION

    def _constructible(self, enum: EnumType, span: Span) -> bool:
        if enum.constructible:
            return True
        self._report(
            C.NOT_CONSTRUCTIBLE,
            f"`{enum.name}` values come from the script's triggers and can't be built in code",
            span,
        )
        return False

    def _variant_value(self, reference: ast.VariantReference, expected: Optional[Type]) -> Optional[Type]:
        if self._is_option(reference.library, reference.enum):
            if reference.variant.text == "None":
                return self._none(expected, "`Option::None`", reference)
            if reference.variant.text == "Some":
                self._report(C.VARIANT_DATA, "`Option::Some` has data: write `Option::Some(x)`", reference.span)
            else:
                self._report(C.UNKNOWN_VARIANT, "`Option` has the variants `Some` and `None`", reference.variant.span)
            return None
        found: Final = self._variant(reference.library, reference.enum, reference.variant)
        if found is None:
            return None
        enum, variant = found
        if not self._constructible(enum, reference.span):
            return None
        if variant.fields is not None:
            written = _text(reference)
            fields = ", ".join(field.name for field in variant.fields)
            self._report(
                C.VARIANT_DATA,
                f"`{written}` has data: call it like a function, e.g. `{written}({fields})`",
                reference.span,
            )
            return None
        return enum

    def _variant_call(
        self, call: ast.Call, reference: ast.VariantReference, expected: Optional[Type]
    ) -> Optional[Type]:
        if self._is_option(reference.library, reference.enum) and reference.variant.text == "Some":
            return self._some(call, expected)
        if self._is_option(reference.library, reference.enum):
            self._report(C.VARIANT_DATA, "`Option::None` has no data: write `none`", call.span, "none")
            self._skip(call.arguments)
            return None
        found: Final = self._variant(reference.library, reference.enum, reference.variant)
        if found is None or not self._constructible(found[0], call.span):
            self._skip(call.arguments)
            return None
        enum, variant = found
        written: Final = _text(reference)
        if variant.fields is None:
            self._report(C.VARIANT_DATA, f"`{written}` has no data: write it without `(…)`", call.span, written)
            self._skip(call.arguments)
            return None
        if not self._arity(f"`{written}`", len(call.arguments), len(variant.fields), len(variant.fields), call.span):
            self._skip(call.arguments)
            return enum
        for argument, field in zip(call.arguments, variant.fields, strict=True):
            self.check_against(argument, field.type)
        return enum

    def _some(self, call: ast.Call, expected: Optional[Type]) -> Optional[Type]:
        """`Option::Some(x)`: `T?` for `x: T`; needless (an error) where an expected `T?` would wrap `x` anyway."""
        if not self._arity("`Option::Some`", len(call.arguments), 1, 1, call.span):
            self._skip(call.arguments)
            return None
        argument: Final = call.arguments[0]
        if not isinstance(expected, OptionType):
            inner = self._value(argument)
            return None if inner is None else OptionType(inner)
        actual: Final = self._infer(argument, expected.inner)
        self._accept(actual, expected.inner, argument)
        # `Option::Some(none)` is `Some(None)`, not `none`: never needless.
        if actual == expected.inner and not _is_none_like(argument):
            text = _text(argument)
            self._report(C.NEEDLESS_SOME, f"needless `Option::Some`: write `{text}`", call.span, text)
        return expected

    def _record(self, literal: ast.RecordLiteral) -> Optional[Type]:
        record: Final = self._resolve_type_name(literal.library, literal.name, "record")
        if isinstance(record, RecordType) and record.builtin:
            self._report(
                C.NOT_CONSTRUCTIBLE,
                f"`{record.name}` is a built-in record: scripts can read it but not build it",
                literal.name.span,
            )
        if not isinstance(record, RecordType) or record.builtin:
            self._skip([initializer.value for initializer in literal.fields])
            if literal.base is not None:
                self._value(literal.base)
            return None
        fields: Final = {field.name: field.type for field in record.fields}
        seen: Final[set[str]] = set()
        for initializer in literal.fields:
            name = initializer.name.text
            if name not in fields:
                suggestion = closest(name, fields)
                message = f"`{describe(record)}` has no field `{name}`" + (
                    "" if suggestion is None else f": did you mean `{suggestion}`?"
                )
                self._report(C.UNKNOWN_FIELD, message, initializer.name.span, suggestion)
                self._value(initializer.value)
                continue
            if name in seen:
                self._report(C.DUPLICATE_FIELD, f"the field `{name}` is given twice", initializer.name.span)
            seen.add(name)
            self.check_against(initializer.value, fields[name])
        if literal.base is not None:
            self.check_against(literal.base, record, f" (`..` copies the other fields from a `{describe(record)}`)")
        else:
            missing = [f"`{name}`" for name in fields if name not in seen]
            if missing:
                self._report(
                    C.MISSING_FIELD,
                    f"`{describe(record)}` needs every field: {', '.join(missing)} "
                    + ("is" if len(missing) == 1 else "are")
                    + " missing",
                    literal.name.span,
                )
        return record

    # Collections.

    def _list(self, literal: ast.ListLiteral, expected: Optional[Type]) -> Optional[Type]:
        target: Final = _target(expected)
        if isinstance(target, ListType):
            for element in literal.elements:
                self.check_against(element, target.element)
            return target
        if not literal.elements:
            if expected is None:
                self._report(
                    C.NEEDS_EXPECTED_TYPE,
                    "`[]` needs an expected type: annotate it, e.g. `let xs: List<Int> = [];`",
                    literal.span,
                )
            else:
                self._report(C.TYPE_MISMATCH, f"expected `{describe(expected)}`, found an empty list", literal.span)
            return None
        first: Final = self._value(literal.elements[0])
        if first is None or first == NEVER:
            self._skip(literal.elements[1:])
            return None
        for element in literal.elements[1:]:
            self.check_against(element, first, _first_element_note(first, element))
        return ListType(first)

    def _map(self, literal: ast.MapLiteral, expected: Optional[Type]) -> Optional[Type]:
        target: Final = _target(expected)
        if isinstance(target, MapType):
            for entry in literal.entries:
                self.check_against(entry.key, target.key)
                self.check_against(entry.value, target.value)
            return target
        if not literal.entries:
            if expected is None:
                self._report(
                    C.NEEDS_EXPECTED_TYPE,
                    "`[:]` needs an expected type: annotate it, e.g. `let m: Map<String, Int> = [:];`",
                    literal.span,
                )
            else:
                self._report(C.TYPE_MISMATCH, f"expected `{describe(expected)}`, found an empty map", literal.span)
            return None
        first_entry: Final = literal.entries[0]
        key: Final = self._value(first_entry.key)
        value: Final = self._value(first_entry.value)
        if key is not None and not is_valid_map_key(key):
            self._report(
                C.INVALID_MAP_KEY,
                f"`{describe(key)}` can't be a map key: keys are `String`, `Int` or an enum without data",
                first_entry.key.span,
            )
        for entry in literal.entries[1:]:
            self.check_against(entry.key, key, "" if key is None else _first_element_note(key, entry.key, "key"))
            self.check_against(
                entry.value, value, "" if value is None else _first_element_note(value, entry.value, "value")
            )
        return None if key is None or value is None else MapType(key, value)

    # Blocks, `if`, `match`.

    def _statements(self, block: ast.Block) -> bool:
        """Types the block's statements; whether one of them ends the normal flow."""
        diverges = False
        for statement in block.statements:
            diverges = self._statement(statement) or diverges
        return diverges

    def _block(self, block: ast.Block, expected: Optional[Type]) -> Optional[Type]:
        diverges: Final = self._statements(block)
        if block.value is not None:
            if expected is not None:
                return self.check_against(block.value, expected)
            return self._infer(block.value, None)
        return NEVER if diverges else NOTHING

    def _statement_value(self, expression: ast.Expression) -> Optional[Type]:
        """An expression whose value is discarded (a statement, a body without a return type): the arms of an
        `if`/`match` statement may have different types (#491); `NEVER` if every way through it ends the flow."""
        match expression:
            case ast.IfExpression(then_block=then_block, else_branch=else_branch):
                self._if_condition(expression)
                types: list[Optional[Type]] = [self._statement_value(then_block)]
                if else_branch is not None:
                    types.append(self._statement_value(else_branch))
                result = NEVER if else_branch is not None and all(t == NEVER for t in types) else NOTHING
            case ast.MatchExpression(scrutinee=scrutinee, arms=arms):
                scrutinee_type = self._value(scrutinee)
                types: list[Optional[Type]] = []
                for arm in arms:
                    self._pattern(arm.pattern, scrutinee_type)
                    types.append(self._statement_value(arm.body))
                result = NEVER if all(t == NEVER for t in types) else NOTHING
            case ast.Block(value=value):
                diverges = self._statements(expression)
                value_type = None if value is None else self._statement_value(value)
                result = NEVER if diverges or value_type == NEVER else NOTHING
            case _:
                self._discarded.append(expression)
                return NEVER if self._infer(expression, None) == NEVER else NOTHING
        self._types[expression] = result
        return result

    def _if_condition(self, expression: ast.IfExpression) -> None:
        condition: Final = expression.condition
        if isinstance(condition, ast.LetCondition):
            self._let_condition(condition)
        else:
            self._condition(condition)

    def _if(self, expression: ast.IfExpression, expected: Optional[Type]) -> Optional[Type]:
        self._if_condition(expression)
        else_branch: Final = expression.else_branch
        if else_branch is None:
            self._infer(expression.then_block, None)
            return NOTHING
        if expected is not None:
            self.check_against(expression.then_block, expected)
            self.check_against(else_branch, expected)
            return expected
        arms: Final = [
            (expression.then_block, self._infer(expression.then_block, None)),
            (else_branch, self._infer(else_branch, None)),
        ]
        return self._same_type(arms, "the branches of this `if`")

    def _condition(self, condition: ast.Expression) -> None:
        type_: Final = self._value(condition)
        if type_ is not None and type_ not in (BOOL, NEVER):
            self._report(C.TYPE_MISMATCH, f"a condition must be a `Bool`, found `{describe(type_)}`", condition.span)

    def _let_condition(self, condition: ast.LetCondition) -> None:
        type_: Final = self._value(condition.value)
        if isinstance(condition.pattern, ast.BindingPattern | ast.WildcardPattern):
            # `if let name = e` is short for `if let Option::Some(name) = e` (§4.5).
            if type_ is not None and not isinstance(type_, OptionType):
                self._report(
                    C.NOT_OPTIONAL,
                    f"`if let {_pattern_text(condition.pattern)} = …` needs an optional value, "
                    + f"but `{_short(condition.value)}` is `{describe(type_)}`: use `let`",
                    condition.value.span,
                )
            inner = type_.inner if isinstance(type_, OptionType) else None
            if isinstance(condition.pattern, ast.BindingPattern):
                self._bind(condition.pattern.name, inner)
            return
        self._pattern(condition.pattern, type_)

    def _match(self, expression: ast.MatchExpression, expected: Optional[Type]) -> Optional[Type]:
        scrutinee: Final = self._value(expression.scrutinee)
        arms: Final[list[tuple[ast.Expression, Optional[Type]]]] = []
        for arm in expression.arms:
            self._pattern(arm.pattern, scrutinee)
            if expected is not None:
                self.check_against(arm.body, expected)
            else:
                arms.append((arm.body, self._infer(arm.body, None)))
        return expected if expected is not None else self._same_type(arms, "the arms of this `match`")

    def _same_type(self, arms: Sequence[tuple[ast.Expression, Optional[Type]]], what: str) -> Optional[Type]:
        """Arms must have the same type; without an expected type, nothing is wrapped (§4.7 rule 6)."""
        if any(type_ is None for _, type_ in arms):
            return None
        typed: Final = [(arm, type_) for arm, type_ in arms if type_ is not None and type_ != NEVER]
        if not typed:
            return NEVER
        first: Final = typed[0][1]
        for arm, type_ in typed[1:]:
            if type_ == first:
                continue
            hint = ""
            if wraps(first, type_) or wraps(type_, first):
                optional = type_ if isinstance(type_, OptionType) else first
                hint = f": annotate the expected type (e.g. `let x: {describe(optional)} = …`) to wrap the others"
            self._report(
                C.ARM_TYPES,
                f"{what} have different types, `{describe(first)}` and `{describe(type_)}`; "
                + f"they must have the same type{hint}",
                arm.span,
            )
            return None
        return first

    # Operators.

    def _unary(self, expression: ast.UnaryExpression) -> Optional[Type]:
        operand: Final = self._value(expression.operand)
        if expression.operator is ast.UnaryOperator.NOT:
            if operand is not None and operand != BOOL:
                self._report(
                    C.INVALID_OPERANDS,
                    f"`not` needs a `Bool`, found `{describe(operand)}` "
                    + "(`not` binds tightly: `not a == b` is `(not a) == b`; write `not (…)` to negate more)",
                    expression.span,
                )
            return BOOL
        if operand is None or operand in (INT, FLOAT, DURATION):
            return operand
        self._report(
            C.INVALID_OPERANDS,
            f"`-` can't be applied to `{describe(operand)}`: it works on `Int`, `Float` and `Duration`",
            expression.span,
        )
        return None

    def _binary(self, expression: ast.BinaryExpression) -> Optional[Type]:  # noqa: PLR0911
        operator: Final = expression.operator
        left, right = expression.left, expression.right
        if operator in (Op.AND, Op.OR):
            for operand in (left, right):
                type_ = self._value(operand)
                if type_ is not None and type_ != BOOL:
                    self._report(
                        C.INVALID_OPERANDS,
                        f"`{operator.value}` needs `Bool` operands, found `{describe(type_)}`",
                        operand.span,
                    )
            return BOOL
        if operator in (Op.RANGE_EXCLUSIVE, Op.RANGE_INCLUSIVE):
            for operand in (left, right):
                type_ = self._value(operand)
                if type_ is not None and type_ != INT:
                    self._report(
                        C.INVALID_OPERANDS, f"range bounds must be `Int`, found `{describe(type_)}`", operand.span
                    )
            return RANGE
        if operator is Op.COALESCE:
            return self._coalesce(expression)
        if operator in _EQUALITY or operator in _ORDERING:
            self._comparison(expression)
            return BOOL
        left_type: Final = self._value(left)
        right_type: Final = self._value(right, left_type)
        if left_type is None or right_type is None:
            return None
        return self._arithmetic(operator, left_type, right_type, expression.span)

    def _arithmetic(self, operator: ast.BinaryOperator, left: Type, right: Type, span: Span) -> Optional[Type]:
        result: Final = arithmetic_result(operator, left, right)
        if result is not None:
            return result
        if {left, right} == {INT, FLOAT}:
            message = (
                f"`{operator.value}` can't mix `Int` and `Float`: convert one side with `as<Float>(…)` or `as<Int>(…)`"
            )
        else:
            message = f"`{operator.value}` can't be applied to `{describe(left)}` and `{describe(right)}`"
        self._report(C.INVALID_OPERANDS, message, span)
        return None

    def _comparison(self, expression: ast.BinaryExpression) -> None:
        """`==` `!=` need the same type after wrapping (§4.8.1); `<` … the same ordered type (§4.8.2)."""
        left, right = expression.left, expression.right
        swapped: Final = _needs_hint(left) and not _needs_hint(right)
        anchor, other = (right, left) if swapped else (left, right)
        anchor_type: Final = self._value(anchor)
        if anchor_type is None:
            if not _needs_hint(other):
                self._value(other)
            return
        other_type: Final = self._value(other, anchor_type)
        if other_type is None:
            return
        left_type, right_type = (other_type, anchor_type) if swapped else (anchor_type, other_type)
        operator: Final = expression.operator.value
        if NONE_LITERAL in (left_type, right_type):
            optional = right_type if left_type == NONE_LITERAL else left_type
            message = f"can't compare `{describe(optional)}` with `none`: `{describe(optional)}` isn't optional"
            self._report(C.INVALID_OPERANDS, message, expression.span)
            return
        if expression.operator in _EQUALITY:
            if accepts(left_type, right_type) or accepts(right_type, left_type):
                return
            message = (
                f"can't compare `{describe(left_type)}` with `{describe(right_type)}`: "
                + f"both sides of `{operator}` must have the same type"
            )
        elif left_type != right_type:
            message = f"can't compare `{describe(left_type)}` with `{describe(right_type)}`"
            if {left_type, right_type} == {INT, FLOAT}:
                message += ": convert one side with `as<Float>(…)` or `as<Int>(…)`"
            elif isinstance(left_type, OptionType) or isinstance(right_type, OptionType):
                message += ": options aren't ordered; unwrap with `??` or `if let` first"
        elif left_type not in ORDERED:
            message = f"`{operator}` needs an ordered type ({_ORDERED_NAMES}), not `{describe(left_type)}`"
        else:
            return
        self._report(C.INVALID_OPERANDS, message, expression.span)

    def _coalesce(self, expression: ast.BinaryExpression) -> Optional[Type]:
        """`a ?? b` with `a: T?`: `T` if `b: T`, `T?` if `b: T?` (§4.5)."""
        left: Final = self._value(expression.left)
        if left is None:
            if not _needs_hint(expression.right):
                self._value(expression.right)
            return None
        if not isinstance(left, OptionType):
            self._report(
                C.NOT_OPTIONAL,
                f"`??` needs an optional value on its left, but `{_short(expression.left)}` is `{describe(left)}`",
                expression.left.span,
            )
            self._value(expression.right, left)
            return left
        right: Final = self._value(expression.right, left if _is_none_like(expression.right) else left.inner)
        if right is None or right == left.inner:
            return left.inner
        if right in (left, NEVER):
            return left if right == left else left.inner
        self._report(
            C.TYPE_MISMATCH,
            f"the default after `??` must be `{describe(left.inner)}` (or `{describe(left)}`), "
            + f"found `{describe(right)}`",
            expression.right.span,
        )
        return None

    # Casts.

    def _cast(self, cast: ast.Cast) -> Optional[Type]:
        target: Final = self._annotations.get(cast.type)
        if cast.kind is ast.CastKind.PARSE:
            self.check_against(cast.argument, STRING)
            if target is None:
                return None
            if self._context.role is not None and target is self._context.role:
                self._report(C.INVALID_PARSE_TARGET, ROLE_NOT_PARSED, cast.type.span)
            elif not parse_allowed(target):
                if target == STRING:
                    message = "`parse<String>` isn't needed: the text already is a `String`"
                elif target == USER:
                    message = "`User` can't be parsed: use `users.known(…)` or `users.twitch(…)`"
                else:
                    message = (
                        f"`parse` can't produce `{describe(target)}`: it parses `Int`, `Float`, `Bool`, `Duration`, "
                        + "the name types and enums without data"
                    )
                self._report(C.INVALID_PARSE_TARGET, message, cast.type.span)
            return OptionType(target)
        source: Final = self._value(cast.argument)
        if source is None or target is None:
            return target
        if source == target:
            text = _text(cast.argument)
            self._report(
                C.NEEDLESS_CAST,
                f"needless cast: `{_short(cast.argument)}` already is `{describe(target)}`",
                cast.span,
                text,
            )
        elif not cast_allowed(source, target):
            name = describe(target)
            if source == DURATION and target in (INT, FLOAT):
                message = "`as` can't convert a `Duration`: use `d.total_ms()` or `d.total_seconds()`"
            elif source == STRING and parse_allowed(target):
                message = f"`as` can't convert `String` to `{name}`: use `parse<{name}>(…)`, which gives `{name}?`"
            elif target == STRING:
                message = f"`{describe(source)}` has no plain text form: use the debug form `{{x:?}}` in a string"
            else:
                message = f"`as` can't convert `{describe(source)}` to `{name}`"
            self._report(C.INVALID_CAST, message, cast.span)
        return target

    # Patterns.

    def _pattern(self, pattern: ast.Pattern, type_: Optional[Type]) -> None:
        match pattern:
            case ast.WildcardPattern():
                pass
            case ast.BindingPattern(name=name):
                self._bind(name, type_)
            case ast.IntPattern() | ast.RangePattern():
                self._literal_pattern(pattern, INT, type_)
            case ast.StringPattern():
                self._literal_pattern(pattern, STRING, type_)
            case ast.BoolPattern():
                self._literal_pattern(pattern, BOOL, type_)
            case ast.AlternativePattern(alternatives=alternatives):
                for alternative in alternatives:
                    self._pattern(alternative, type_)
            case ast.VariantPattern():
                self._variant_pattern(pattern, type_)

    def _literal_pattern(self, pattern: ast.Pattern, pattern_type: Type, type_: Optional[Type]) -> None:
        if type_ is not None and type_ != pattern_type:
            self._report(
                C.PATTERN_TYPE,
                f"a `{describe(pattern_type)}` pattern can't match a value of type `{describe(type_)}`",
                pattern.span,
            )

    def _variant_pattern(self, pattern: ast.VariantPattern, type_: Optional[Type]) -> None:
        written: Final = f"{pattern.enum.text}::{pattern.variant.text}"
        fields: Optional[tuple[Optional[Type], ...]]
        if self._is_option(pattern.library, pattern.enum):
            if pattern.variant.text not in ("Some", "None"):
                self._report(C.UNKNOWN_VARIANT, "`Option` has the variants `Some` and `None`", pattern.variant.span)
                return
            if type_ is not None and not isinstance(type_, OptionType):
                self._report(
                    C.PATTERN_TYPE,
                    f"`{written}` matches an optional value, but this value is `{describe(type_)}`",
                    pattern.span,
                )
            inner = type_.inner if isinstance(type_, OptionType) else None
            fields = (inner,) if pattern.variant.text == "Some" else None
        else:
            found = self._variant(pattern.library, pattern.enum, pattern.variant)
            if found is None:
                self._unknown_patterns(pattern.arguments)
                return
            enum, variant = found
            matches = type_ is None or type_ is enum
            if type_ is not None and not matches:
                self._report(
                    C.PATTERN_TYPE,
                    f"this pattern matches `{describe(enum)}`, but the value is `{describe(type_)}`",
                    pattern.span,
                )
            fields = None if variant.fields is None else tuple(f.type if matches else None for f in variant.fields)
        if fields is None:
            if pattern.arguments is not None:
                self._report(C.VARIANT_DATA, f"`{written}` has no data: write it without `(…)`", pattern.span)
                self._unknown_patterns(pattern.arguments)
            return
        if pattern.arguments is None:
            placeholders = ", ".join("_" for _ in fields)
            self._report(
                C.VARIANT_DATA,
                f"`{written}` has data: write `{written}({placeholders})` to ignore it",
                pattern.span,
                f"{written}({placeholders})",
            )
            return
        if len(pattern.arguments) != len(fields):
            self._report(
                C.VARIANT_DATA,
                f"`{written}` has {_plural(len(fields), 'value')}, but the pattern has {len(pattern.arguments)}",
                pattern.span,
            )
            self._unknown_patterns(pattern.arguments)
            return
        for argument, field_type in zip(pattern.arguments, fields, strict=True):
            self._pattern(argument, field_type)

    def _unknown_patterns(self, patterns: Optional[Sequence[ast.Pattern]]) -> None:
        for pattern in patterns or ():
            self._pattern(pattern, None)

    # Statements (only as far as expressions need them; the statement rules are PR 8's).

    def _statement(self, statement: ast.Statement) -> bool:
        """Types the expressions of `statement`; whether it ends the block's normal flow (`return`, …)."""
        match statement:
            case ast.LetStatement(target=target, type=annotation, value=value):
                type_ = self._value(value) if annotation is None else self._annotated(value, annotation)
                self._pattern(target, type_)
            case ast.AssignStatement(place=place, operator=operator, value=value):
                self._assignment(place, operator, value)
            case ast.ExpressionStatement(expression=expression):
                return self._statement_value(expression) == NEVER
            case ast.ForStatement():
                self._for(statement)
            case ast.WhileStatement(condition=condition, body=body):
                self._condition(condition)
                self._infer(body, None)
            case ast.ReturnStatement(value=value):
                if value is not None:
                    self.check_against(value, self._returns[-1] if self._returns else None)
                return True
            case ast.SpawnStatement(call=call):
                self._infer(call, None)
            case ast.BreakStatement() | ast.ContinueStatement():
                return True
        return False

    def _assignment(self, place: ast.Place, operator: ast.AssignOperator, value: ast.Expression) -> None:
        type_ = self._place(place)
        if operator is ast.AssignOperator.ASSIGN:
            self.check_against(value, type_)
            return
        right: Final = self._value(value, type_)
        if type_ is None or right is None:
            return
        result: Final = self._arithmetic(_ASSIGN_OPERATORS[operator], type_, right, value.span)
        if result is not None and result != type_:
            self._report(
                C.TYPE_MISMATCH,
                f"`{operator.value}` would change the type of the place from `{describe(type_)}` "
                + f"to `{describe(result)}`",
                value.span,
            )

    def _place(self, place: ast.Place) -> Optional[Type]:
        type_: Optional[Type] = None
        per_user = False
        if place.library is not None:  # A library store (§5.6): `lib.s = …`.
            owner = self._references.get(place.library)
            interface = (
                None
                if owner is None or owner.kind is not SymbolKind.IMPORT
                else self._library(owner, place.library.span)
            )
            store = None if interface is None else interface.stores.get(place.name.text)
            if store is None:
                self._skip(place.indices)  # Not a store: the statement checker's.
                return None
            type_, per_user = store.type, store.per_user
        else:
            symbol = self._references.get(place.name)
            if symbol is None or symbol.kind not in (SymbolKind.VARIABLE, SymbolKind.PARAMETER, SymbolKind.STORE):
                self._skip(place.indices)  # Other targets are the statement checker's.
                return None
            type_, per_user = symbol.type, symbol.per_user
        indices: Final = list(place.indices)
        if per_user:
            if not indices:
                return None  # The statement checker reports assigning a whole per-user store.
            self.check_against(indices.pop(0), USER)
        for index in indices:
            if type_ is None:
                self._value(index)
                continue
            type_ = self._index(type_, ast.NameReference(name=place.name, span=place.name.span), index, place.span)
        return type_

    def _for(self, statement: ast.ForStatement) -> None:
        iterable: Final = self._value(statement.iterable)
        two: Final = statement.second is not None
        first: Optional[Type] = None
        second: Optional[Type] = None
        message: Optional[str] = None
        match iterable:
            case None:
                pass
            case ListType(element=element) if not two:
                first = element
            case MapType(key=key, value=value) if two:
                first, second = key, value
            case PrimitiveType() if iterable == RANGE and not two:
                first = INT
            case ListType():
                message = f"a `{describe(iterable)}` is iterated with one variable: `for x in …`"
            case PrimitiveType() if iterable == RANGE:
                message = "a `Range` is iterated with one variable: `for i in …`"
            case MapType():
                message = "a map is iterated with two variables: `for key, value in m` (or use `m.keys()`)"
            case _:
                hint = ": use `s.chars()`" if iterable == STRING else ""
                message = f"a `{describe(iterable)}` can't be iterated{hint}"
        if message is not None:
            self._report(C.NOT_ITERABLE, message, statement.iterable.span)
        self._bind(statement.first, first)
        if statement.second is not None:
            self._bind(statement.second, second)
        self._infer(statement.body, None)


def _first_element_note(first: Type, element: ast.Expression, what: str = "element") -> str:
    if _is_none_like(element):
        return (
            f" (the first {what} sets the type `{describe(first)}`: annotate the collection with "
            + f"`{describe(OptionType(first))}` to mix values and `none`)"
        )
    return f" (the first {what} sets the type `{describe(first)}`)"


def _pattern_text(pattern: ast.BindingPattern | ast.WildcardPattern) -> str:
    return pattern.name.text if isinstance(pattern, ast.BindingPattern) else "_"


def _number_literal(expression: ast.Expression) -> Optional[int | float]:
    """The value of a number literal (`5`, `-2.5`), for the bounds of a called script's parameters."""
    match expression:
        case ast.IntLiteral(value=value) | ast.FloatLiteral(value=value):
            return value
        case ast.UnaryExpression(operator=ast.UnaryOperator.NEGATE, operand=operand):
            inner = _number_literal(operand)
            return None if inner is None else -inner
        case _:
            return None
