"""Libraries and imports (spec §5.5): compiling the libraries a script imports, and what importers see of them.

A **library** is a new-language script without triggers. Its exported items form its interface
(`LibraryInterface`): records, enums, functions (with what the importer's checks need: purity, the stores they read,
the built-ins they reach), constants (computed when the library is compiled), stores and signals. A script is checked
against the interfaces of the libraries it imports and compiled against their compiled forms (and those of the
libraries they import, for UFCS on their types).

**Versions:** a library's version is a hash of its source, the versions of the libraries it imports and the roles
version (`chatbot2k.scripting.checker.role_enum`: libraries are checked against the generated `Role` enum too), so it
changes whenever the library, anything it imports or the role keys change. A script's compiled form is cached with the
versions of the libraries it imports (`chatbot2k.scripting.compiled_scripts`); when one changes, the script is compiled
again. A run keeps the compiled form it started with, so it uses the library versions of that moment (§5.5); stores
stay live.

`LibraryCache` keeps the latest compiled form of each library (`AppState.v3_scripts.libraries`) and knows the current
roles (`LibraryCache.roles`, from `chatbot2k.roles.service.RoleService`). A `LibrarySession` resolves imports with a
`Lookup` (the library sources, usually from the database) against the roles of the moment it starts and compiles what
changed; a
session that checks unsaved code (e.g. a library about to be saved, whose importers are compiled against it) keeps
its results to itself until `commit()`.
"""

from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from hashlib import sha256
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting import ast
from chatbot2k.scripting.catalogue.functions import BuiltinFunction
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.checker.declarations import LibraryFunction
from chatbot2k.scripting.checker.declarations import LibraryInterface
from chatbot2k.scripting.checker.declarations import LibraryStore
from chatbot2k.scripting.checker.declarations import ScriptInterface
from chatbot2k.scripting.checker.purity import Store
from chatbot2k.scripting.checker.role_enum import NO_ROLES
from chatbot2k.scripting.checker.role_enum import Roles
from chatbot2k.scripting.checker.scopes import Symbol
from chatbot2k.scripting.checker.script import ScriptCheck
from chatbot2k.scripting.checker.script import check_script
from chatbot2k.scripting.checker.types import TRIGGER_TYPE_NAME
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.checker.types import RecordType
from chatbot2k.scripting.checker.types import Type
from chatbot2k.scripting.checker.walk import Calls
from chatbot2k.scripting.checker.walk import descendants
from chatbot2k.scripting.compiler.program import CompiledScript
from chatbot2k.scripting.compiler.program import compile_script
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.parser import parse
from chatbot2k.scripting.runtime.run import Natives


@final
@dataclass(frozen=True, slots=True)
class ImportRefused:
    """A script that exists but can't be imported (it has triggers, or it's written in the old language)."""

    message: str


# The source of the library `name`, why it can't be imported, or `None` if there is no script of that name.
type Lookup = Callable[[str], str | ImportRefused | None]


def no_libraries(_name: str) -> None:
    """A `Lookup` without any libraries."""
    return None


def source_hash(source: str) -> str:
    return sha256(source.encode()).hexdigest()


@final
@dataclass(frozen=True, kw_only=True)
class Library:
    """A compiled library."""

    name: str
    version: str
    source_hash: str
    imports: tuple[str, ...]  # The libraries it imports, by name.
    interface: LibraryInterface
    compiled: CompiledScript
    uses: Mapping[str, "Library"]  # Every library it uses (directly or not), by name.


@final
@dataclass(frozen=True, kw_only=True)
class BrokenLibrary:
    """A library with errors (or one that imports a broken library)."""

    name: str
    version: str
    source_hash: str
    imports: tuple[str, ...]
    diagnostics: tuple[Diagnostic, ...]
    cycle: Optional[tuple[str, ...]] = None  # The import cycle it's part of (`a → b → a`), if that's its error.

    @property
    def message(self) -> str:
        first: Final = self.diagnostics[0]
        more: Final = len(self.diagnostics) - 1
        suffix: Final = "" if more == 0 else f" (and {more} more error{'' if more == 1 else 's'})"
        return f"line {first.line}, column {first.column}: {first.message}{suffix}"


type Resolution = Library | BrokenLibrary | ImportRefused | _Cycle | None


@final
@dataclass(frozen=True, slots=True)
class _Cycle:
    path: tuple[str, ...]  # `("a", "b", "a")`.


def _cycle_text(path: Iterable[str]) -> str:
    return " → ".join(f"`{name}`" for name in path)


@final
@dataclass(frozen=True, kw_only=True)
class Imports:
    """What a script needs from the libraries it imports."""

    libraries: Mapping[str, Library] = field(default_factory=dict[str, Library])  # Every library it uses, by name.
    import_errors: Mapping[str, str] = field(default_factory=dict[str, str])  # Why an import failed, by name.
    versions: tuple[tuple[str, str], ...] = ()  # (name, version) of each imported library, by name.
    role: Optional[EnumType] = None  # The generated `Role` enum (`None`: no roles but the broadcaster's).

    def context(
        self,
        kinds: Iterable[TriggerKind],
        *,
        may_control_obs: bool = False,
        managed_names: Optional[Mapping[str, frozenset[str]]] = None,
        scripts: Optional[Mapping[str, Optional[ScriptInterface]]] = None,
    ) -> CheckContext:
        return CheckContext.for_triggers(
            kinds,
            {name: library.interface for name, library in self.libraries.items()},
            may_control_obs=may_control_obs,
            import_errors=self.import_errors,
            managed_names=managed_names,
            scripts=scripts,
            role=self.role,
        )

    def compiled(self) -> dict[str, CompiledScript]:
        return {name: library.compiled for name, library in self.libraries.items()}


def imported_names(script: ast.Script) -> tuple[str, ...]:
    """The libraries a script imports, by name, each once."""
    return tuple(sorted({item.library.text for item in script.items if isinstance(item, ast.ImportDeclaration)}))


@final
class LibraryCache:
    """The latest compiled form of each library (or its errors), by name."""

    def __init__(self, natives_: Optional[Natives] = None, roles: Callable[[], Roles] = lambda: NO_ROLES) -> None:
        self.natives: Final = natives_
        self.entries: Final[dict[str, Library | BrokenLibrary]] = {}
        self._roles: Final = roles

    @property
    def roles(self) -> Roles:
        """The current roles: libraries and scripts are checked against their `Role` enum."""
        return self._roles()

    def session(self, lookup: Lookup) -> "LibrarySession":
        return LibrarySession(self, lookup)

    def forget(self, name: str) -> None:
        self.entries.pop(name, None)


@final
class LibrarySession:
    """Resolves libraries with `lookup`, reusing the cache's compiled forms where their version still fits."""

    def __init__(self, cache: LibraryCache, lookup: Lookup) -> None:
        self._cache: Final = cache
        self._lookup: Final = lookup
        self.roles: Final = cache.roles  # The roles of the whole session.
        self._resolved: Final[dict[str, Library | BrokenLibrary]] = {}
        self._in_progress: Final[list[str]] = []

    def commit(self) -> None:
        """Keeps the libraries compiled in this session in the cache."""
        self._cache.entries.update(self._resolved)

    # Resolving.

    def library(self, name: str) -> Resolution:
        """The library `name`: compiled, broken, refused (not a library), part of an import cycle, or `None` (there
        is no script of that name)."""
        found: Final = self._resolved.get(name)
        if found is not None:
            return found
        if name in self._in_progress:
            return _Cycle((*self._in_progress[self._in_progress.index(name) :], name))
        source: Final = self._lookup(name)
        if source is None or isinstance(source, ImportRefused):
            return source
        return self._library_from(name, source)

    def check_library(self, name: str, source: str) -> Library | BrokenLibrary:
        """Compiles `source` as the library `name` (e.g. before it's saved; `lookup` should give this source for
        `name`, so importers compiled in this session see it)."""
        return self._library_from(name, source)

    def _library_from(self, name: str, source: str) -> Library | BrokenLibrary:
        hashed: Final = source_hash(source)
        cached: Final = self._cache.entries.get(name)
        parsed: Optional[ast.Script] = None
        parse_errors: tuple[Diagnostic, ...] = ()
        if cached is not None and cached.source_hash == hashed:
            imports = cached.imports
        else:
            result = parse(source)
            parsed, parse_errors = result.script, result.diagnostics
            imports = imported_names(parsed)
        self._in_progress.append(name)
        try:
            dependencies = {dependency: self.library(dependency) for dependency in imports}
        finally:
            self._in_progress.pop()
        version: Final = _version(hashed, dependencies, self.roles.version)
        if cached is not None and cached.version == version:
            self._resolved[name] = cached
            return cached
        if parsed is None:
            result = parse(source)
            parsed, parse_errors = result.script, result.diagnostics
        compiled: Final = (
            BrokenLibrary(name=name, version=version, source_hash=hashed, imports=imports, diagnostics=parse_errors)
            if parse_errors
            else self._compile_library(name, parsed, imports, dependencies, version, hashed)
        )
        self._resolved[name] = compiled
        return compiled

    def imports(self, script: ast.Script, name: Optional[str] = None) -> Imports:
        """What `script` (called `name`, if it's a library that may be imported) needs from its imports."""
        names: Final = imported_names(script)
        if name is not None:
            self._in_progress.append(name)
        try:
            dependencies: Final = {dependency: self.library(dependency) for dependency in names}
        finally:
            if name is not None:
                self._in_progress.pop()
        return _imports(dependencies, name, self.roles)

    def versions(self, names: Iterable[str]) -> tuple[tuple[str, str], ...]:
        """The current versions of these libraries (also of missing or broken ones)."""
        return tuple((name, _version_of(self.library(name))) for name in sorted(names))

    # Compiling a library.

    def _compile_library(  # noqa: PLR0913
        self,
        name: str,
        script: ast.Script,
        imports: tuple[str, ...],
        dependencies: Mapping[str, Resolution],
        version: str,
        hashed: str,
    ) -> Library | BrokenLibrary:
        from chatbot2k.scripting.builtins import natives  # noqa: PLC0415 (it imports much of the bot)

        found: Final = _imports(dependencies, name, self.roles)
        check: Final = check_script(script, found.context(()))

        def broken(diagnostics: tuple[Diagnostic, ...]) -> BrokenLibrary:
            cycles = [
                dependency.path if isinstance(dependency, _Cycle) else dependency.cycle
                for dependency in dependencies.values()
                if isinstance(dependency, _Cycle) or (isinstance(dependency, BrokenLibrary) and dependency.cycle)
            ]
            cycle = next((path for path in cycles if path is not None and name in path), None)
            return BrokenLibrary(
                name=name, version=version, source_hash=hashed, imports=imports, diagnostics=diagnostics, cycle=cycle
            )

        if check.diagnostics:
            return broken(check.diagnostics)
        for type_name, type_ in check.declarations.types.items():
            if type_name != TRIGGER_TYPE_NAME and isinstance(type_, RecordType | EnumType):
                type_.library = name  # Importers describe it as `name.Type`.
        result: Final = compile_script(
            name, script, check, self._cache.natives or natives(), found.compiled(), library=True
        )
        if result.script is None:
            return broken(result.diagnostics)
        return Library(
            name=name,
            version=version,
            source_hash=hashed,
            imports=imports,
            interface=library_interface(name, script, check, result.script),
            compiled=result.script,
            uses=found.libraries,
        )


def _version(hashed: str, dependencies: Mapping[str, Resolution], roles_version: str) -> str:
    parts: Final = [
        hashed,
        f"roles={roles_version}",
        *(f"{name}={_version_of(found)}" for name, found in sorted(dependencies.items())),
    ]
    return sha256("\n".join(parts).encode()).hexdigest()


def _version_of(found: Resolution) -> str:
    match found:
        case Library(version=version) | BrokenLibrary(version=version):
            return version
        case ImportRefused(message=message):
            return f"refused: {message}"
        case _Cycle():
            return "cycle"
        case None:
            return "missing"


def _imports(dependencies: Mapping[str, Resolution], name: Optional[str], roles: Roles) -> Imports:
    libraries: Final[dict[str, Library]] = {}
    errors: Final[dict[str, str]] = {}
    for dependency, found in dependencies.items():
        match found:
            case Library():
                libraries.update(found.uses)
                libraries[dependency] = found
            case BrokenLibrary(cycle=cycle) if cycle is not None and name is not None and name in cycle:
                errors[dependency] = f"import cycle: {_cycle_text(_rotated(cycle, name))}: libraries can't import "
                errors[dependency] += "each other in a circle"
            case BrokenLibrary():
                errors[dependency] = f"the library `{dependency}` has errors, so it can't be used ({found.message})"
            case _Cycle(path=path):
                errors[dependency] = f"import cycle: {_cycle_text(path)}: libraries can't import each other in a circle"
            case ImportRefused(message=message):
                errors[dependency] = message
            case None:
                errors[dependency] = f"there is no library `{dependency}`"
    versions: Final = tuple((dependency, _version_of(found)) for dependency, found in sorted(dependencies.items()))
    return Imports(libraries=libraries, import_errors=errors, versions=versions, role=roles.enum)


def _rotated(cycle: tuple[str, ...], start: str) -> tuple[str, ...]:
    """The cycle `a → b → a` seen from `start` (`b → a → b`)."""
    ring: Final = cycle[:-1]
    index: Final = ring.index(start)
    rotated: Final = (*ring[index:], *ring[:index])
    return (*rotated, start)


# --- The interface ---


def library_interface(name: str, script: ast.Script, check: ScriptCheck, compiled: CompiledScript) -> LibraryInterface:
    """What importers see of a library that checked and compiled cleanly: its exported items (§5.5)."""
    scope: Final = check.declarations.scope
    purity: Final = check.purity
    builtins: Final = _reached_builtins(script, Calls(script, check.declarations, check.expressions))
    types: Final[dict[str, RecordType | EnumType]] = {}
    functions: Final[dict[str, LibraryFunction]] = {}
    constants: Final[dict[str, Type]] = {}
    stores: Final[dict[str, LibraryStore]] = {}
    signals: Final[set[str]] = set()
    for item in script.items:
        if isinstance(item, ast.ImportDeclaration) or not item.exported:
            continue
        item_name = item.name.text
        match item:
            case ast.RecordDeclaration() | ast.EnumDeclaration():
                type_ = check.declarations.types.get(item_name)
                if isinstance(type_, RecordType | EnumType):
                    types[item_name] = type_
            case ast.FunctionDeclaration(parameters=parameters):
                symbol = scope.lookup_here(item_name)
                if symbol is None or symbol.signature is None:
                    continue
                read: frozenset[Store] = frozenset() if purity is None else purity.reads.get(item_name, frozenset())
                reads = frozenset((name, store.name) if isinstance(store, Symbol) else store for store in read)
                functions[item_name] = LibraryFunction(
                    name=item_name,
                    parameters=tuple(
                        (parameter.name.text, type_)
                        for parameter, type_ in zip(parameters, symbol.signature.parameters, strict=True)
                    ),
                    return_type=symbol.signature.return_type,
                    impure=None if purity is None else purity.impure.get(item_name),
                    reads=reads,
                    builtins=builtins.get(item_name, ()),
                )
            case ast.ConstDeclaration():
                symbol = scope.lookup_here(item_name)
                if symbol is not None and symbol.type is not None:
                    constants[item_name] = symbol.type
            case ast.StoreDeclaration():
                store_type = compiled.store_types.get(item_name)
                if store_type is not None:
                    stores[item_name] = LibraryStore(type=store_type, per_user=item_name in compiled.per_user_stores)
            case ast.SignalDeclaration():
                signals.add(item_name)
    return LibraryInterface(
        types=types, functions=functions, constants=constants, stores=stores, signals=frozenset(signals)
    )


def _reached_builtins(script: ast.Script, calls: Calls) -> dict[str, tuple[BuiltinFunction, ...]]:
    """The built-ins each function of the script calls, also through its other functions and library functions."""
    functions: Final = [item for item in script.items if isinstance(item, ast.FunctionDeclaration)]
    reached: Final[dict[ast.FunctionDeclaration, dict[str, BuiltinFunction]]] = {f: {} for f in functions}
    callees: Final[dict[ast.FunctionDeclaration, set[ast.FunctionDeclaration]]] = {f: set() for f in functions}
    for function in functions:
        for node in descendants(function.body):
            if not isinstance(node, ast.Call):
                continue
            target = calls.target(node)
            if target.builtin is not None:
                reached[function][target.builtin.qualified_name] = target.builtin
            if target.library_function is not None:
                for builtin in target.library_function.builtins:
                    reached[function][builtin.qualified_name] = builtin
            if target.function is not None:
                callees[function].add(target.function)
    changed = True
    while changed:  # To a fixpoint: callers reach what their callees reach.
        changed = False
        for function in functions:
            for callee in callees[function]:
                missing = reached[callee].keys() - reached[function].keys()
                for key in missing:
                    reached[function][key] = reached[callee][key]
                changed = changed or bool(missing)
    return {function.name.text: tuple(reached[function].values()) for function in functions}
