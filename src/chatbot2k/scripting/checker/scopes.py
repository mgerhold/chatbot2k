"""Symbols, scopes and name resolution in function bodies and initializers (spec §4.14).

Values live in nested scopes: the built-in scope (namespaces and free built-in functions), the script's top-level scope
(functions, constants, stores, signals, import aliases; any order), and one scope per parameter list (also of a
lambda), block, loop iteration, `match` arm and `if let` (its bindings are visible in the `then` block only).
Shadowing reaches everything except namespaces, whose names can't be declared at all: a local may hide a top-level
name, also in the same block; the new name is visible from the next statement on.

`BodyResolver` walks function bodies and initializers, declares locals and records which symbol each name refers to.
Types aren't checked here (that's the expression and statement checker's job); annotations are resolved through the
`resolve_type` callback, so a local that shadows an import alias also hides `alias.Type`.
"""

import difflib
from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import MutableMapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting import ast
from chatbot2k.scripting.checker.names import NAMESPACES
from chatbot2k.scripting.checker.names import WILDCARD
from chatbot2k.scripting.checker.names import NameKind
from chatbot2k.scripting.checker.names import check_name
from chatbot2k.scripting.checker.names import check_not_namespace
from chatbot2k.scripting.checker.types import Type
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.diagnostics import DiagnosticCode


@final
class SymbolKind(StrEnum):
    VARIABLE = "variable"  # `let`, loop variables, pattern bindings.
    PARAMETER = "parameter"
    FUNCTION = "function"
    CONSTANT = "constant"
    STORE = "store"
    SIGNAL = "signal"
    IMPORT = "import alias"
    NAMESPACE = "namespace"
    BUILTIN_FUNCTION = "built-in function"

    @property
    def with_article(self) -> str:
        """ "a function", "an import alias"."""
        return ("an " if self.value[0] in "aeiou" else "a ") + self.value


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class FunctionSignature:
    """The resolved types of a function's parameters (`None` where a type couldn't be resolved) and its result."""

    parameters: tuple[Optional[Type], ...]
    return_type: Optional[Type]  # `None` without `~>` (or if it couldn't be resolved).


@final
class Symbol:
    """A declared value name. Compares by identity: two declarations of the same name are different symbols.

    `type` is the declared type where the declaration has one (constants, stores, annotated locals); later phases fill
    in inferred types.
    """

    __slots__ = ("declaration", "kind", "library", "mutable", "name", "per_user", "signature", "type")

    def __init__(
        self,
        kind: SymbolKind,
        name: str,
        *,
        declaration: Optional[ast.Name] = None,
        mutable: bool = False,
        library: Optional[str] = None,
        per_user: bool = False,
    ) -> None:
        self.kind: Final = kind
        self.name: Final = name
        self.declaration: Final = declaration  # `None` for built-ins.
        self.mutable: Final = mutable  # `let mutable`, `mutable` parameters.
        self.library: Final = library  # For import aliases: the imported library's name.
        self.per_user: Final = per_user  # A `per User` store: one value per user (§5.6).
        self.type: Optional[Type] = None
        self.signature: Optional[FunctionSignature] = None  # For functions.

    def __repr__(self) -> str:
        return f"Symbol({self.kind.value} {self.name})"


@final
class Scope:
    def __init__(self, parent: Optional["Scope"] = None) -> None:
        self.parent: Final = parent
        self._symbols: Final[dict[str, Symbol]] = {}

    def declare(self, symbol: Symbol) -> None:
        """Declares `symbol`; a symbol of the same name in this scope or an outer one is shadowed."""
        self._symbols[symbol.name] = symbol

    def lookup_here(self, name: str) -> Optional[Symbol]:
        return self._symbols.get(name)

    def lookup(self, name: str) -> Optional[Symbol]:
        scope: Optional[Scope] = self
        while scope is not None:
            symbol = scope._symbols.get(name)
            if symbol is not None:
                return symbol
            scope = scope.parent
        return None

    def visible_names(self) -> set[str]:
        names: Final[set[str]] = set()
        scope: Optional[Scope] = self
        while scope is not None:
            names.update(scope._symbols)
            scope = scope.parent
        return names

    def child(self) -> "Scope":
        return Scope(self)


def builtin_scope(free_functions: Iterable[str]) -> Scope:
    """The outermost scope: the built-in namespaces and free built-in functions (`log`)."""
    scope: Final = Scope()
    for name in sorted(NAMESPACES):
        scope.declare(Symbol(SymbolKind.NAMESPACE, name))
    for name in free_functions:
        scope.declare(Symbol(SymbolKind.BUILTIN_FUNCTION, name))
    return scope


def closest(name: str, candidates: Iterable[str]) -> Optional[str]:
    """The candidate most similar to `name`, for "did you mean" suggestions."""
    matches: Final = difflib.get_close_matches(name, sorted(candidates), n=1, cutoff=0.6)
    return matches[0] if matches else None


type TypeResolver = Callable[[ast.TypeExpression, Scope], Optional[Type]]


@final
class BodyResolver:
    """Resolves the names in function bodies and initializers; reports unknown names and invalid local names."""

    def __init__(
        self,
        *,
        resolve_type: TypeResolver,
        references: MutableMapping[ast.Name, Symbol],
        annotations: MutableMapping[ast.TypeExpression, Type],
        diagnostics: list[Diagnostic],
        bindings: Optional[MutableMapping[ast.Name, Symbol]] = None,
    ) -> None:
        self._resolve_type: Final = resolve_type
        self._references: Final = references
        self._bindings: Final[MutableMapping[ast.Name, Symbol]] = {} if bindings is None else bindings
        self._annotations: Final = annotations
        self._diagnostics: Final = diagnostics
        self._collected: Optional[list[Symbol]] = None

    # Entry points.

    def function(self, function: ast.FunctionDeclaration, top_level: Scope) -> None:
        scope: Final = top_level.child()
        self._declare_bindings(
            [(parameter.name, parameter.mutable) for parameter in function.parameters],
            scope,
            SymbolKind.PARAMETER,
            "parameter",
            "parameter list",
        )
        self._block_contents(function.body, scope.child())

    def initializer(self, expression: ast.Expression, top_level: Scope) -> list[Symbol]:
        """Resolves a constant or store initializer; returns the symbols it refers to, in order."""
        collected: Final[list[Symbol]] = []
        self._collected = collected
        try:
            self.expression(expression, top_level)
        finally:
            self._collected = None
        return collected

    # Statements.

    def _block_contents(self, block: ast.Block, scope: Scope) -> None:
        for statement in block.statements:
            self._statement(statement, scope)
        if block.value is not None:
            self.expression(block.value, scope)

    def _statement(self, statement: ast.Statement, scope: Scope) -> None:
        match statement:
            case ast.LetStatement(mutable=mutable, target=target, type=type_, value=value):
                self.expression(value, scope)  # The initializer still sees the shadowed name.
                if type_ is not None:
                    self._type(type_, scope)
                self._bind_pattern(target, scope, mutable=mutable)
            case ast.AssignStatement(place=place, value=value):
                if place.library is not None:
                    self._reference(place.library, scope)
                else:
                    self._reference(place.name, scope)
                for index in place.indices:
                    self.expression(index, scope)
                self.expression(value, scope)
            case ast.ExpressionStatement(expression=expression):
                self.expression(expression, scope)
            case ast.ForStatement(first=first, second=second, iterable=iterable, body=body):
                self.expression(iterable, scope)
                iteration: Final = scope.child()  # Fresh for each iteration.
                variables: Final = [(first, False)] if second is None else [(first, False), (second, False)]
                self._declare_bindings(variables, iteration, SymbolKind.VARIABLE, "variable", "loop")
                self._block_contents(body, iteration.child())
            case ast.WhileStatement(condition=condition, body=body):
                self.expression(condition, scope)
                self._block_contents(body, scope.child())
            case ast.ReturnStatement(value=value):
                if value is not None:
                    self.expression(value, scope)
            case ast.SpawnStatement(call=call):
                self.expression(call, scope)
            case ast.BreakStatement() | ast.ContinueStatement():
                pass

    def _declare_bindings(
        self, bindings: list[tuple[ast.Name, bool]], scope: Scope, kind: SymbolKind, what: str, where: str
    ) -> None:
        """Declares the names bound together (one parameter list, pattern or loop header) in `scope`."""
        seen: Final[dict[str, ast.Name]] = {}
        for name, mutable in bindings:
            diagnostic = check_name(name, NameKind.VALUE, what, wildcard=True) or check_not_namespace(name, what)
            if diagnostic is not None:
                self._diagnostics.append(diagnostic)
                continue
            if name.text == WILDCARD:
                continue  # Binds nothing.
            earlier = seen.get(name.text)
            if earlier is not None:
                self._diagnostics.append(
                    Diagnostic.at(
                        DiagnosticCode.DUPLICATE_BINDING,
                        f"`{name.text}` is bound twice in the same {where} (first on line {earlier.span.start.line})",
                        name.span,
                    )
                )
                continue
            seen[name.text] = name
            symbol = Symbol(kind, name.text, declaration=name, mutable=mutable)
            self._bindings[name] = symbol
            scope.declare(symbol)

    # Expressions.

    def expression(self, expression: ast.Expression, scope: Scope) -> None:
        match expression:
            case ast.NameReference(name=name):
                self._reference(name, scope)
            case ast.FieldAccess(target=target):
                self.expression(target, scope)  # The field needs the target's type: checked later.
            case ast.Index(target=target, index=index):
                self.expression(target, scope)
                self.expression(index, scope)
            case ast.Call(callee=callee, arguments=arguments):
                self.expression(callee, scope)
                for argument in arguments:
                    self.expression(argument, scope)
            case ast.Block():
                self._block_contents(expression, scope.child())
            case ast.IfExpression(condition=condition, then_block=then_block, else_branch=else_branch):
                then_scope = scope.child()
                if isinstance(condition, ast.LetCondition):
                    # `if let p = v { … }`: the bindings are visible in the `then` block only.
                    self.expression(condition.value, scope)
                    self._bind_pattern(condition.pattern, then_scope, mutable=False)
                else:
                    self.expression(condition, scope)
                self._block_contents(then_block, then_scope.child())
                if else_branch is not None:
                    self.expression(else_branch, scope)
            case ast.MatchExpression(scrutinee=scrutinee, arms=arms):
                self.expression(scrutinee, scope)
                for arm in arms:
                    arm_scope = scope.child()  # The arm's bindings are visible in its body only.
                    self._bind_pattern(arm.pattern, arm_scope, mutable=False)
                    self.expression(arm.body, arm_scope)
            case ast.Lambda(parameters=parameters, body=body):
                lambda_scope = scope.child()
                self._declare_bindings(
                    [(parameter, False) for parameter in parameters],
                    lambda_scope,
                    SymbolKind.PARAMETER,
                    "parameter",
                    "parameter list",
                )
                self.expression(body, lambda_scope)
            case ast.UnaryExpression(operand=operand):
                self.expression(operand, scope)
            case ast.BinaryExpression(left=left, right=right):
                self.expression(left, scope)
                self.expression(right, scope)
            case ast.ListLiteral(elements=elements):
                for element in elements:
                    self.expression(element, scope)
            case ast.MapLiteral(entries=entries):
                for entry in entries:
                    self.expression(entry.key, scope)
                    self.expression(entry.value, scope)
            case ast.RecordLiteral(library=library, fields=fields, base=base):
                # The record's type name and its field names need types: checked with expressions.
                if library is not None:
                    self._library(library, scope)
                for initializer in fields:
                    self.expression(initializer.value, scope)
                if base is not None:
                    self.expression(base, scope)
            case ast.Cast(type=type_, argument=argument):
                self._type(type_, scope)
                self.expression(argument, scope)
            case ast.StringLiteral(parts=parts):
                for part in parts:
                    if isinstance(part, ast.Interpolation):
                        self.expression(part.expression, scope)
            case ast.VariantReference(library=library):  # Type and variant names: checked with expressions.
                if library is not None:
                    self._library(library, scope)
            case ast.IntLiteral() | ast.FloatLiteral() | ast.DurationLiteral() | ast.BoolLiteral() | ast.NoneLiteral():
                pass

    def _bind_pattern(self, pattern: ast.Pattern, scope: Scope, *, mutable: bool) -> None:
        bindings: Final[list[tuple[ast.Name, bool]]] = []
        _collect_bindings(pattern, bindings, mutable=mutable)
        self._declare_bindings(bindings, scope, SymbolKind.VARIABLE, "variable", "pattern")
        for library in _pattern_libraries(pattern):
            self._library(library, scope)

    def _library(self, name: ast.Name, scope: Scope) -> None:
        """The library of `lib.Type { … }` or `lib.Enum::Variant`; whether it's an import alias is checked later."""
        symbol: Final = scope.lookup(name.text)
        if symbol is None:
            self._diagnostics.append(
                Diagnostic.at(
                    DiagnosticCode.UNKNOWN_LIBRARY,
                    f"unknown library `{name.text}`: import it first (`import {name.text};`)",
                    name.span,
                )
            )
            return
        self._references[name] = symbol

    def _reference(self, name: ast.Name, scope: Scope) -> None:
        if name.text == WILDCARD:
            self._diagnostics.append(
                Diagnostic.at(DiagnosticCode.WILDCARD_READ, "`_` is the wildcard and can't be read", name.span)
            )
            return
        symbol: Final = scope.lookup(name.text)
        if symbol is None:
            suggestion = closest(name.text, scope.visible_names())
            message = f"unknown name `{name.text}`"
            if suggestion is not None:
                message += f": did you mean `{suggestion}`?"
            self._diagnostics.append(Diagnostic.at(DiagnosticCode.UNKNOWN_NAME, message, name.span, suggestion))
            return
        self._references[name] = symbol
        if self._collected is not None:
            self._collected.append(symbol)

    def _type(self, type_: ast.TypeExpression, scope: Scope) -> None:
        resolved: Final = self._resolve_type(type_, scope)
        if resolved is not None:
            self._annotations[type_] = resolved


def _pattern_libraries(pattern: ast.Pattern) -> list[ast.Name]:
    match pattern:
        case ast.VariantPattern(library=library, arguments=arguments):
            nested = [name for argument in arguments or () for name in _pattern_libraries(argument)]
            return nested if library is None else [library, *nested]
        case ast.AlternativePattern(alternatives=alternatives):
            return [name for alternative in alternatives for name in _pattern_libraries(alternative)]
        case _:
            return []


def _collect_bindings(pattern: ast.Pattern, into: list[tuple[ast.Name, bool]], *, mutable: bool) -> None:
    match pattern:
        case ast.BindingPattern(name=name):
            into.append((name, mutable))
        case ast.VariantPattern(arguments=arguments):
            for argument in arguments or ():
                _collect_bindings(argument, into, mutable=mutable)
        case (
            # Alternatives bind no names (the parser reports bindings in them).
            ast.AlternativePattern()
            | ast.WildcardPattern()
            | ast.IntPattern()
            | ast.StringPattern()
            | ast.BoolPattern()
            | ast.RangePattern()
        ):
            pass
