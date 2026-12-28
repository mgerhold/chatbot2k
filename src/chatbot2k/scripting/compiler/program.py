"""Compiling a checked script and running its functions (spec §7.1 steps 3 and 4, §7.2).

`compile_script()` runs when saving and at startup: it computes the constants and the stores' initial values (a
failing initializer is a save-time error) and compiles every function into closures. `CompiledScript.run()` runs
`main` (or another function) with a `Run`.
"""

import sys
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting import ast
from chatbot2k.scripting.checker.script import ScriptCheck
from chatbot2k.scripting.checker.types import Type
from chatbot2k.scripting.compiler.shared import CompileError
from chatbot2k.scripting.compiler.shared import FunctionCell
from chatbot2k.scripting.compiler.shared import LibraryRef
from chatbot2k.scripting.compiler.shared import Shared
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.diagnostics import DiagnosticCode
from chatbot2k.scripting.runtime.errors import ScriptFailure
from chatbot2k.scripting.runtime.run import Natives
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.values import NONE
from chatbot2k.scripting.runtime.values import SignalValue
from chatbot2k.scripting.source import Span

# Each level of script function calls takes a few Python frames; the call depth limit (§7.3) must be reached first.
_RECURSION_LIMIT: Final = 10_000


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class CompiledScript:
    name: str
    functions: Mapping[str, FunctionCell]  # Every function of the script, by name.
    constants: Mapping[str, object]  # The computed constants, by name.
    store_initial_values: Mapping[str, object]  # Each store's initial value, by name.
    store_types: Mapping[str, Type] = field(default_factory=dict[str, Type])  # Each store's type (of a user's value).
    per_user_stores: frozenset[str] = frozenset()  # The names of the `per User` stores.
    signals: Mapping[str, SignalValue] = field(default_factory=dict[str, SignalValue])  # For stored signals.
    # A function's compiled form by name, with `sync` its synchronous variant (for lambdas of importers, §5.5).
    variant: Optional[Callable[[str, bool], FunctionCell]] = None

    def cell(self, function: str, *, sync: bool) -> FunctionCell:
        if self.variant is None:
            return self.functions[function]
        return self.variant(function, sync)

    async def run(self, run: Run, arguments: Sequence[object] = (), function: str = "main") -> object:
        """Runs `function` (by default `main`) with `arguments` (omitted trailing optional ones are `none`) and returns
        its value. A bug fails the run with a `ScriptFailure` naming the script, the position and the call chain."""
        cell: Final = self.functions[function]
        omitted: Final = [NONE] * (cell.parameter_count - len(arguments))
        frame: Final = [run, None, *arguments, *omitted, *cell.padding]
        if sys.getrecursionlimit() < _RECURSION_LIMIT:
            sys.setrecursionlimit(_RECURSION_LIMIT)
        try:
            # Synchronous code (without loops) has no yield point. A run that holds a slot of the concurrency cap
            # (`supervise_run`) lets the event loop run once before it starts, so other runs queue for the slots:
            # otherwise all runs started at the same moment would run back to back without a break.
            await run.pause()
            result = cell.body(frame)
            return (await result) if cell.suspends else result  # pyright: ignore[reportGeneralTypeIssues]
        except ScriptFailure as failure:
            failure.script = self.name
            if failure.function is None:
                failure.function = function
            raise
        except RecursionError:  # Only if Python's own limit comes before the call depth limit.
            failure = ScriptFailure("The script is nested too deeply.")
            failure.script = self.name
            raise failure from None


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class CompileResult:
    script: Optional[CompiledScript]  # `None` if there are diagnostics.
    diagnostics: tuple[Diagnostic, ...]


def compile_script(  # noqa: PLR0913
    name: str,
    script: ast.Script,
    check: ScriptCheck,
    natives: Natives,
    libraries: Optional[Mapping[str, CompiledScript]] = None,
    *,
    library: bool = False,
) -> CompileResult:
    """Computes constants and store initial values and compiles the functions of a script that checked cleanly, against
    the compiled `libraries` it uses (by name: those it imports and the ones they import). With `library`, the script
    is a library: its code reaches its stores as a library's (see `shared`)."""
    if check.diagnostics:
        raise ValueError("only a script without errors can be compiled")
    own: Final = LibraryRef() if library else None
    shared: Final = Shared(script, check, natives, libraries, own, name)
    diagnostics: Final[list[Diagnostic]] = []
    constants: Final[dict[str, object]] = {}
    initial_values: Final[dict[str, object]] = {}
    store_types: Final[dict[str, Type]] = {}
    per_user_stores: Final[set[str]] = set()
    signals: Final[dict[str, SignalValue]] = {}
    reported: Final[set[int]] = set()  # A constant that uses a failing one fails with the same error: report it once.
    for item in script.items:
        match item:
            case ast.ConstDeclaration(name=item_name):
                symbol = check.declarations.scope.lookup_here(item_name.text)
                if not (symbol is not None):
                    raise AssertionError
                failure = shared.try_constant(symbol)
                if failure is not None and id(failure) not in reported:
                    reported.add(id(failure))
                    diagnostics.append(_failed(f"the constant `{item_name.text}`", failure, item.value.span))
                elif failure is None and not diagnostics:
                    constants[item_name.text] = shared.constant(symbol)
            case ast.StoreDeclaration(name=item_name, initial_value=value):
                store = check.declarations.scope.lookup_here(item_name.text)
                if not (store is not None and store.type is not None):
                    raise AssertionError
                store_types[item_name.text] = store.type
                if store.per_user:
                    per_user_stores.add(item_name.text)
                try:
                    initial_values[item_name.text] = shared.evaluate(value, item_name.text)
                except ScriptFailure as failure:
                    diagnostics.append(_failed(f"the initial value of `{item_name.text}`", failure, value.span))
            case ast.SignalDeclaration(name=item_name):
                signal = check.declarations.scope.lookup_here(item_name.text)
                if signal is not None:
                    signals[item_name.text] = shared.signal(signal)
            case _:
                pass
    functions: Final[dict[str, FunctionCell]] = {}
    if not diagnostics:
        for function in shared.functions:
            try:
                functions[function.name.text] = shared.function(function, sync=False)
            except CompileError as error:
                diagnostics.append(Diagnostic.at(DiagnosticCode.NOT_SUPPORTED_YET, error.message, error.span))
    if diagnostics:
        return CompileResult(script=None, diagnostics=tuple(sorted(diagnostics, key=lambda d: (d.line, d.column))))
    declarations: Final = {function.name.text: function for function in shared.functions}
    compiled: Final = CompiledScript(
        name=name,
        functions=functions,
        constants=constants,
        store_initial_values=initial_values,
        store_types=store_types,
        per_user_stores=frozenset(per_user_stores),
        signals=signals,
        variant=lambda function, sync: shared.function(declarations[function], sync=sync),
    )
    if own is not None:
        own.script = compiled
    return CompileResult(script=compiled, diagnostics=())


def _failed(what: str, failure: ScriptFailure, span: Span) -> Diagnostic:
    """A save-time error: an initializer failed (e.g. a division by zero, §5.1)."""
    return Diagnostic.at(
        DiagnosticCode.INITIALIZER_FAILED, f"{what} can't be computed: {failure.message}", failure.span or span
    )
