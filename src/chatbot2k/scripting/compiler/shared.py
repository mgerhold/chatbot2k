"""What the compilation of one script shares: the checker's results, the built-ins, the compiled functions, the
values of constants (computed when saving, spec §5.1) and the compiled libraries it uses (§5.5).

**Libraries:** a script is compiled against the compiled forms of the libraries it imports (and the ones they import,
for UFCS). Their functions are called directly, their constants and signals are their values, and their stores are
reached through the run's stores (`Stores.library`). So a run uses the library versions its script was compiled with
(§5.5 "run snapshots"), while the stores are always live. A library's own code reaches its stores the same way: the
`LibraryRef` names the library being compiled, and is filled in once its compiled form exists.
"""

from collections.abc import Callable
from collections.abc import Mapping
from typing import TYPE_CHECKING
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting import ast
from chatbot2k.scripting.checker.scopes import Symbol
from chatbot2k.scripting.checker.script import ScriptCheck
from chatbot2k.scripting.checker.types import Type
from chatbot2k.scripting.checker.walk import Calls
from chatbot2k.scripting.compiler.analysis import FIRST_SLOT
from chatbot2k.scripting.compiler.analysis import slots
from chatbot2k.scripting.compiler.analysis import suspending_functions
from chatbot2k.scripting.runtime.errors import ScriptFailure
from chatbot2k.scripting.runtime.run import Natives
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.run import Stores
from chatbot2k.scripting.runtime.values import SignalValue
from chatbot2k.scripting.source import Span

if TYPE_CHECKING:
    from chatbot2k.scripting.compiler.code import Fn
    from chatbot2k.scripting.compiler.program import CompiledScript


@final
class LibraryRef:
    """The library being compiled; `script` is set once it's compiled (its code reaches its stores through it)."""

    __slots__ = ("script",)

    def __init__(self) -> None:
        self.script: Optional[CompiledScript] = None


def _run_stores(run: Run) -> Stores:
    return run.stores


@final
class CompileError(Exception):
    """Code the compiler can't compile yet (e.g. library calls before PR 17); reported as a diagnostic."""

    def __init__(self, message: str, span: Span) -> None:
        super().__init__(message)
        self.message: Final = message
        self.span: Final = span


@final
class Layout:
    """The slots of a frame: the names' slots and extra ones the compiler takes (e.g. for a method's receiver)."""

    def __init__(self, names: dict[Symbol, int]) -> None:
        self.names: Final = names
        self.size = FIRST_SLOT + len(names)

    def extra(self) -> int:
        self.size += 1
        return self.size - 1


@final
class FunctionCell:
    """A compiled function; `body` is filled in after compiling, so (mutually) recursive calls can refer to it."""

    __slots__ = ("body", "name", "padding", "parameter_count", "suspends")

    def __init__(self, name: str, parameter_count: int, *, suspends: bool) -> None:
        self.name: Final = name
        self.parameter_count: Final = parameter_count
        self.suspends: Final = suspends
        self.body: Fn = _not_compiled
        self.padding: list[None] = []  # The slots after the parameters.


def _not_compiled(_frame: list[object]) -> object:
    raise AssertionError("function called before it was compiled")


@final
class Shared:
    def __init__(
        self,
        script: ast.Script,
        check: ScriptCheck,
        natives: Natives,
        libraries: Optional[Mapping[str, "CompiledScript"]] = None,
        own: Optional[LibraryRef] = None,
        name: str = "",
    ) -> None:
        self.name: Final = name  # The script's (or library's) name: it owns the signals it declares.
        self.libraries: Final[Mapping[str, CompiledScript]] = {} if libraries is None else libraries
        self.own: Final = own  # Set when compiling a library.
        self.types: Final[dict[int, Type]] = {id(e): t for e, t in check.expressions.types.items()}
        self.wrapped: Final = {id(e) for e in check.expressions.wrapped}
        self.references: Final = check.declarations.references
        self.bindings: Final = check.declarations.bindings
        self.calls: Final = Calls(script, check.declarations, check.expressions)
        self.natives: Final = natives
        self.pure_store_assignments: Final = check.pure_store_assignments
        self.functions: Final = [item for item in script.items if isinstance(item, ast.FunctionDeclaration)]
        self._suspending: Final = {
            id(f) for f in suspending_functions(self.functions, self.calls, natives, self._library_suspends)
        }
        self._cells: Final[dict[tuple[int, bool], FunctionCell]] = {}
        self._initializers: Final[dict[Symbol, ast.ConstDeclaration]] = {}
        for item in script.items:
            if isinstance(item, ast.ConstDeclaration):
                symbol = check.declarations.scope.lookup_here(item.name.text)
                if symbol is not None:
                    self._initializers[symbol] = item
        self._constants: Final[dict[Symbol, object]] = {}
        self._signals: Final[dict[Symbol, SignalValue]] = {}

    def function(self, function: ast.FunctionDeclaration, *, sync: bool) -> FunctionCell:
        """The compiled function; with `sync`, its synchronous variant (for lambdas: steps without yielding)."""
        from chatbot2k.scripting.compiler.code import FunctionCompiler  # noqa: PLC0415 (cycle)

        suspends: Final = not sync and id(function) in self._suspending
        key: Final = (id(function), suspends)
        found: Final = self._cells.get(key)
        if found is not None:
            return found
        cell: Final = FunctionCell(function.name.text, len(function.parameters), suspends=suspends)
        self._cells[key] = cell
        layout: Final = Layout(slots(function, [p.name for p in function.parameters], self.bindings))
        compiler: Final = FunctionCompiler(self, function.name.text, layout, sync=not suspends)
        cell.body = compiler.function_body(function.body)
        cell.padding = [None] * (layout.size - FIRST_SLOT - len(function.parameters))
        return cell

    def _library_suspends(self, library: str, function: str) -> bool:
        return self.libraries[library].cell(function, sync=False).suspends

    def library_cell(self, library: str, function: str, *, sync: bool) -> FunctionCell:
        """A function of a compiled library; with `sync`, its synchronous variant."""
        return self.libraries[library].cell(function, sync=sync)

    def stores(self, library: Optional[str]) -> Callable[[Run], Stores]:
        """How code reaches the stores of a library (`None`: the script's own stores)."""
        if library is None:
            own: Final = self.own
            if own is None:
                return _run_stores

            def own_stores(run: Run) -> Stores:
                if own.script is None:
                    raise AssertionError("a library's store used before the library was compiled")
                return run.stores.library(own.script)

            return own_stores
        compiled: Final = self.libraries[library]
        return lambda run: run.stores.library(compiled)

    def evaluate(self, expression: ast.Expression, what: str) -> object:
        """Computes an initializer (a constant's or a store's initial value) now, when saving."""
        from chatbot2k.scripting.compiler.code import FunctionCompiler  # noqa: PLC0415 (cycle)

        layout: Final = Layout(slots(expression, [], self.bindings))
        compiler: Final = FunctionCompiler(self, what, layout, sync=True)
        body: Final = compiler.function_body(expression)
        frame: Final[list[object]] = [Run(), None, *([None] * (layout.size - FIRST_SLOT))]
        return body(frame)

    def constant(self, symbol: Symbol) -> object:
        """The constant's value; raises the `ScriptFailure` of its initializer (computed once)."""
        if symbol not in self._constants:
            declaration = self._initializers[symbol]
            try:
                self._constants[symbol] = self.evaluate(declaration.value, declaration.name.text)
            except ScriptFailure as failure:
                self._constants[symbol] = failure
        value: Final = self._constants[symbol]
        if isinstance(value, ScriptFailure):
            raise value
        return value

    def try_constant(self, symbol: Symbol) -> Optional[ScriptFailure]:
        """Computes a constant; the failure if it fails (a constant using a failing one fails with the same error)."""
        try:
            self.constant(symbol)
        except ScriptFailure as failure:
            return failure
        return None

    def signal(self, symbol: Symbol) -> SignalValue:
        if symbol not in self._signals:
            self._signals[symbol] = SignalValue(symbol.name, self.name)
        return self._signals[symbol]
