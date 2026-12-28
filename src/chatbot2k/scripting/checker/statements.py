"""The statement checker (spec §3.4, §3.7, §4.11, §4.14): statement rules, places and control flow.

`check_statements()` runs after `check_expressions()` and uses its types. It walks every function body and checks:

- places: only `let mutable` variables, `mutable` parameters and stores can be assigned, also element-wise
  (`xs[i] = v`); constants, functions, signals, loop variables, pattern bindings and lambda parameters can't; a
  per-user store only through an index; records are immutable (`r.x = …`);
- `break`/`continue` only inside a `for`/`while` of the same function or lambda;
- `return;` only in a function without a return type, `return value;` only in one with a return type (and in lambdas);
- code after `return`, `break` or `continue` (or after an `if`/`match`/block that always ends in one) in the same block
  is unreachable;
- a function with a return type returns a value on every path;
- an expression statement is a call (the parser refuses other expressions; building an enum variant isn't a call);
- the call rules of `calls.py` (`main` not callable, store places, `spawn` targets).

The rules of `main` are `main.py`'s; `check_script()` (`script.py`) runs all phases.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting import ast
from chatbot2k.scripting.checker.calls import CallRules
from chatbot2k.scripting.checker.declarations import DeclarationCheck
from chatbot2k.scripting.checker.expressions import ExpressionCheck
from chatbot2k.scripting.checker.inference import NEVER
from chatbot2k.scripting.checker.inference import NOTHING
from chatbot2k.scripting.checker.scopes import Symbol
from chatbot2k.scripting.checker.scopes import SymbolKind
from chatbot2k.scripting.checker.scopes import closest
from chatbot2k.scripting.checker.types import RecordType
from chatbot2k.scripting.checker.types import describe
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.diagnostics import DiagnosticCode
from chatbot2k.scripting.printer import print_expression
from chatbot2k.scripting.source import Span

C: Final = DiagnosticCode


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class StatementCheck:
    """The result of `check_statements()`."""

    diagnostics: tuple[Diagnostic, ...]  # Ordered by position.


def check_statements(
    script: ast.Script, declarations: DeclarationCheck, expressions: ExpressionCheck
) -> StatementCheck:
    return _StatementChecker(script, declarations, expressions).check()


@final
@dataclass(slots=True, kw_only=True)
class _Frame:
    """A function or lambda being walked."""

    what: str  # For messages: "`f`" or "this lambda".
    returns_value: bool
    result: str = ""  # The written return type, for messages.
    loops: int = 0  # The enclosing loops of this function or lambda.


@final
class _StatementChecker:
    def __init__(self, script: ast.Script, declarations: DeclarationCheck, expressions: ExpressionCheck) -> None:
        self._script: Final = script
        self._declarations: Final = declarations
        self._references: Final = declarations.references
        self._libraries: Final = declarations.libraries
        self._bindings: Final = declarations.bindings
        self._types: Final = expressions.types
        self._diagnostics: Final[list[Diagnostic]] = []
        self._calls: Final = CallRules(declarations, expressions, self._diagnostics)
        self._frames: Final[list[_Frame]] = []
        # How local names were declared, for the messages about assigning them.
        self._let_symbols: Final[set[Symbol]] = set()
        self._loop_symbols: Final[set[Symbol]] = set()
        self._lambda_symbols: Final[set[Symbol]] = set()

    def check(self) -> StatementCheck:
        for item in self._script.items:
            if isinstance(item, ast.FunctionDeclaration):
                self._function(item)
            elif isinstance(item, ast.ConstDeclaration):
                self._expression(item.value)
            elif isinstance(item, ast.StoreDeclaration):
                self._expression(item.initial_value)
        return StatementCheck(diagnostics=tuple(sorted(self._diagnostics, key=lambda d: (d.line, d.column))))

    def _report(self, code: DiagnosticCode, message: str, span: Span) -> None:
        self._diagnostics.append(Diagnostic.at(code, message, span))

    # Functions.

    def _function(self, function: ast.FunctionDeclaration) -> None:
        name: Final = f"`{function.name.text}`"
        return_type: Final = function.return_type
        result: Final = None if return_type is None else self._declarations.annotations.get(return_type)
        written: Final = "" if result is None else describe(result)
        self._frames.append(_Frame(what=name, returns_value=return_type is not None, result=written))
        self._block(function.body)
        self._frames.pop()
        if result is not None and self._types.get(function.body) == NOTHING:
            self._report(
                C.MISSING_RETURN,
                f"{name} must return {_a(written)} on every path: end its body with a value or `return value;`",
                function.name.span,
            )

    # Blocks and statements.

    def _block(self, block: ast.Block) -> None:
        ended_by: Optional[str] = None  # What ended the normal flow, until the unreachable code is reported.
        reported = False
        for statement in block.statements:
            if ended_by is not None and not reported:
                self._unreachable(statement.span, ended_by)
                reported = True
            self._statement(statement)
            ended_by = ended_by or self._ends_flow(statement)
        if block.value is not None:
            if ended_by is not None and not reported:
                self._unreachable(block.value.span, ended_by)
            self._expression(block.value)

    def _unreachable(self, span: Span, ended_by: str) -> None:
        self._report(C.UNREACHABLE_CODE, f"unreachable code: it comes after {ended_by}", span)

    def _ends_flow(self, statement: ast.Statement) -> Optional[str]:
        match statement:
            case ast.ReturnStatement():
                return "`return`"
            case ast.BreakStatement():
                return "`break`"
            case ast.ContinueStatement():
                return "`continue`"
            case ast.ExpressionStatement(expression=expression) if self._types.get(expression) == NEVER:
                return "code that always ends in `return`, `break` or `continue`"
            case _:
                return None

    def _statement(self, statement: ast.Statement) -> None:  # noqa: C901
        match statement:
            case ast.LetStatement(target=target, value=value):
                self._expression(value)
                if isinstance(target, ast.BindingPattern) and (symbol := self._bindings.get(target.name)):
                    self._let_symbols.add(symbol)
            case ast.AssignStatement(place=place, value=value):
                self._place(place)
                for index in place.indices:
                    self._expression(index)
                self._expression(value)
            case ast.ExpressionStatement(expression=expression):
                if isinstance(expression, ast.Call) and isinstance(expression.callee, ast.VariantReference):
                    self._report(
                        C.NOT_A_STATEMENT,
                        f"only calls can be statements: `{print_expression(expression.callee)}(…)` builds a value "
                        + "that would be unused",
                        expression.span,
                    )
                self._expression(expression)
            case ast.ForStatement(first=first, second=second, iterable=iterable, body=body):
                self._expression(iterable)
                for name in (first, second):
                    if name is not None and (symbol := self._bindings.get(name)):
                        self._loop_symbols.add(symbol)
                self._loop(body)
            case ast.WhileStatement(condition=condition, body=body):
                self._expression(condition)
                self._loop(body)
            case ast.BreakStatement() | ast.ContinueStatement():
                if not self._frames or self._frames[-1].loops == 0:
                    keyword = "break" if isinstance(statement, ast.BreakStatement) else "continue"
                    self._report(
                        C.MISPLACED_JUMP,
                        f"`{keyword}` outside a loop: it only works inside a `for` or `while` of the same function "
                        + "or lambda",
                        statement.span,
                    )
            case ast.ReturnStatement(value=value):
                self._return(statement, value)
            case ast.SpawnStatement(call=call):
                self._calls.spawn(statement)
                self._expression(call)

    def _loop(self, body: ast.Block) -> None:
        frame: Final = self._frames[-1] if self._frames else None
        if frame is not None:
            frame.loops += 1
        self._block(body)
        if frame is not None:
            frame.loops -= 1

    def _return(self, statement: ast.ReturnStatement, value: Optional[ast.Expression]) -> None:
        if value is not None:
            self._expression(value)
        if not self._frames:
            return
        frame: Final = self._frames[-1]
        if value is not None and not frame.returns_value:
            self._report(
                C.RETURN_VALUE,
                f"{frame.what} returns nothing, so `return` takes no value: write `return;` "
                + "(or declare a return type with `~>`)",
                value.span,
            )
        elif value is None and frame.returns_value:
            result = _a(frame.result) if frame.result else "a value"
            self._report(
                C.RETURN_VALUE,
                f"{frame.what} returns {result}, so `return` needs one: write `return value;`",
                statement.span,
            )

    # Places (§3.4, §4.14).

    def _place(self, place: ast.Place) -> None:
        if place.library is not None:
            owner = self._references.get(place.library)
            if owner is None:
                return  # Already reported.
            if owner.kind is SymbolKind.IMPORT:
                self._library_place(owner, place)
                return
            if owner.kind in (SymbolKind.VARIABLE, SymbolKind.PARAMETER, SymbolKind.STORE, SymbolKind.CONSTANT):
                name, field = place.library.text, place.name.text
                record = owner.type.name if isinstance(owner.type, RecordType) else "Record"
                message = (
                    f"`{name}.{field}` can't be assigned: records are immutable; build a changed copy, "
                    + f"e.g. `{record} {{ {field}: …, ..{name} }}`"
                )
            else:
                message = f"`{place.library.text}` is {owner.kind.with_article}, not an imported library"
            self._report(C.NOT_ASSIGNABLE, message, place.span)
            return
        symbol: Final = self._references.get(place.name)
        if symbol is None:
            return
        message_: Final = self._not_assignable(symbol, bool(place.indices))
        if message_ is not None:
            self._report(C.NOT_ASSIGNABLE, message_, place.span)

    def _library_place(self, owner: Symbol, place: ast.Place) -> None:
        """`lib.s = …`: only an exported store of the library can be assigned (§5.6)."""
        interface: Final = self._libraries.get(owner.library or "")
        if interface is None:
            return  # Already reported.
        name: Final = place.name.text
        written: Final = f"{owner.name}.{name}"
        store: Final = interface.stores.get(name)
        message: Optional[str] = None
        if store is not None:
            if store.per_user and not place.indices:
                message = (
                    f"`{written}` is a per-user store and can't be assigned as a whole: index it with a `User`, "
                    + f"e.g. `{written}[user] = …`"
                )
        elif name in interface.constants:
            message = f"`{written}` is a constant and can't be assigned"
        elif name in interface.item_names() or name in interface.types:
            message = f"`{written}` isn't a store and can't be assigned"
        else:
            suggestion = closest(name, interface.stores)
            message = f"the library `{owner.name}` has no exported store `{name}`" + (
                "" if suggestion is None else f": did you mean `{suggestion}`?"
            )
        if message is not None:
            self._report(C.NOT_ASSIGNABLE, message, place.span)

    def _not_assignable(self, symbol: Symbol, indexed: bool) -> Optional[str]:
        name: Final = symbol.name
        match symbol.kind:
            case SymbolKind.VARIABLE if not symbol.mutable:
                if symbol in self._loop_symbols:
                    return f"`{name}` is a loop variable and can't be assigned"
                if symbol in self._let_symbols:
                    return f"`{name}` is immutable: declare it with `let mutable {name} = …` to change it"
                return f"`{name}` is bound by a pattern and can't be assigned"
            case SymbolKind.PARAMETER if not symbol.mutable:
                if symbol in self._lambda_symbols:
                    return f"`{name}` is a lambda parameter and can't be assigned"
                written = "…" if symbol.type is None else describe(symbol.type)
                return f"the parameter `{name}` is immutable: declare it `mutable {name}: {written}` to change it"
            case SymbolKind.STORE if symbol.per_user and not indexed:
                return (
                    f"`{name}` is a per-user store and can't be assigned as a whole: index it with a `User`, "
                    + f"e.g. `{name}[user] = …`"
                )
            case SymbolKind.VARIABLE | SymbolKind.PARAMETER | SymbolKind.STORE:
                return None
            case _:
                return f"`{name}` is {symbol.kind.with_article} and can't be assigned"

    # Expressions: the blocks, lambdas and calls inside them.

    def _expression(self, expression: ast.Expression) -> None:
        match expression:
            case ast.Block():
                self._block(expression)
                return
            case ast.Lambda(parameters=parameters, body=body):
                for name in parameters:
                    symbol = self._bindings.get(name)
                    if symbol is not None:
                        self._lambda_symbols.add(symbol)
                self._frames.append(_Frame(what="this lambda", returns_value=True))
                self._expression(body)
                self._frames.pop()
                return
            case ast.Call():
                self._calls.call(expression)
            case _:
                pass
        for child in _children(expression):
            self._expression(child)


def _a(type_name: str) -> str:
    """ "a `Bool`", "an `Int`"."""
    return ("an" if type_name[:1] in "AEIOU" else "a") + f" `{type_name}`"


def _children(expression: ast.Expression) -> Iterator[ast.Expression]:  # noqa: C901
    """The expressions directly inside `expression` (not inside its blocks' statements: those are walked as such)."""
    match expression:
        case ast.FieldAccess(target=target):
            yield target
        case ast.Index(target=target, index=index):
            yield target
            yield index
        case ast.Call(callee=callee, arguments=arguments):
            yield callee
            yield from arguments
        case ast.IfExpression(condition=condition, then_block=then_block, else_branch=else_branch):
            yield condition.value if isinstance(condition, ast.LetCondition) else condition
            yield then_block
            if else_branch is not None:
                yield else_branch
        case ast.MatchExpression(scrutinee=scrutinee, arms=arms):
            yield scrutinee
            for arm in arms:
                yield arm.body
        case ast.UnaryExpression(operand=operand):
            yield operand
        case ast.BinaryExpression(left=left, right=right):
            yield left
            yield right
        case ast.ListLiteral(elements=elements):
            yield from elements
        case ast.MapLiteral(entries=entries):
            for entry in entries:
                yield entry.key
                yield entry.value
        case ast.RecordLiteral(fields=fields, base=base):
            for initializer in fields:
                yield initializer.value
            if base is not None:
                yield base
        case ast.Cast(argument=argument):
            yield argument
        case ast.StringLiteral(parts=parts):
            for part in parts:
                if isinstance(part, ast.Interpolation):
                    yield part.expression
        case _:
            pass
