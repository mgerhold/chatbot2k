"""Helpers of the later checker phases (PR 9): walking the syntax tree and finding out what a call calls.

`descendants()` yields every node below a node (expressions, statements, patterns, places, types, names), so a phase
can look for the nodes it cares about without a visitor per node class. `Calls.target()` tells what a `Call` calls: a
built-in function, a method of a built-in type, one of the script's functions (plainly or by UFCS), a library
function, another script (`scripts.<name>`) or an enum variant.
"""

from collections.abc import Callable
from collections.abc import Iterator
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import fields
from dataclasses import is_dataclass
from enum import StrEnum
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting import ast
from chatbot2k.scripting.catalogue.functions import FREE_FUNCTIONS
from chatbot2k.scripting.catalogue.functions import BuiltinFunction
from chatbot2k.scripting.catalogue.functions import namespace_function
from chatbot2k.scripting.catalogue.methods import Method
from chatbot2k.scripting.catalogue.methods import method as find_method
from chatbot2k.scripting.checker.declarations import DeclarationCheck
from chatbot2k.scripting.checker.declarations import LibraryFunction
from chatbot2k.scripting.checker.declarations import ufcs_library_function
from chatbot2k.scripting.checker.expressions import ExpressionCheck
from chatbot2k.scripting.checker.inference import accepts
from chatbot2k.scripting.checker.scopes import Symbol
from chatbot2k.scripting.checker.scopes import SymbolKind
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.checker.types import OptionType
from chatbot2k.scripting.checker.types import RecordType
from chatbot2k.scripting.checker.types import Type

SCRIPTS_NAMESPACE: Final = "scripts"
SCRIPTS_CALL: Final = "call"  # `scripts.call(name)`: the built-in; every other `scripts.<name>` is a script.


def descendants(node: object, skip: Optional[Callable[[object], bool]] = None) -> Iterator[object]:
    """Every syntax tree node below `node`, depth first in source order; the insides of nodes for which `skip` is true
    aren't entered (the nodes themselves are yielded)."""
    for field in fields(node):  # pyright: ignore[reportArgumentType]
        value: object = getattr(node, field.name)
        children: tuple[object, ...] = value if isinstance(value, tuple) else (value,)  # pyright: ignore[reportUnknownVariableType]
        for child in children:
            if not is_dataclass(child) or type(child).__module__ != ast.__name__:
                continue
            if isinstance(child, ast.Layout | ast.Comment):
                continue
            yield child
            if skip is None or not skip(child):
                yield from descendants(child, skip)


def is_lambda(node: object) -> bool:
    return isinstance(node, ast.Lambda)


@final
class CallKind(StrEnum):
    BUILTIN = "built-in function"  # A namespace function or a free built-in (`log`).
    METHOD = "method"  # A method of a built-in type (always pure).
    FUNCTION = "function"  # One of the script's functions, called plainly or by UFCS.
    LIBRARY = "library function"  # `lib.f(…)`, or UFCS on a library's type.
    SCRIPT = "script"  # `scripts.<name>(…)`.
    VARIANT = "variant"  # `Enum::Variant(…)` builds a value.
    UNKNOWN = "unknown"  # Already reported, or not resolvable yet.


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class CallTarget:
    kind: CallKind
    builtin: Optional[BuiltinFunction] = None
    function: Optional[ast.FunctionDeclaration] = None
    method: Optional[Method] = None
    library: Optional[str] = None  # For a library function: the library's name.
    library_function: Optional[LibraryFunction] = None  # `None` if it isn't known (already reported).


_UNKNOWN: Final = CallTarget(kind=CallKind.UNKNOWN)


@final
class Calls:
    """Resolves calls with the results of the earlier phases."""

    def __init__(self, script: ast.Script, declarations: DeclarationCheck, expressions: ExpressionCheck) -> None:
        self._references: Final = declarations.references
        self._scope: Final = declarations.scope
        self._types: Final = expressions.types
        self._libraries: Final = declarations.libraries
        self.functions: Final[Mapping[ast.Name, ast.FunctionDeclaration]] = {
            item.name: item for item in script.items if isinstance(item, ast.FunctionDeclaration)
        }

    def symbol(self, expression: ast.Expression) -> Optional[Symbol]:
        if isinstance(expression, ast.NameReference):
            return self._references.get(expression.name)
        return None

    def _function(self, symbol: Symbol) -> Optional[ast.FunctionDeclaration]:
        if symbol.kind is not SymbolKind.FUNCTION or symbol.declaration is None:
            return None
        return self.functions.get(symbol.declaration)

    @staticmethod
    def _takes(symbol: Symbol, receiver: Type) -> bool:
        """Whether the function's first parameter accepts the receiver (UFCS, as the expression checker decides)."""
        signature: Final = symbol.signature
        if signature is None or not signature.parameters:
            return False
        first: Final = signature.parameters[0]
        return first is None or accepts(receiver, first)

    def target(self, call: ast.Call) -> CallTarget:  # noqa: PLR0911
        callee: Final = call.callee
        match callee:
            case ast.VariantReference():
                return CallTarget(kind=CallKind.VARIANT)
            case ast.NameReference(name=name):
                symbol = self._references.get(name)
                if symbol is None:
                    return _UNKNOWN
                function = self._function(symbol)
                if function is not None:
                    return CallTarget(kind=CallKind.FUNCTION, function=function)
                if symbol.kind is SymbolKind.BUILTIN_FUNCTION and name.text in FREE_FUNCTIONS:
                    return CallTarget(kind=CallKind.BUILTIN, builtin=FREE_FUNCTIONS[name.text])
                return _UNKNOWN
            case ast.FieldAccess(target=target, field=field):
                owner = self.symbol(target)
                if owner is not None and owner.kind is SymbolKind.NAMESPACE:
                    if owner.name == SCRIPTS_NAMESPACE:
                        return CallTarget(kind=CallKind.SCRIPT)
                    builtin = namespace_function(owner.name, field.text)
                    return _UNKNOWN if builtin is None else CallTarget(kind=CallKind.BUILTIN, builtin=builtin)
                if owner is not None and owner.kind is SymbolKind.IMPORT:
                    interface = self._libraries.get(owner.library or "")
                    return CallTarget(
                        kind=CallKind.LIBRARY,
                        library=owner.library,
                        library_function=None if interface is None else interface.functions.get(field.text),
                    )
                receiver = self._types.get(target)
                if receiver is None:
                    return _UNKNOWN
                if callee.optional and isinstance(receiver, OptionType):
                    receiver = receiver.inner
                found = find_method(receiver, field.text)
                if found is not None:
                    return CallTarget(kind=CallKind.METHOD, method=found)
                symbol = self._scope.lookup_here(field.text)  # UFCS (§4.11).
                function = None if symbol is None else self._function(symbol)
                if function is not None and symbol is not None and self._takes(symbol, receiver):
                    return CallTarget(kind=CallKind.FUNCTION, function=function)
                library_function = ufcs_library_function(receiver, field.text, self._libraries)
                if library_function is not None and isinstance(receiver, RecordType | EnumType):
                    return CallTarget(
                        kind=CallKind.LIBRARY, library=receiver.library, library_function=library_function
                    )
                if function is not None:  # It doesn't take the receiver: reported by the expression checker.
                    return CallTarget(kind=CallKind.FUNCTION, function=function)
                return _UNKNOWN
            case _:
                return _UNKNOWN
