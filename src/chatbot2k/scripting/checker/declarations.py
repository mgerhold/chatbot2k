"""The script's declarations: symbol tables, naming rules, type resolution and declaration checks (spec §3.2, §4).

`check_declarations()` is the first checker phase. It builds the script's two top-level namespaces (values: functions,
constants, stores, signals, import aliases; types: records, enums, `Trigger`), in any order; checks the naming rules and
the reserved names; resolves every written type; checks records and enums (fields, variants, every type buildable,
`T??`, map keys); refuses cycles between constant and store initializers; and resolves the
names in function bodies and initializers (`BodyResolver`).
"""

from collections.abc import Iterable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting import ast
from chatbot2k.scripting.catalogue.functions import FREE_FUNCTIONS
from chatbot2k.scripting.catalogue.functions import BuiltinFunction
from chatbot2k.scripting.catalogue.records import CATALOGUE_TYPES
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.catalogue.triggers import trigger_enum
from chatbot2k.scripting.checker.inference import accepts
from chatbot2k.scripting.checker.names import WILDCARD
from chatbot2k.scripting.checker.names import NameKind
from chatbot2k.scripting.checker.names import check_name
from chatbot2k.scripting.checker.names import check_not_namespace
from chatbot2k.scripting.checker.role_enum import NO_ROLES
from chatbot2k.scripting.checker.scopes import BodyResolver
from chatbot2k.scripting.checker.scopes import FunctionSignature
from chatbot2k.scripting.checker.scopes import Scope
from chatbot2k.scripting.checker.scopes import Symbol
from chatbot2k.scripting.checker.scopes import SymbolKind
from chatbot2k.scripting.checker.scopes import builtin_scope
from chatbot2k.scripting.checker.scopes import closest
from chatbot2k.scripting.checker.types import FLOAT
from chatbot2k.scripting.checker.types import GENERIC_TYPES
from chatbot2k.scripting.checker.types import INT
from chatbot2k.scripting.checker.types import TRIGGER_TYPE_NAME
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.checker.types import Field
from chatbot2k.scripting.checker.types import OptionType
from chatbot2k.scripting.checker.types import RecordType
from chatbot2k.scripting.checker.types import Type
from chatbot2k.scripting.checker.types import Variant
from chatbot2k.scripting.checker.types import describe
from chatbot2k.scripting.checker.types import generic_type
from chatbot2k.scripting.checker.types import is_valid_map_key
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.diagnostics import DiagnosticCode


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class LibraryFunction:
    """An exported function of a library, as importers see it (§5.5)."""

    name: str
    parameters: tuple[tuple[str, Optional[Type]], ...]  # Names and types.
    return_type: Optional[Type]  # `None` without `~>`.
    impure: Optional[str] = None  # Why it isn't pure (transitively, §5.6); `None` if it is.
    reads: frozenset[tuple[str, str]] = frozenset()  # The library stores it reads, transitively: (library, store).
    builtins: tuple[BuiltinFunction, ...] = ()  # The built-ins it calls, transitively (for the trigger checks, §6.5).


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class LibraryStore:
    type: Type  # Of each user's value for a per-user store.
    per_user: bool = False


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class LibraryInterface:
    """What an importer sees of a library: its exported items (§5.5), built by `chatbot2k.scripting.libraries`."""

    types: Mapping[str, Type]
    functions: Mapping[str, LibraryFunction] = field(default_factory=dict[str, LibraryFunction])
    constants: Mapping[str, Type] = field(default_factory=dict[str, Type])
    stores: Mapping[str, LibraryStore] = field(default_factory=dict[str, LibraryStore])
    signals: frozenset[str] = frozenset()

    def item_names(self) -> set[str]:
        """The names of its exported values (functions, constants, stores, signals), for suggestions."""
        return {*self.functions, *self.constants, *self.stores, *self.signals}


def ufcs_library_function(
    receiver: Type, name: str, libraries: Mapping[str, LibraryInterface]
) -> Optional[LibraryFunction]:
    """UFCS on a library's type (§4.11): the exported function `name` of the library that declares `receiver`'s type,
    if its first parameter accepts the receiver."""
    if not isinstance(receiver, RecordType | EnumType) or receiver.library is None:
        return None
    interface: Final = libraries.get(receiver.library)
    function: Final = None if interface is None else interface.functions.get(name)
    if function is None or not function.parameters:
        return None
    first: Final = function.parameters[0][1]
    return function if first is None or accepts(receiver, first) else None


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class CalledParameter:
    """A parameter of a callable script's `main` (§5.8): a command argument, as callers pass it."""

    name: str
    type: Type  # `T?` for an optional parameter, `List<T>` for the last one taking the remaining words.
    bounds: Optional[tuple[int | float, int | float, bool]] = None  # `Int(1..=100)`: low, high, inclusive.


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class ScriptInterface:
    """What other scripts see of a script with the trigger "called by scripts": `scripts.<name>(…)` (§5.8)."""

    parameters: tuple[CalledParameter, ...] = ()


# What `parse<Role>` and a command argument of type `Role` mean isn't decided yet (#505, R8): both are refused, so
# nothing depends on a choice. In role rules, `parse<Role>` would also hide which roles the rule depends on.
ROLE_NOT_PARSED: Final = (
    "`parse<Role>` isn't available: name the roles, e.g. `Role::Subscribers`, and compare or `match` on them"
)
ROLE_NOT_AN_ARGUMENT: Final = (
    "`Role` can't be a command argument yet: take a `String` and `match` it on the roles you mean"
)


@final
class AssetIds(frozenset[str]):
    """The IDs of the assets that exist (`CheckContext.managed_names["Asset"]`, #704), with the ID of each asset's name
    (`ids_by_name`): a literal that is an asset's name gets a quick fix that replaces it by its ID."""

    ids_by_name: Mapping[str, str]

    def __new__(cls, ids_by_name: Mapping[str, str]) -> "AssetIds":
        instance: Final = super().__new__(cls, ids_by_name.values())
        instance.ids_by_name = dict(ids_by_name)
        return instance


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class CheckContext:
    """What the checker needs besides the source."""

    # The script's `Trigger` enum (from its trigger kinds); `None` for a library (a script without triggers).
    trigger: Optional[EnumType] = None
    # The libraries that exist, by name: those the script imports and the ones they import (for UFCS on their types).
    libraries: Mapping[str, LibraryInterface] = field(default_factory=dict[str, LibraryInterface])
    # Why an imported name can't be imported (an import cycle, a script with triggers, a library with errors, …), by
    # the imported name; reported at the `import` (`chatbot2k.scripting.libraries`).
    import_errors: Mapping[str, str] = field(default_factory=dict[str, str])
    # Built-in types without type arguments, by name: §4.2 and the catalogue's records and enums.
    builtin_types: Mapping[str, Type] = field(default_factory=lambda: CATALOGUE_TYPES)
    # Free built-in functions (§6.1; `as` and `parse` are syntax).
    builtin_functions: frozenset[str] = frozenset(FREE_FUNCTIONS)
    # The names that exist for each name type (`"Asset"`, `"Clip"`, `"Template"`, `"Layer"`), to check name literals
    # when saving (§4.2); `None`: not checked (e.g. in tests that don't care). Assets are referred to by their IDs
    # (#704): `"Asset"` holds their IDs, as `AssetIds` (with their names, for the quick fix of a name).
    managed_names: Optional[Mapping[str, frozenset[str]]] = None
    # The script setting "may control OBS" (§5.1): needed to call `obs.*` (§6.5).
    may_control_obs: bool = False
    # The scripts that can be called (`scripts.<name>`, §5.8: those with the trigger "called by scripts"), by name;
    # `None` for one whose parameters aren't known (the script being saved, calling itself). `None`: calls aren't
    # checked (e.g. at startup and in the run cache; the call checks its arguments when it runs).
    scripts: Optional[Mapping[str, Optional[ScriptInterface]]] = None
    # A role rule (#505) instead of a script: one `Bool` expression over `user: User` (`chatbot2k.scripting.rules`).
    rule: bool = False
    # The generated `Role` enum (#505, `checker.role_enum`), also in `builtin_types`; `None` in a bare context.
    role: Optional[EnumType] = None

    @staticmethod
    def for_triggers(
        kinds: Iterable[TriggerKind],
        libraries: Optional[Mapping[str, LibraryInterface]] = None,
        *,
        may_control_obs: bool = False,
        import_errors: Optional[Mapping[str, str]] = None,
        managed_names: Optional[Mapping[str, frozenset[str]]] = None,
        scripts: Optional[Mapping[str, Optional[ScriptInterface]]] = None,
        role: Optional[EnumType] = None,
    ) -> "CheckContext":
        """The context of a script with these trigger kinds (none: a library), with the synthesized `Trigger` and the
        generated `Role` (`role`: the current roles' enum, `AppState.roles`; `None`: no roles but the broadcaster's).
        The one place that builds a script's context from its settings (the save path, the live check and the block
        editor use it)."""
        role_: Final = role or NO_ROLES.enum
        return CheckContext(
            builtin_types={**CATALOGUE_TYPES, role_.name: role_},
            role=role_,
            trigger=trigger_enum(kinds),
            libraries={} if libraries is None else libraries,
            import_errors={} if import_errors is None else import_errors,
            may_control_obs=may_control_obs,
            managed_names=managed_names,
            scripts=scripts,
        )

    @staticmethod
    def for_rule(role: EnumType) -> "CheckContext":
        """The context of a role rule (#505), with the generated `Role` enum (`chatbot2k.scripting.rules`)."""
        return CheckContext(builtin_types={**CATALOGUE_TYPES, role.name: role}, rule=True, role=role)


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class DeclarationCheck:
    """The result of `check_declarations()`."""

    types: Mapping[str, Type]  # The script's own type namespace: its records and enums, and `Trigger`.
    scope: Scope  # The top-level value scope (its parent holds the built-ins).
    references: Mapping[ast.Name, Symbol]  # What each resolved name in an expression or place refers to.
    annotations: Mapping[ast.TypeExpression, Type]  # Every written type that could be resolved.
    bindings: Mapping[ast.Name, Symbol]  # The symbol each local name declares (parameters, `let`, patterns, …).
    diagnostics: tuple[Diagnostic, ...]  # Ordered by position.
    libraries: Mapping[str, LibraryInterface] = field(default_factory=dict[str, LibraryInterface])  # The context's.


def check_declarations(script: ast.Script, context: Optional[CheckContext] = None) -> DeclarationCheck:
    return _DeclarationChecker(script, context or CheckContext()).check()


# Values declared at the top level: their symbol kind, the name's form and what to call it in messages.
_VALUE_DECLARATIONS: Final[Mapping[type, tuple[SymbolKind, NameKind, str]]] = {
    ast.FunctionDeclaration: (SymbolKind.FUNCTION, NameKind.VALUE, "function"),
    ast.ConstDeclaration: (SymbolKind.CONSTANT, NameKind.CONSTANT, "constant"),
    ast.StoreDeclaration: (SymbolKind.STORE, NameKind.VALUE, "store"),
    ast.SignalDeclaration: (SymbolKind.SIGNAL, NameKind.VALUE, "signal"),
}

_RESERVED_TRIGGER: Final = (
    "`Trigger` is reserved in scripts with triggers (it's the enum of the script's trigger kinds): choose another name"
)
_BUILDABLE_RULE: Final = "break the cycle with `List`, `Map`, `Option` or an enum variant without it"
_CYCLE_RULE: Final = "constant and store initializers can't form cycles"

_GENERIC_FORMS: Final = {"List": "List<T>", "Map": "Map<K, V>", "Option": "Option<T>", "StoreEntry": "StoreEntry<T>"}


@final
class _DeclarationChecker:
    def __init__(self, script: ast.Script, context: CheckContext) -> None:
        self._script: Final = script
        self._context: Final = context
        self._diagnostics: Final[list[Diagnostic]] = []
        self._types: Final[dict[str, Type]] = {}
        self._type_declarations: Final[dict[str, ast.Name]] = {}
        self._records: Final[dict[RecordType, ast.RecordDeclaration]] = {}
        # The script's own records and enums with their declarations, in source order.
        self._declared: Final[list[tuple[RecordType | EnumType, ast.RecordDeclaration | ast.EnumDeclaration]]] = []
        self._declarations: Final[set[int]] = set()  # `id()`s of the types in `_declared`.
        self._scope: Final = builtin_scope(context.builtin_functions).child()
        self._symbols: Final[dict[int, Symbol]] = {}  # By `id()` of the declaration.
        self._references: Final[dict[ast.Name, Symbol]] = {}
        self._annotations: Final[dict[ast.TypeExpression, Type]] = {}
        self._bindings: Final[dict[ast.Name, Symbol]] = {}
        self._map_keys: Final[list[tuple[Type, ast.TypeExpression]]] = []  # Checked once all enums are complete.
        self._imported: Final[dict[str, ast.Name]] = {}  # The first import of each library.
        if context.trigger is not None:
            self._types[TRIGGER_TYPE_NAME] = context.trigger

    def check(self) -> DeclarationCheck:
        for item in self._script.items:
            self._declare(item)
        for item in self._script.items:
            self._resolve_declaration(item)
        self._check_map_keys()
        self._check_buildable_types()
        self._check_exported_types()
        resolver: Final = BodyResolver(
            resolve_type=self._resolve_type,
            references=self._references,
            annotations=self._annotations,
            diagnostics=self._diagnostics,
            bindings=self._bindings,
        )
        initializers: Final[list[tuple[Symbol, list[Symbol]]]] = []
        for item in self._script.items:
            match item:
                case ast.FunctionDeclaration():
                    resolver.function(item, self._scope)
                case ast.ConstDeclaration(value=value) | ast.StoreDeclaration(initial_value=value):
                    referenced = resolver.initializer(value, self._scope)
                    symbol = self._symbols.get(id(item))
                    if symbol is not None:
                        initializers.append((symbol, referenced))
                case _:
                    pass
        self._check_initializer_cycles(initializers)
        return DeclarationCheck(
            types=dict(self._types),
            scope=self._scope,
            references=self._references,
            annotations=self._annotations,
            bindings=self._bindings,
            diagnostics=tuple(sorted(self._diagnostics, key=lambda d: (d.line, d.column))),
            libraries=self._context.libraries,
        )

    def _report(self, diagnostic: Optional[Diagnostic]) -> bool:
        if diagnostic is None:
            return False
        self._diagnostics.append(diagnostic)
        return True

    # Pass 1: the two namespaces.

    def _declare(self, item: ast.TopItem) -> None:
        if not isinstance(item, ast.ImportDeclaration) and item.exported and self._context.trigger is not None:
            self._report(
                Diagnostic.at(
                    DiagnosticCode.EXPORT_IN_SCRIPT,
                    "`export` only works in libraries (scripts without triggers), and this script has triggers: "
                    + "remove `export`",
                    item.span,
                )
            )
        match item:
            case ast.RecordDeclaration(name=name):
                record = RecordType(name.text)
                if self._declare_type(name, record):
                    self._records[record] = item
                    self._declared.append((record, item))
                    self._declarations.add(id(record))
            case ast.EnumDeclaration(name=name):
                enum = EnumType(name.text)
                if self._declare_type(name, enum):
                    self._declared.append((enum, item))
                    self._declarations.add(id(enum))
            case ast.ImportDeclaration(library=library, alias=alias):
                self._report(check_name(library, NameKind.VALUE, "library"))
                bound = alias if alias is not None else library
                what = "import alias" if alias is not None else "library"
                if alias is not None:
                    self._report(check_name(alias, NameKind.VALUE, what))
                symbol = Symbol(SymbolKind.IMPORT, bound.text, declaration=bound, library=library.text)
                self._declare_value(item, bound, symbol, what)
                self._check_import(library)
            case _:
                kind, name_kind, what = _VALUE_DECLARATIONS[type(item)]
                self._report(check_name(item.name, name_kind, what))
                mutable = isinstance(item, ast.StoreDeclaration)
                per_user = isinstance(item, ast.StoreDeclaration) and item.per_user
                symbol = Symbol(kind, item.name.text, declaration=item.name, mutable=mutable, per_user=per_user)
                self._declare_value(item, item.name, symbol, what)

    def _check_import(self, library: ast.Name) -> None:
        """A library is imported once per script (§5.5); an import that failed is reported here."""
        earlier: Final = self._imported.get(library.text)
        if earlier is not None:
            self._report(
                Diagnostic.at(
                    DiagnosticCode.DUPLICATE_IMPORT,
                    f"the library `{library.text}` is already imported on line {earlier.span.start.line}: "
                    + "a library can be imported once per script",
                    library.span,
                )
            )
            return
        self._imported[library.text] = library
        problem: Final = self._context.import_errors.get(library.text)
        if problem is not None:
            self._report(Diagnostic.at(DiagnosticCode.IMPORT_FAILED, problem, library.span))

    def _declare_type(self, name: ast.Name, type_: Type) -> bool:
        self._report(check_name(name, NameKind.TYPE, "type"))
        if name.text in self._context.builtin_types or name.text in GENERIC_TYPES:
            self._report(
                Diagnostic.at(
                    DiagnosticCode.RESERVED_NAME,
                    f"`{name.text}` is a built-in type and can't be declared again: choose another name",
                    name.span,
                )
            )
            return False
        if name.text == TRIGGER_TYPE_NAME and self._context.trigger is not None:
            self._report(
                Diagnostic.at(
                    DiagnosticCode.RESERVED_NAME,
                    _RESERVED_TRIGGER,
                    name.span,
                )
            )
            return False
        earlier: Final = self._type_declarations.get(name.text)
        if earlier is not None:
            self._report(_duplicate(name, earlier, "type"))
            return False
        self._type_declarations[name.text] = name
        self._types[name.text] = type_
        return True

    def _declare_value(self, item: ast.TopItem, name: ast.Name, symbol: Symbol, what: str) -> None:
        if name.text == WILDCARD:
            return  # Already reported: `_` can't be read, so it declares nothing.
        if self._report(check_not_namespace(name, what)):
            return
        earlier: Final = self._scope.lookup_here(name.text)
        if earlier is not None and earlier.declaration is not None:
            self._report(_duplicate(name, earlier.declaration, "name"))
            return
        self._scope.declare(symbol)
        self._symbols[id(item)] = symbol

    # Pass 2: types of declarations.

    def _resolve_declaration(self, item: ast.TopItem) -> None:
        match item:
            case ast.RecordDeclaration(name=name, fields=fields):
                record = self._types.get(name.text)
                resolved = self._fields(fields)
                if isinstance(record, RecordType) and self._records.get(record) is item:
                    record.fields = resolved
            case ast.EnumDeclaration(name=name, variants=variants):
                enum = self._types.get(name.text)
                resolved_variants = self._variants(variants)
                if isinstance(enum, EnumType) and self._type_declarations.get(name.text) is name:
                    enum.variants = resolved_variants
            case ast.ConstDeclaration(type=type_) | ast.StoreDeclaration(type=type_):
                resolved_type = self._resolve_type(type_, self._scope)
                symbol = self._symbols.get(id(item))
                if symbol is not None:
                    symbol.type = resolved_type
            case ast.FunctionDeclaration(parameters=parameters, return_type=return_type):
                parameter_types = tuple(self._parameter_type(parameter.type) for parameter in parameters)
                result = None if return_type is None else self._resolve_type(return_type, self._scope)
                symbol = self._symbols.get(id(item))
                if symbol is not None:
                    symbol.signature = FunctionSignature(parameters=parameter_types, return_type=result)
            case ast.ImportDeclaration() | ast.SignalDeclaration():
                pass

    def _fields(self, fields: Sequence[ast.FieldDeclaration]) -> tuple[Field, ...]:
        resolved: Final[list[Field]] = []
        seen: Final[dict[str, ast.Name]] = {}
        for declaration in fields:
            type_ = self._resolve_type(declaration.type, self._scope)
            if self._report(check_name(declaration.name, NameKind.VALUE, "field")):
                continue
            earlier = seen.get(declaration.name.text)
            if earlier is not None:
                self._report(_duplicate(declaration.name, earlier, "field"))
                continue
            seen[declaration.name.text] = declaration.name
            if type_ is not None:
                resolved.append(Field(declaration.name.text, type_))
        return tuple(resolved)

    def _variants(self, variants: Sequence[ast.VariantDeclaration]) -> tuple[Variant, ...]:
        resolved: Final[list[Variant]] = []
        seen: Final[dict[str, ast.Name]] = {}
        for declaration in variants:
            fields = None if declaration.fields is None else self._fields(declaration.fields)
            if self._report(check_name(declaration.name, NameKind.VARIANT, "variant")):
                continue
            earlier = seen.get(declaration.name.text)
            if earlier is not None:
                self._report(_duplicate(declaration.name, earlier, "variant"))
                continue
            seen[declaration.name.text] = declaration.name
            resolved.append(Variant(declaration.name.text, fields))
        return tuple(resolved)

    def _parameter_type(self, type_: ast.ParameterType) -> Optional[Type]:
        if not isinstance(type_, ast.BoundedType):
            return self._resolve_type(type_, self._scope)
        for bound in (type_.low, type_.high):
            if isinstance(bound, ast.ConstantBound):
                self._resolve_value(bound.name)
        return INT if type_.base.text == INT.name else FLOAT

    def _resolve_value(self, name: ast.Name) -> None:
        symbol: Final = self._scope.lookup(name.text)
        if symbol is not None:
            self._references[name] = symbol
            return
        suggestion: Final = closest(name.text, self._scope.visible_names())
        message: Final = f"unknown name `{name.text}`" + (
            "" if suggestion is None else f": did you mean `{suggestion}`?"
        )
        self._report(Diagnostic.at(DiagnosticCode.UNKNOWN_NAME, message, name.span, suggestion))

    # Types.

    def _resolve_type(self, type_: ast.TypeExpression, scope: Scope) -> Optional[Type]:
        resolved: Final = self._type(type_, scope)
        if resolved is not None:
            self._annotations[type_] = resolved
        return resolved

    def _type(self, type_: ast.TypeExpression, scope: Scope) -> Optional[Type]:
        if isinstance(type_, ast.OptionalType):
            depth = 0
            base: ast.TypeExpression = type_
            while isinstance(base, ast.OptionalType):
                depth += 1
                base = base.inner
            if depth > 1:
                written = _type_source(base)
                suggestion = "Option<" * depth + written + ">" * depth
                self._report(
                    Diagnostic.at(
                        DiagnosticCode.NESTED_OPTION,
                        f"`{written}{'?' * depth}` isn't allowed: write nested options as `{suggestion}`",
                        type_.span,
                        suggestion,
                    )
                )
            inner = self._type(base, scope)
            if inner is None:
                return None
            for _ in range(depth):
                inner = OptionType(inner)
            return inner
        if type_.library is not None:
            return self._library_type(type_, type_.library, scope)
        name: Final = type_.name.text
        arity: Final = GENERIC_TYPES.get(name)
        if arity is not None:
            if len(type_.arguments) != arity:
                plural = "" if arity == 1 else "s"
                self._report(
                    Diagnostic.at(
                        DiagnosticCode.WRONG_TYPE_ARGUMENTS,
                        f"`{name}` needs {arity} type argument{plural}: `{_GENERIC_FORMS[name]}`",
                        type_.span,
                    )
                )
                return None
            arguments = [self._type(argument, scope) for argument in type_.arguments]
            if any(argument is None for argument in arguments):
                return None
            resolved_arguments = tuple(argument for argument in arguments if argument is not None)
            if name == "Map":
                self._map_keys.append((resolved_arguments[0], type_.arguments[0]))
            return generic_type(name, resolved_arguments)
        found: Final = self._types.get(name) or self._context.builtin_types.get(name)
        if found is None:
            self._report(self._unknown_type(type_.name))
            return None
        if type_.arguments:
            self._report(
                Diagnostic.at(
                    DiagnosticCode.WRONG_TYPE_ARGUMENTS, f"`{name}` doesn't take type arguments", type_.span, name
                )
            )
            return None
        return found

    def _unknown_type(self, name: ast.Name) -> Diagnostic:
        if name.text == TRIGGER_TYPE_NAME:
            return Diagnostic.at(
                DiagnosticCode.UNKNOWN_TYPE,
                "`Trigger` only exists in scripts with triggers; this script has none (it's a library)",
                name.span,
            )
        candidates: Final = {*self._types, *self._context.builtin_types, *GENERIC_TYPES}
        suggestion: Final = closest(name.text, candidates)
        message: Final = f"unknown type `{name.text}`" + (
            "" if suggestion is None else f": did you mean `{suggestion}`?"
        )
        return Diagnostic.at(DiagnosticCode.UNKNOWN_TYPE, message, name.span, suggestion)

    def _library_type(self, type_: ast.NamedType, library: ast.Name, scope: Scope) -> Optional[Type]:
        symbol: Final = scope.lookup(library.text)
        if symbol is None or symbol.kind is not SymbolKind.IMPORT:
            message = (
                f"unknown library `{library.text}`: import it first (`import {library.text};`)"
                if symbol is None
                else f"`{library.text}` is a {symbol.kind.value} here, not an imported library"
            )
            self._report(Diagnostic.at(DiagnosticCode.UNKNOWN_LIBRARY, message, library.span))
            return None
        self._references[library] = symbol
        interface: Final = self._context.libraries.get(symbol.library or "")
        if interface is None and symbol.library in self._context.import_errors:
            return None  # Reported at the import.
        if interface is None:
            self._report(
                Diagnostic.at(DiagnosticCode.UNKNOWN_LIBRARY, f"there is no library `{symbol.library}`", library.span)
            )
            return None
        found: Final = interface.types.get(type_.name.text)
        if found is None:
            suggestion = closest(type_.name.text, interface.types)
            message = f"library `{symbol.library}` has no exported type `{type_.name.text}`"
            if suggestion is not None:
                message += f": did you mean `{suggestion}`?"
            self._report(Diagnostic.at(DiagnosticCode.UNKNOWN_TYPE, message, type_.name.span, suggestion))
            return None
        if type_.arguments:
            self._report(
                Diagnostic.at(
                    DiagnosticCode.WRONG_TYPE_ARGUMENTS,
                    f"`{library.text}.{type_.name.text}` doesn't take type arguments",
                    type_.span,
                )
            )
            return None
        return found

    def _check_map_keys(self) -> None:
        for key, written in self._map_keys:
            if not is_valid_map_key(key):
                self._report(
                    Diagnostic.at(
                        DiagnosticCode.INVALID_MAP_KEY,
                        f"`{describe(key)}` can't be a map key: keys are `String`, `Int` or an enum without data",
                        written.span,
                    )
                )

    # Declaration checks.

    def _check_buildable_types(self) -> None:
        """Every record and enum must be buildable (§4.3, §4.4): some value of it needs no value of itself.

        A fixed point over the declared types: `List`, `Map`, `Option` and types from elsewhere are always buildable;
        a record is buildable if all its fields are, an enum if one of its variants has only buildable fields. Each
        strongly connected group of unbuildable types gets one error that names a cycle; types that are unbuildable only
        because they contain such a group get none (fixing the group fixes them).
        """
        declared: Final = self._declared
        buildable: Final[set[int]] = set()

        def is_buildable(type_: Type) -> bool:
            return (
                not isinstance(type_, RecordType | EnumType)
                or id(type_) not in self._declarations
                or (id(type_) in buildable)
            )

        changed = True
        while changed:
            changed = False
            for type_, _ in declared:
                if id(type_) in buildable:
                    continue
                if isinstance(type_, RecordType):
                    ok = all(is_buildable(record_field.type) for record_field in type_.fields)
                else:
                    ok = any(all(is_buildable(f.type) for f in variant.fields or ()) for variant in type_.variants)
                if ok:
                    buildable.add(id(type_))
                    changed = True

        unbuildable: Final = [type_ for type_, _ in declared if id(type_) not in buildable]
        # Edges: the fields (record fields, enum variant fields) whose type is an unbuildable declared type.
        steps: Final[dict[int, list[tuple[RecordType | EnumType, str, ast.FieldDeclaration]]]] = {}
        for type_, declaration in declared:
            if id(type_) in buildable:
                continue
            out: list[tuple[RecordType | EnumType, str, ast.FieldDeclaration]] = []
            if isinstance(type_, RecordType) and isinstance(declaration, ast.RecordDeclaration):
                fields = {record_field.name: record_field.type for record_field in type_.fields}
                for field_declaration in declaration.fields:
                    target = fields.get(field_declaration.name.text)
                    if isinstance(target, RecordType | EnumType) and not is_buildable(target):
                        out.append((target, f"{type_.name}.{field_declaration.name.text}", field_declaration))
            elif isinstance(type_, EnumType) and isinstance(declaration, ast.EnumDeclaration):
                for variant_declaration in declaration.variants:
                    variant = type_.variant(variant_declaration.name.text)
                    if variant is None or variant.fields is None or variant_declaration.fields is None:
                        continue
                    fields = {variant_field.name: variant_field.type for variant_field in variant.fields}
                    for field_declaration in variant_declaration.fields:
                        target = fields.get(field_declaration.name.text)
                        if isinstance(target, RecordType | EnumType) and not is_buildable(target):
                            label = f"{type_.name}::{variant.name}({field_declaration.name.text}"
                            out.append((target, label, field_declaration))
            steps[id(type_)] = out
        edges: Final = {type_: [target for target, _, _ in steps[id(type_)]] for type_ in unbuildable}
        for cycle in _cycles(unbuildable, edges):
            chain: list[str] = []
            first_field: Optional[ast.FieldDeclaration] = None
            for source, target in zip(cycle, (*cycle[1:], cycle[0]), strict=True):
                label, field_declaration = next((lb, fd) for to, lb, fd in steps[id(source)] if to is target)
                first_field = first_field or field_declaration
                closing = ")" if "::" in label else ""
                chain.append(f"`{label}: {describe(target)}{closing}`")
            if first_field is None:
                continue
            written = _type_source(first_field.type)
            kind = "record" if isinstance(cycle[0], RecordType) else "enum"
            self._report(
                Diagnostic.at(
                    DiagnosticCode.UNBUILDABLE_TYPE,
                    f"{kind} `{describe(cycle[0])}` can't be built: every value of it needs a value of itself "
                    + f"({' → '.join(chain)}); {_BUILDABLE_RULE}, e.g. `{written}?`",
                    first_field.type.span,
                    f"{written}?",
                )
            )

    def _check_exported_types(self) -> None:
        """An exported item may not mention a private type of the library in its signature or type (§5.5)."""
        if self._context.trigger is not None:
            return  # `export` is already refused.
        exported_types: Final = {type_.name: declaration.exported for type_, declaration in self._declared}
        for item in self._script.items:
            if isinstance(item, ast.ImportDeclaration) or not item.exported:
                continue
            written: list[ast.TypeExpression] = []
            match item:
                case ast.FunctionDeclaration(parameters=parameters, return_type=return_type):
                    written = [p.type for p in parameters if not isinstance(p.type, ast.BoundedType)]
                    written += [] if return_type is None else [return_type]
                case ast.ConstDeclaration(type=type_) | ast.StoreDeclaration(type=type_):
                    written = [type_]
                case ast.RecordDeclaration(fields=fields):
                    written = [f.type for f in fields]
                case ast.EnumDeclaration(variants=variants):
                    written = [f.type for v in variants for f in v.fields or ()]
                case ast.SignalDeclaration():
                    pass
            what = _EXPORTED_KINDS[type(item)]
            for type_expression in written:
                for name in _type_names(type_expression):
                    if exported_types.get(name.text) is not False:
                        continue
                    kind = "record" if isinstance(self._types.get(name.text), RecordType) else "enum"
                    self._report(
                        Diagnostic.at(
                            DiagnosticCode.PRIVATE_TYPE_IN_EXPORT,
                            f"the exported {what} `{item.name.text}` mentions the private {kind} `{name.text}`, "
                            + f"which importers can't see: export `{name.text}` too, or don't export "
                            + f"`{item.name.text}`",
                            name.span,
                        )
                    )

    def _check_initializer_cycles(self, initializers: list[tuple[Symbol, list[Symbol]]]) -> None:
        """Constant and store initializers may not form cycles (§3.2)."""
        nodes: Final = [symbol for symbol, _ in initializers]
        members: Final = set(nodes)
        edges: Final = {symbol: [ref for ref in referenced if ref in members] for symbol, referenced in initializers}
        for cycle in _cycles(nodes, edges):
            first = cycle[0]
            if first.declaration is None:
                continue
            path = " → ".join(f"`{symbol.name}`" for symbol in (*cycle, first))
            what = "itself" if len(cycle) == 1 else "itself through other initializers"
            self._report(
                Diagnostic.at(
                    DiagnosticCode.INITIALIZER_CYCLE,
                    f"the initializer of `{first.name}` refers to {what} ({path}): {_CYCLE_RULE}",
                    first.declaration.span,
                )
            )


_EXPORTED_KINDS: Final[Mapping[type, str]] = {
    ast.FunctionDeclaration: "function",
    ast.ConstDeclaration: "constant",
    ast.StoreDeclaration: "store",
    ast.RecordDeclaration: "record",
    ast.EnumDeclaration: "enum",
    ast.SignalDeclaration: "signal",
}


def _type_names(type_: ast.TypeExpression) -> list[ast.Name]:
    """The names of the script's own types that a written type mentions (not qualified ones)."""
    if isinstance(type_, ast.OptionalType):
        return _type_names(type_.inner)
    own: Final = [] if type_.library is not None else [type_.name]
    return [*own, *(name for argument in type_.arguments for name in _type_names(argument))]


def _duplicate(name: ast.Name, earlier: ast.Name, what: str) -> Diagnostic:
    return Diagnostic.at(
        DiagnosticCode.DUPLICATE_DECLARATION,
        f"the {what} `{name.text}` is already declared on line {earlier.span.start.line}",
        name.span,
    )


def _type_source(type_: ast.TypeExpression) -> str:
    """A written type as source text (for messages and suggestions)."""
    if isinstance(type_, ast.OptionalType):
        return f"{_type_source(type_.inner)}?"
    prefix: Final = "" if type_.library is None else f"{type_.library.text}."
    arguments: Final = "" if not type_.arguments else f"<{', '.join(_type_source(a) for a in type_.arguments)}>"
    return f"{prefix}{type_.name.text}{arguments}"


def _cycles[N](nodes: list[N], edges: Mapping[N, list[N]]) -> list[list[N]]:
    """One cycle per strongly connected component that has one, starting at its first node in `nodes` order.

    Each cycle is a path `[a, b, …]` with an edge from each node to the next and from the last back to `a`.
    """
    order: Final = {id(node): index for index, node in enumerate(nodes)}
    index: Final[dict[int, int]] = {}
    low: Final[dict[int, int]] = {}
    stack: Final[list[N]] = []
    on_stack: Final[set[int]] = set()
    components: Final[list[list[N]]] = []

    def connect(node: N) -> None:  # Tarjan's algorithm; scripts are small, so recursion is fine.
        index[id(node)] = low[id(node)] = len(index)
        stack.append(node)
        on_stack.add(id(node))
        for target in edges.get(node, []):
            if id(target) not in index:
                connect(target)
                low[id(node)] = min(low[id(node)], low[id(target)])
            elif id(target) in on_stack:
                low[id(node)] = min(low[id(node)], index[id(target)])
        if low[id(node)] == index[id(node)]:
            component: list[N] = []
            while True:
                member = stack.pop()
                on_stack.discard(id(member))
                component.append(member)
                if member is node:
                    break
            components.append(component)

    for node in nodes:
        if id(node) not in index:
            connect(node)

    cycles: Final[list[list[N]]] = []
    for component in components:
        start = min(component, key=lambda node: order[id(node)])
        if len(component) == 1 and not any(target is start for target in edges.get(start, [])):
            continue
        cycles.append(_path_back(start, {id(member) for member in component}, edges))
    cycles.sort(key=lambda cycle: order[id(cycle[0])])
    return cycles


def _path_back[N](start: N, component: set[int], edges: Mapping[N, list[N]]) -> list[N]:
    """A shortest path from `start` back to itself inside `component` (breadth-first)."""
    previous: Final[dict[int, N]] = {}
    queue: Final[list[N]] = [start]
    visited: Final[set[int]] = set()
    position = 0
    while position < len(queue):
        node = queue[position]
        position += 1
        for target in edges.get(node, []):
            if id(target) not in component:
                continue
            if target is start:
                path = [node]
                while path[-1] is not start:
                    path.append(previous[id(path[-1])])
                return path[::-1]
            if id(target) not in visited:
                visited.add(id(target))
                previous[id(target)] = node
                queue.append(target)
    return [start]  # Unreachable for a cyclic component.
