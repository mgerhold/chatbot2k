"""The script's declarations: symbol tables, naming rules, type resolution and declaration checks (spec §3.2, §4).

`check_declarations()` is the first checker phase. It builds the script's two top-level namespaces (values: functions,
constants, stores, signals, import aliases; types: records, enums, `Trigger`), in any order; checks the naming rules and
the reserved names; resolves every written type; checks records and enums (fields, variants, recursion only through
`List`, `Map` or `Option`, `T??`, map keys); refuses cycles between constant and store initializers; and resolves the
names in function bodies and initializers (`BodyResolver`).
"""

from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting import ast
from chatbot2k.scripting.checker.names import WILDCARD
from chatbot2k.scripting.checker.names import NameKind
from chatbot2k.scripting.checker.names import check_name
from chatbot2k.scripting.checker.names import check_not_namespace
from chatbot2k.scripting.checker.scopes import BodyResolver
from chatbot2k.scripting.checker.scopes import FunctionSignature
from chatbot2k.scripting.checker.scopes import Scope
from chatbot2k.scripting.checker.scopes import Symbol
from chatbot2k.scripting.checker.scopes import SymbolKind
from chatbot2k.scripting.checker.scopes import builtin_scope
from chatbot2k.scripting.checker.scopes import closest
from chatbot2k.scripting.checker.types import BUILTIN_TYPES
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
class LibraryInterface:
    """What an importer sees of a library; for now its exported types (the rest comes with libraries, PR 17)."""

    types: Mapping[str, Type]


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class CheckContext:
    """What the checker needs besides the source."""

    # The script's `Trigger` enum (from its trigger kinds); `None` for a library (a script without triggers).
    trigger: Optional[EnumType] = None
    # The libraries that exist, by name.
    libraries: Mapping[str, LibraryInterface] = field(default_factory=dict[str, LibraryInterface])
    # Built-in types without type arguments, by name (the catalogue adds its records and enums).
    builtin_types: Mapping[str, Type] = field(default_factory=lambda: BUILTIN_TYPES)
    # Free built-in functions (§6.1; `as` and `parse` are syntax).
    builtin_functions: frozenset[str] = frozenset({"log"})


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class DeclarationCheck:
    """The result of `check_declarations()`."""

    types: Mapping[str, Type]  # The script's own type namespace: its records and enums, and `Trigger`.
    scope: Scope  # The top-level value scope (its parent holds the built-ins).
    references: Mapping[ast.Name, Symbol]  # What each resolved name in an expression or place refers to.
    annotations: Mapping[ast.TypeExpression, Type]  # Every written type that could be resolved.
    diagnostics: tuple[Diagnostic, ...]  # Ordered by position.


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
_RECURSION_RULE: Final = "a record may contain itself only through `List`, `Map` or `Option`"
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
        self._scope: Final = builtin_scope(context.builtin_functions).child()
        self._symbols: Final[dict[int, Symbol]] = {}  # By `id()` of the declaration.
        self._references: Final[dict[ast.Name, Symbol]] = {}
        self._annotations: Final[dict[ast.TypeExpression, Type]] = {}
        self._map_keys: Final[list[tuple[Type, ast.TypeExpression]]] = []  # Checked once all enums are complete.
        if context.trigger is not None:
            self._types[TRIGGER_TYPE_NAME] = context.trigger

    def check(self) -> DeclarationCheck:
        for item in self._script.items:
            self._declare(item)
        for item in self._script.items:
            self._resolve_declaration(item)
        self._check_map_keys()
        self._check_recursive_records()
        resolver: Final = BodyResolver(
            resolve_type=self._resolve_type,
            references=self._references,
            annotations=self._annotations,
            diagnostics=self._diagnostics,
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
            diagnostics=tuple(sorted(self._diagnostics, key=lambda d: (d.line, d.column))),
        )

    def _report(self, diagnostic: Optional[Diagnostic]) -> bool:
        if diagnostic is None:
            return False
        self._diagnostics.append(diagnostic)
        return True

    # Pass 1: the two namespaces.

    def _declare(self, item: ast.TopItem) -> None:
        match item:
            case ast.RecordDeclaration(name=name):
                record = RecordType(name.text)
                if self._declare_type(name, record):
                    self._records[record] = item
            case ast.EnumDeclaration(name=name):
                self._declare_type(name, EnumType(name.text))
            case ast.ImportDeclaration(library=library, alias=alias):
                self._report(check_name(library, NameKind.VALUE, "library"))
                bound = alias if alias is not None else library
                what = "import alias" if alias is not None else "library"
                if alias is not None:
                    self._report(check_name(alias, NameKind.VALUE, what))
                symbol = Symbol(SymbolKind.IMPORT, bound.text, declaration=bound, library=library.text)
                self._declare_value(item, bound, symbol, what)
            case _:
                kind, name_kind, what = _VALUE_DECLARATIONS[type(item)]
                self._report(check_name(item.name, name_kind, what))
                mutable = isinstance(item, ast.StoreDeclaration)
                symbol = Symbol(kind, item.name.text, declaration=item.name, mutable=mutable)
                self._declare_value(item, item.name, symbol, what)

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

    def _check_recursive_records(self) -> None:
        """A record may contain itself only through `List`, `Map` or `Option` (§4.3), also through other records."""
        edges: Final[dict[RecordType, list[tuple[RecordType, ast.FieldDeclaration]]]] = {}
        for record, declaration in self._records.items():
            fields = {record_field.name: record_field.type for record_field in record.fields}
            edges[record] = [
                (target, field_declaration)
                for field_declaration in declaration.fields
                if isinstance(target := fields.get(field_declaration.name.text), RecordType) and target in self._records
            ]
        for cycle in _cycles(list(self._records), {node: [target for target, _ in out] for node, out in edges.items()}):
            steps: list[str] = []
            first_field: Optional[ast.FieldDeclaration] = None
            for source, target in zip(cycle, (*cycle[1:], cycle[0]), strict=True):
                field_declaration = next(declared for to, declared in edges[source] if to is target)
                first_field = first_field or field_declaration
                steps.append(f"`{source.name}.{field_declaration.name.text}: {target.name}`")
            if first_field is None:
                continue
            written = _type_source(first_field.type)
            chain = " → ".join(steps)
            self._report(
                Diagnostic.at(
                    DiagnosticCode.RECURSIVE_RECORD,
                    f"record `{cycle[0].name}` contains itself ({chain}): {_RECURSION_RULE}, e.g. `{written}?`",
                    first_field.type.span,
                    f"{written}?",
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
