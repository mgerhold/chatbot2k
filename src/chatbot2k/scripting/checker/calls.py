"""Call rules that the expression checker leaves to the statement checker (spec §4.11, §5.2, §5.7, §6.3.6).

The expression checker types every call (arguments against parameters, trailing `T?` left out, built-in defaults,
UFCS through the script's functions after the built-in methods). This module adds the rules about *what* is called:

- `main` can't be called by the script's own code (plainly, by UFCS or with `spawn`);
- the first argument of a `store.*` helper is a store place: `s`, `lib.s`, `points[user]` or `lib.points[user]`;
- `spawn` takes a call of a function (own, library, built-in or `scripts.<name>`), not a method of a value or an enum
  variant.
"""

from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting import ast
from chatbot2k.scripting.catalogue.functions import NAMESPACE_FUNCTIONS
from chatbot2k.scripting.catalogue.methods import method as find_method
from chatbot2k.scripting.catalogue.signatures import ParameterMode
from chatbot2k.scripting.checker.declarations import DeclarationCheck
from chatbot2k.scripting.checker.declarations import LibraryStore
from chatbot2k.scripting.checker.expressions import ExpressionCheck
from chatbot2k.scripting.checker.main import MAIN
from chatbot2k.scripting.checker.scopes import Symbol
from chatbot2k.scripting.checker.scopes import SymbolKind
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.diagnostics import DiagnosticCode
from chatbot2k.scripting.printer import print_expression

C: Final = DiagnosticCode

_STORE_NAMESPACE: Final = "store"
_UNKNOWN: Final = object()  # A library that isn't known (already reported).
_STORE_PLACES: Final = "`count`, `points[user]`, `lib.count` or `lib.points[user]`"


@final
class CallRules:
    def __init__(
        self, declarations: DeclarationCheck, expressions: ExpressionCheck, diagnostics: list[Diagnostic]
    ) -> None:
        self._references: Final = declarations.references
        self._libraries: Final = declarations.libraries
        self._types: Final = expressions.types
        self._diagnostics: Final = diagnostics
        main: Final = declarations.scope.lookup_here(MAIN)
        self._main: Final = main if main is not None and main.kind is SymbolKind.FUNCTION else None

    def _symbol(self, expression: ast.Expression) -> Optional[Symbol]:
        if isinstance(expression, ast.NameReference):
            return self._references.get(expression.name)
        return None

    def _special(self, expression: ast.Expression) -> Optional[Symbol]:
        """The namespace or import alias that `expression` names, if it does."""
        symbol: Final = self._symbol(expression)
        if symbol is not None and symbol.kind in (SymbolKind.NAMESPACE, SymbolKind.IMPORT):
            return symbol
        return None

    def call(self, call: ast.Call) -> None:
        callee: Final = call.callee
        if self._calls_main(callee):
            self._diagnostics.append(
                Diagnostic.at(
                    C.MAIN_CALLED,
                    "`main` is the script's entry point and can't be called by its own code: move the shared code "
                    + "into another function",
                    callee.span,
                )
            )
            return
        if isinstance(callee, ast.FieldAccess):
            namespace = self._special(callee.target)
            if namespace is not None and namespace.kind is SymbolKind.NAMESPACE and namespace.name == _STORE_NAMESPACE:
                self._store_helper(callee.field.text, call)

    def _calls_main(self, callee: ast.Expression) -> bool:
        if self._main is None:
            return False
        if isinstance(callee, ast.NameReference):
            return self._references.get(callee.name) is self._main
        if isinstance(callee, ast.FieldAccess) and callee.field.text == MAIN and self._special(callee.target) is None:
            receiver = self._types.get(callee.target)  # UFCS: `x.main()` means `main(x)`.
            return receiver is not None and find_method(receiver, MAIN) is None
        return False

    def _store_helper(self, name: str, call: ast.Call) -> None:
        function: Final = NAMESPACE_FUNCTIONS[_STORE_NAMESPACE].get(name)
        if function is None or not call.arguments:
            return  # Reported by the expression checker.
        parameters: Final = function.signature.parameters
        if not parameters or parameters[0].mode is not ParameterMode.STORE_PLACE:
            return
        argument: Final = call.arguments[0]
        if self._is_store_place(argument):
            return
        symbol: Final = self._symbol(argument)
        if symbol is not None and symbol.kind is SymbolKind.STORE and symbol.per_user:
            return  # A whole per-user store: reported by the expression checker.
        what: Final = (
            f": `{symbol.name}` is {symbol.kind.with_article} here"
            if symbol is not None and symbol.kind is not SymbolKind.STORE
            else ""
        )
        self._diagnostics.append(
            Diagnostic.at(
                C.NOT_A_STORE_PLACE,
                f"the first argument of `store.{name}` must be a store place ({_STORE_PLACES}){what}",
                argument.span,
            )
        )

    def _is_store_place(self, argument: ast.Expression) -> bool:
        match argument:
            case ast.NameReference():
                symbol = self._symbol(argument)
                return symbol is not None and symbol.kind is SymbolKind.STORE and not symbol.per_user
            case ast.Index(target=ast.NameReference() as target):
                symbol = self._symbol(target)
                return symbol is not None and symbol.kind is SymbolKind.STORE and symbol.per_user
            case ast.FieldAccess(target=target, field=field, optional=False):  # `lib.s`.
                store = self._library_store(target, field)
                return store is _UNKNOWN or (isinstance(store, LibraryStore) and not store.per_user)
            case ast.Index(target=ast.FieldAccess(target=target, field=field, optional=False)):  # `lib.points[user]`.
                store = self._library_store(target, field)
                return store is _UNKNOWN or (isinstance(store, LibraryStore) and store.per_user)
            case _:
                return False

    def _library_store(self, target: ast.Expression, field: ast.Name) -> Optional[LibraryStore | object]:
        """The library store `lib.field`; `_UNKNOWN` if the library isn't known (already reported); `None` if it
        isn't a library store."""
        special: Final = self._special(target)
        if special is None or special.kind is not SymbolKind.IMPORT:
            return None
        interface: Final = self._libraries.get(special.library or "")
        if interface is None:
            return _UNKNOWN
        return interface.stores.get(field.text)

    def spawn(self, statement: ast.SpawnStatement) -> None:
        callee: Final = statement.call.callee
        message: Optional[str] = None
        match callee:
            case ast.VariantReference():
                message = f"`spawn` starts a function, but `{print_expression(callee)}(…)` builds a value"
            case ast.FieldAccess(target=target) if self._special(target) is None:
                receiver = self._types.get(target)
                if receiver is not None and find_method(receiver, callee.field.text) is not None:
                    message = (
                        f"`spawn` can't start the method `{callee.field.text}` of a value: methods of built-in types "
                        + "don't wait and have no effect, so there is nothing to run on its own"
                    )
            case _:
                pass
        if message is not None:
            self._diagnostics.append(Diagnostic.at(C.INVALID_SPAWN, message, callee.span))
