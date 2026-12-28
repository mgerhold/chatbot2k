"""Purity (spec §4.7 rule 8, §5.1, §5.6): lambdas, constant initializers and atomic store assignments.

*Pure* code doesn't wait, has no effect, doesn't write state and calls only pure functions: no waiting built-in, no
effect, no `scripts.*`, no call that writes state (the store-writing `store.*` helpers and `signal.send`, #491
2026-12-27), no assignment to a store, no `spawn`, and only functions of the script that are pure themselves (computed
transitively, also through recursion). Methods of built-in types are pure, except `User.has_role` (it waits, #505); so
are `time.*`, `random.*` (except `time.wait`) and `log`. A library function is pure if its library's check found it
pure (`LibraryFunction.impure`), and reads the stores its library's check found (`LibraryFunction.reads`).

- **Lambdas** must be pure.
- **Constant and store initializers** are computed when saving: they may use literals, constants, operators,
  `as`/`parse`, methods of built-in types and lambdas, but no store, no function of the script or of a library and no
  built-in function (`time.now()`, `random.*`, `log`, …).
- **Store assignments**: an assignment to a store place whose right-hand side (or index) isn't pure and reads the
  target store (directly, through the script's functions, or as a compound assignment `+=`) can't be atomic: it's an
  error that points to the `store.*` helpers. Store assignments whose right-hand side and indices are pure are
  listed in `PurityCheck.pure_store_assignments`: the compiler evaluates them again without yielding if the store was
  written while they yielded (§5.6 rule 1).
"""

from collections.abc import Iterable
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting import ast
from chatbot2k.scripting.checker.declarations import DeclarationCheck
from chatbot2k.scripting.checker.scopes import Symbol
from chatbot2k.scripting.checker.scopes import SymbolKind
from chatbot2k.scripting.checker.walk import CallKind
from chatbot2k.scripting.checker.walk import Calls
from chatbot2k.scripting.checker.walk import descendants
from chatbot2k.scripting.checker.walk import is_lambda
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.diagnostics import DiagnosticCode
from chatbot2k.scripting.source import Span

C: Final = DiagnosticCode

# A store: its symbol, or (library, name) for an imported library's store.
type Store = Symbol | tuple[str, str]

_INITIALIZER_RULE: Final = (
    "it's computed when saving, so it can only use literals, constants, operators, `as`/`parse` and methods of "
    + "built-in types"
)


@final
@dataclass(frozen=True, slots=True)
class PurityCheck:
    diagnostics: list[Diagnostic]
    # The spans of the store assignments whose right-hand side and indices are pure.
    pure_store_assignments: frozenset[Span]
    # Why each impure function of the script isn't pure, and the stores each function reads (transitively), by name:
    # what a library's interface tells importers (`LibraryFunction`).
    impure: Mapping[str, str] = field(default_factory=dict[str, str])
    reads: Mapping[str, frozenset[Store]] = field(default_factory=dict[str, frozenset[Store]])


def check_purity(script: ast.Script, declarations: DeclarationCheck, calls: Calls) -> PurityCheck:
    purity: Final = _Purity(script, declarations, calls)
    diagnostics: Final = purity.check()
    return PurityCheck(
        diagnostics,
        frozenset(purity.pure_store_assignments),
        impure={function.name.text: reason for function, reason in purity.impure.items()},
        reads={function.name.text: frozenset(stores) for function, stores in purity.reads.items()},
    )


@final
class _Purity:
    def __init__(self, script: ast.Script, declarations: DeclarationCheck, calls: Calls) -> None:
        self._script: Final = script
        self._references: Final = declarations.references
        self._libraries: Final = declarations.libraries
        self._calls: Final = calls
        self._diagnostics: Final[list[Diagnostic]] = []
        self.pure_store_assignments: Final[set[Span]] = set()
        functions: Final = [item for item in script.items if isinstance(item, ast.FunctionDeclaration)]
        # Why each impure function isn't pure; the stores each function reads (both transitively).
        self.impure: Final[dict[ast.FunctionDeclaration, str]] = {}
        self.reads: Final[dict[ast.FunctionDeclaration, set[Store]]] = {f: set() for f in functions}
        callees: Final = {f: self._callees(f.body) for f in functions}
        for function in functions:
            reason = self._direct_impurity(function.body)
            if reason is not None:
                self.impure[function] = reason[1]
            self.reads[function] = self._stores_read(function.body)
        changed = True
        while changed:  # To a fixpoint: impurity and store reads spread to callers.
            changed = False
            for function in functions:
                for callee in callees[function]:
                    if function not in self.impure and callee in self.impure:
                        self.impure[function] = f"`{callee.name.text}` isn't pure ({self.impure[callee]})"
                        changed = True
                    if not self.reads[callee] <= self.reads[function]:
                        self.reads[function] |= self.reads[callee]
                        changed = True

    def check(self) -> list[Diagnostic]:
        for item in self._script.items:
            match item:
                case ast.ConstDeclaration(value=value):
                    self._initializer(value, "constant")
                case ast.StoreDeclaration(initial_value=value):
                    self._initializer(value, "store's initial value")
                case _:
                    pass
        for node in descendants(self._script):
            if isinstance(node, ast.Lambda):
                found = self._impurity(node.body)
                if found is not None:
                    self._report(C.IMPURE_LAMBDA, f"lambdas must be pure, but {found[1]}", found[0])
            elif isinstance(node, ast.AssignStatement):
                self._store_assignment(node)
        return self._diagnostics

    def _report(self, code: DiagnosticCode, message: str, span: Span) -> None:
        self._diagnostics.append(Diagnostic.at(code, message, span))

    # What code does.

    def _nodes(self, root: object) -> Iterable[object]:
        """`root` and the nodes below it, without the insides of lambdas (they're checked on their own)."""
        yield root
        if not isinstance(root, ast.Lambda):
            yield from descendants(root, is_lambda)

    def _callees(self, root: object) -> set[ast.FunctionDeclaration]:
        return {
            target.function
            for node in descendants(root)
            if isinstance(node, ast.Call) and (target := self._calls.target(node)).function is not None
        }

    def _direct_impurity(self, root: object) -> Optional[tuple[Span, str]]:
        """The first thing below `root` that isn't pure, without looking into the script's functions it calls."""
        for node in self._nodes(root):
            match node:
                case ast.Call():
                    reason = self._call_impurity(node)
                    if reason is not None:
                        return node.callee.span, reason
                case ast.SpawnStatement():
                    return node.span, "`spawn` starts a run"
                case ast.AssignStatement(place=place) if (store := self._target_store(place)) is not None:
                    return place.span, f"it assigns the store `{_store_name(store)}`"
                case _:
                    pass
        return None

    def _call_impurity(self, call: ast.Call) -> Optional[str]:
        target: Final = self._calls.target(call)
        match target.kind:
            case CallKind.SCRIPT:
                return "`scripts.…` waits for another script"
            case CallKind.BUILTIN if target.builtin is not None and not target.builtin.pure:
                builtin = target.builtin
                what = "waits" if builtin.waits else "has an effect" if builtin.effect else "writes state"
                return f"`{builtin.qualified_name}` {what}"
            case CallKind.METHOD if target.method is not None and target.method.waits:
                return f"`{target.method.name}` waits"
            case CallKind.LIBRARY if target.library_function is not None and target.library_function.impure:
                function = target.library_function
                return f"`{target.library}.{function.name}` isn't pure ({function.impure})"
            case _:
                return None

    def _impurity(self, root: object) -> Optional[tuple[Span, str]]:
        """The first thing below `root` that isn't pure, calls of the script's impure functions included."""
        direct: Final = self._direct_impurity(root)
        for node in self._nodes(root):
            if direct is not None and getattr(node, "span", direct[0]).start_offset >= direct[0].start_offset:
                break
            if isinstance(node, ast.Call):
                function = self._calls.target(node).function
                if function is not None and function in self.impure:
                    return node.callee.span, f"`{function.name.text}` isn't pure ({self.impure[function]})"
        return direct

    def _stores_read(self, root: object) -> set[Store]:
        stores: set[Store] = set()
        for node in descendants(root):
            store = self._read_store(node)
            if store is not None:
                stores.add(store)
            if isinstance(node, ast.Call):
                function = self._calls.target(node).library_function
                if function is not None:
                    stores |= function.reads
        return stores

    def _read_store(self, node: object) -> Optional[Store]:
        match node:
            case ast.NameReference(name=name):
                symbol = self._references.get(name)
                return symbol if symbol is not None and symbol.kind is SymbolKind.STORE else None
            case ast.FieldAccess(target=ast.NameReference(name=alias), field=field, optional=False):
                owner = self._references.get(alias)
                if owner is None or owner.kind is not SymbolKind.IMPORT or owner.library is None:
                    return None
                interface = self._libraries.get(owner.library)
                return (owner.library, field.text) if interface is not None and field.text in interface.stores else None
            case _:
                return None

    def _target_store(self, place: ast.Place) -> Optional[Store]:
        if place.library is not None:
            owner = self._references.get(place.library)
            if owner is not None and owner.kind is SymbolKind.IMPORT and owner.library is not None:
                return (owner.library, place.name.text)
            return None
        symbol: Final = self._references.get(place.name)
        return symbol if symbol is not None and symbol.kind is SymbolKind.STORE else None

    # The rules.

    def _initializer(self, value: ast.Expression, what: str) -> None:
        for node in (value, *descendants(value)):
            reason: Optional[str] = None
            span: Optional[Span] = None
            match node:
                case ast.NameReference(name=name) if (symbol := self._references.get(name)) is not None:
                    if symbol.kind is SymbolKind.STORE:
                        reason, span = f"it reads the store `{name.text}`", name.span
                case ast.FieldAccess() if isinstance(store := self._read_store(node), tuple):
                    reason, span = f"it reads the store `{_store_name(store)}`", node.span
                case ast.Call():
                    target = self._calls.target(node)
                    if target.kind in (CallKind.FUNCTION, CallKind.LIBRARY, CallKind.BUILTIN, CallKind.SCRIPT) or (
                        target.method is not None and target.method.waits
                    ):
                        written = target.function.name.text if target.function is not None else None
                        if target.builtin is not None:
                            written = target.builtin.qualified_name
                        elif target.method is not None:
                            written = target.method.name
                        reason = f"it calls {'a function' if written is None else f'`{written}`'}"
                        span = node.callee.span
                case _:
                    pass
            if reason is not None and span is not None:
                self._report(C.CONSTANT_INITIALIZER, f"a {what} can't do this: {reason}; {_INITIALIZER_RULE}", span)

    def _store_assignment(self, statement: ast.AssignStatement) -> None:
        store: Final = self._target_store(statement.place)
        if store is None:
            return
        parts: Final = [*statement.place.indices, statement.value]
        impurity: Optional[tuple[Span, str]] = None
        reads = statement.operator is not ast.AssignOperator.ASSIGN
        for part in parts:
            impurity = impurity or self._impurity(part)
            if not reads:
                reads = store in self._stores_read(part) or any(
                    store in self.reads.get(function, set()) for function in self._callees(part)
                )
        if impurity is None:
            self.pure_store_assignments.add(statement.span)
            return
        if not reads:
            return
        name: Final = _store_name(store)
        self._report(
            C.NON_ATOMIC_STORE_ASSIGNMENT,
            f"this assignment to the store `{name}` can't be atomic: it reads `{name}`, and {impurity[1]}, so another "
            + "run may change the store meanwhile; compute the value first (`let v = …;`), or use a `store.*` helper "
            + f"(`store.add({name}, …)`, `store.update({name}, |v| …)`)",
            statement.span,
        )


def _store_name(store: Store) -> str:
    return store.name if isinstance(store, Symbol) else f"{store[0]}.{store[1]}"
