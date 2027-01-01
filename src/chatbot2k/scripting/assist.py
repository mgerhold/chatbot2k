"""What the code editor needs to help with a script (#634): completion, hover help and rename.

`analyze()` turns a parsed and checked script into JSON for the browser (frontend/code-editor/assist.js):

- `symbols`: every value name the script declares (functions, constants, stores, signals, import aliases, parameters,
  variables), with its kind, type, a one-line description, where it's declared and where it can be used (its scope);
- `occurrences`: every place a symbol's name is written (its declaration and each reference, also `x.f()` calling the
  script's function `f` by UFCS), for rename;
- `expressions`: the types of names, field accesses, calls and indexing, for hover help and for completing `x.`;
- `calls`: what each call calls (a built-in, a method, one of the script's functions, …) with its signature;
- `types`: the records and enums the script can use (its own, the imported ones, the built-in ones, `Trigger`,
  `Role`), with their fields and variants;
- `libraries`: what each import exports, as completion options;
- `scripts`: the scripts it can call (`scripts.<name>`).

`catalogue()` is the part that doesn't depend on the script: the built-in namespaces, functions and methods with their
signatures, flags and descriptions (`catalogue.descriptions`, #663), and the language's keywords.

Positions are `[line, column]` (from 1, columns in code points) of the source that was analyzed.
"""

from collections.abc import Iterable
from collections.abc import Iterator
from collections.abc import Mapping
from dataclasses import fields
from dataclasses import is_dataclass
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting import ast
from chatbot2k.scripting.catalogue.descriptions import FUNCTION_DESCRIPTIONS
from chatbot2k.scripting.catalogue.descriptions import METHOD_DESCRIPTIONS
from chatbot2k.scripting.catalogue.descriptions import Description
from chatbot2k.scripting.catalogue.descriptions import restrictions
from chatbot2k.scripting.catalogue.functions import FREE_FUNCTIONS
from chatbot2k.scripting.catalogue.functions import NAMESPACE_FUNCTIONS
from chatbot2k.scripting.catalogue.functions import BuiltinFunction
from chatbot2k.scripting.catalogue.methods import METHODS
from chatbot2k.scripting.catalogue.methods import Method
from chatbot2k.scripting.catalogue.records import BUILTIN_ENUMS
from chatbot2k.scripting.catalogue.records import BUILTIN_RECORDS
from chatbot2k.scripting.catalogue.signatures import Signature
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.checker.declarations import DeclarationCheck
from chatbot2k.scripting.checker.declarations import LibraryFunction
from chatbot2k.scripting.checker.names import NAMESPACES
from chatbot2k.scripting.checker.scopes import Symbol
from chatbot2k.scripting.checker.scopes import SymbolKind
from chatbot2k.scripting.checker.script import ScriptCheck
from chatbot2k.scripting.checker.types import BUILTIN_TYPES
from chatbot2k.scripting.checker.types import GENERIC_TYPES
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.checker.types import Field
from chatbot2k.scripting.checker.types import OptionType
from chatbot2k.scripting.checker.types import RecordType
from chatbot2k.scripting.checker.types import Type
from chatbot2k.scripting.checker.types import describe
from chatbot2k.scripting.checker.walk import CallKind
from chatbot2k.scripting.checker.walk import Calls
from chatbot2k.scripting.lexer import CONTEXTUAL_KEYWORDS
from chatbot2k.scripting.lexer import RESERVED_KEYWORDS
from chatbot2k.scripting.printer import print_type
from chatbot2k.scripting.source import Position
from chatbot2k.scripting.source import Span

type Json = None | bool | int | float | str | list["Json"] | dict[str, "Json"]

# The name types whose string literals name things that exist (§4.2): completion offers their names.
NAME_TYPES: Final = ("Asset", "Clip", "Template", "Layer")


def _texts(values: Iterable[str]) -> list[Json]:
    texts: Final[list[Json]] = [*values]
    return texts


def _position(position: Position) -> list[Json]:
    return [position.line, position.column]


def _span(span: Span) -> list[Json]:
    return [span.start.line, span.start.column, span.end.line, span.end.column]


def _type_text(type_: Optional[Type]) -> Optional[str]:
    return None if type_ is None else describe(type_)


# --- The catalogue ---


def _signature_json(signature: Signature, text: str) -> dict[str, Json]:
    return {
        "name": signature.name,
        "text": text,
        "parameters": [
            {
                "name": parameter.name,
                "type": describe(parameter.type),
                "optional": parameter.default is not None,
            }
            for parameter in signature.parameters
        ],
        "result": _type_text(signature.result),
    }


def _description_json(description: Description) -> dict[str, Json]:
    return {"description": description.text, "example": description.example}


def _function_json(function: BuiltinFunction) -> dict[str, Json]:
    flags: Final[list[Json]] = [
        flag
        for flag, on in (("waits", function.waits), ("effect", function.effect), ("writes state", function.writes))
        if on
    ]
    return {
        **_signature_json(function.signature, function.text),
        **_description_json(FUNCTION_DESCRIPTIONS[function.qualified_name]),
        "namespace": function.namespace,
        "flags": flags,
        "notes": _texts(restrictions(function)),
        "available": function.available and function.in_scripts,
    }


def _method_json(receiver: str, method: Method) -> dict[str, Json]:
    return {
        **_signature_json(method.signature, method.text),
        **_description_json(METHOD_DESCRIPTIONS[f"{receiver}.{method.name}"]),
        "flags": ["waits"] if method.waits else [],
    }


def catalogue() -> dict[str, Json]:
    """The built-ins and keywords (the same for every script)."""
    functions: Final[list[Json]] = [
        _function_json(function) for table in NAMESPACE_FUNCTIONS.values() for function in table.values()
    ]
    functions.extend(_function_json(function) for function in FREE_FUNCTIONS.values())
    methods: Final[dict[str, Json]] = {
        receiver: [_method_json(receiver, method) for method in table.values() if method.in_scripts]
        for receiver, table in METHODS.items()
    }
    return {
        "namespaces": _texts(sorted(NAMESPACES)),
        "functions": functions,
        "methods": methods,
        "builtinTypes": _texts(sorted({*BUILTIN_TYPES, *GENERIC_TYPES})),
        "keywords": _texts(sorted({*RESERVED_KEYWORDS, *CONTEXTUAL_KEYWORDS})),
        "nameTypes": _texts(NAME_TYPES),
    }


# --- Types ---


def _fields_json(fields_: tuple[Field, ...]) -> list[Json]:
    return [{"name": field.name, "type": describe(field.type)} for field in fields_]


def _type_json(type_: Type) -> Optional[dict[str, Json]]:
    match type_:
        case RecordType():
            return {"kind": "record", "name": describe(type_), "fields": _fields_json(type_.fields)}
        case EnumType():
            return {
                "kind": "enum",
                "name": describe(type_),
                "variants": [
                    {"name": variant.name, "fields": None if variant.fields is None else _fields_json(variant.fields)}
                    for variant in type_.variants
                ],
            }
        case _:
            return None


def _types_json(check: ScriptCheck, context: CheckContext) -> list[Json]:
    all_types: Final[list[Type]] = [
        *BUILTIN_RECORDS.values(),
        *BUILTIN_ENUMS.values(),
        *([] if context.role is None else [context.role]),
        *check.declarations.types.values(),  # Its own, and `Trigger`.
        *(type_ for library in context.libraries.values() for type_ in library.types.values()),
    ]
    found: Final[dict[str, Json]] = {}
    for type_ in all_types:
        described = _type_json(type_)
        if described is not None:
            found.setdefault(str(described["name"]), described)
    return list(found.values())


# --- Symbols and their scopes ---


def _children(node: object) -> Iterator[object]:
    for field in fields(node):  # pyright: ignore[reportArgumentType]
        value: object = getattr(node, field.name)
        children: tuple[object, ...] = value if isinstance(value, tuple) else (value,)  # pyright: ignore[reportUnknownVariableType]
        for child in children:
            if (
                is_dataclass(child)
                and type(child).__module__ == ast.__name__
                and not isinstance(child, ast.Layout | ast.Comment)
            ):
                yield child


def _walk(node: object, ancestors: tuple[object, ...] = ()) -> Iterator[tuple[object, tuple[object, ...]]]:
    """Every node below `node` with its ancestors (innermost last)."""
    for child in _children(node):
        yield child, ancestors
        yield from _walk(child, (*ancestors, child))


def _enclosing_block_end(ancestors: tuple[object, ...]) -> Optional[Position]:
    for ancestor in reversed(ancestors):
        if isinstance(ancestor, ast.Block):
            return ancestor.span.end
    return None


def _scope_of_binding(name: ast.Name, ancestors: tuple[object, ...]) -> Optional[tuple[Position, Position]]:
    """Where the local `name` can be used: from where it's visible to the end of its scope (§4.14)."""
    for index in range(len(ancestors) - 1, -1, -1):
        ancestor = ancestors[index]
        match ancestor:
            case ast.FunctionDeclaration(body=body):
                return body.span.start, body.span.end
            case ast.Lambda(body=body):
                return body.span.start, body.span.end
            case ast.ForStatement(body=body):
                return body.span.start, body.span.end
            case ast.LetStatement(span=span):
                end = _enclosing_block_end(ancestors[:index])
                return None if end is None else (span.end, end)
            case ast.MatchArm(body=body):
                return body.span.start, body.span.end
            case ast.LetCondition():
                parent = ancestors[index - 1] if index > 0 else None
                if isinstance(parent, ast.IfExpression):
                    return parent.then_block.span.start, parent.then_block.span.end
                return None
            case _:
                pass
    return None


def _function_text(function: ast.FunctionDeclaration) -> str:
    parameters: Final = ", ".join(
        f"{'mutable ' if parameter.mutable else ''}{parameter.name.text}: {print_type(parameter.type)}"
        for parameter in function.parameters
    )
    result: Final = "" if function.return_type is None else f" ~> {print_type(function.return_type)}"
    return f"function {function.name.text}({parameters}){result}"


def _library_function_text(library: str, function: LibraryFunction) -> str:
    parameters: Final = ", ".join(
        f"{name}: {'_' if type_ is None else describe(type_)}" for name, type_ in function.parameters
    )
    result: Final = "" if function.return_type is None else f" ~> {describe(function.return_type)}"
    return f"function {library}.{function.name}({parameters}){result}"


def _symbol_detail(symbol: Symbol, functions: Mapping[ast.Name, ast.FunctionDeclaration]) -> str:
    type_: Final = _type_text(symbol.type)
    typed: Final = "" if type_ is None else f": {'per User ' if symbol.per_user else ''}{type_}"
    match symbol.kind:
        case SymbolKind.FUNCTION:
            function = None if symbol.declaration is None else functions.get(symbol.declaration)
            return _function_text(function) if function is not None else f"function {symbol.name}"
        case SymbolKind.CONSTANT:
            return f"const {symbol.name}{typed}"
        case SymbolKind.STORE:
            return f"store {symbol.name}{typed}"
        case SymbolKind.SIGNAL:
            return f"signal {symbol.name}"
        case SymbolKind.IMPORT:
            return (
                f"import {symbol.library} as {symbol.name}"
                if symbol.library != symbol.name
                else f"import {symbol.name}"
            )
        case SymbolKind.PARAMETER:
            return f"parameter {'mutable ' if symbol.mutable else ''}{symbol.name}{typed}"
        case SymbolKind.VARIABLE:
            return f"let {'mutable ' if symbol.mutable else ''}{symbol.name}{typed}"
        case SymbolKind.NAMESPACE | SymbolKind.BUILTIN_FUNCTION:
            return symbol.name


class _Symbols:
    def __init__(self, functions: Mapping[ast.Name, ast.FunctionDeclaration]) -> None:
        self._functions: Final = functions
        self._indices: Final[dict[int, int]] = {}  # By `id(symbol)`.
        self.json: Final[list[Json]] = []

    def index(self, symbol: Symbol, scope: Optional[tuple[Position, Position]] = None) -> Optional[int]:
        if symbol.kind in {SymbolKind.NAMESPACE, SymbolKind.BUILTIN_FUNCTION}:
            return None
        found: Final = self._indices.get(id(symbol))
        if found is not None:
            return found
        index: Final = len(self.json)
        self._indices[id(symbol)] = index
        self.json.append(
            {
                "name": symbol.name,
                "kind": symbol.kind.value,
                "type": _type_text(symbol.type),
                "detail": _symbol_detail(symbol, self._functions),
                "declaration": None if symbol.declaration is None else _span(symbol.declaration.span),
                # `None`: the whole script (top-level names).
                "scope": None if scope is None else [*_position(scope[0]), *_position(scope[1])],
            }
        )
        return index

    def add(self, entry: dict[str, Json]) -> int:
        """A symbol that isn't a value: one of the script's records and enums, their fields and variants (#663)."""
        self.json.append(entry)
        return len(self.json) - 1


@final
class _OwnTypes:
    """The records and enums the script declares, with their fields and variants (and the fields of the variants), as
    symbols for rename and hover help (#663). Type names live in their own namespace and can't be shadowed (§4.14),
    so a type name written without a library is the script's own type if it declares one of that name; a field is the
    record's if the record literal names the record, or the value before the `.` has the record's type (the checker's
    expression types)."""

    def __init__(self, script: ast.Script, declarations: DeclarationCheck, symbols: _Symbols) -> None:
        self.types: Final[dict[str, int]] = {}
        self.fields: Final[dict[tuple[str, str], int]] = {}  # By record and field name.
        self.variants: Final[dict[tuple[str, str], int]] = {}  # By enum and variant name.
        self.declarations: Final[list[tuple[ast.Name, int]]] = []
        self._records: Final[dict[int, str]] = {}  # The record's name by `id()` of its checker type.
        for item in script.items:
            match item:
                case ast.RecordDeclaration(name=name, fields=fields):
                    self._type(symbols, "record", name)
                    record = declarations.types.get(name.text)
                    if isinstance(record, RecordType):
                        self._records[id(record)] = name.text
                    for field in fields:
                        index = self._member(symbols, "field", field.name, f"{name.text}.{field.name.text}", fields)
                        self.fields[name.text, field.name.text] = index
                case ast.EnumDeclaration(name=name, variants=variants):
                    self._type(symbols, "enum", name)
                    for variant in variants:
                        qualified = f"{name.text}::{variant.name.text}"
                        index = self._member(symbols, "variant", variant.name, qualified, variants, variant.fields)
                        self.variants[name.text, variant.name.text] = index
                        variant_fields = variant.fields or ()
                        for field in variant_fields:
                            self._member(
                                symbols, "variant field", field.name, f"{qualified}({field.name.text})", variant_fields
                            )
                case _:
                    pass

    def _type(self, symbols: _Symbols, kind: str, name: ast.Name) -> None:
        index: Final = symbols.add(
            {
                "name": name.text,
                "kind": kind,
                "type": None,
                "detail": f"{kind} {name.text}",
                "declaration": _span(name.span),
                "scope": None,
            }
        )
        self.types.setdefault(name.text, index)
        self.declarations.append((name, index))

    def _member(
        self,
        symbols: _Symbols,
        kind: str,
        name: ast.Name,
        qualified: str,
        all_members: tuple[ast.FieldDeclaration | ast.VariantDeclaration, ...],
        variant_fields: Optional[tuple[ast.FieldDeclaration, ...]] = None,
    ) -> int:
        """A field or variant; `siblings` are the other names of its record, enum or variant (for the clash check)."""
        member: Final = next(member for member in all_members if member.name is name)
        if isinstance(member, ast.FieldDeclaration):
            detail = f"{qualified}: {print_type(member.type)}"
        elif variant_fields is None:
            detail = qualified
        else:
            detail = qualified + "(" + ", ".join(f"{f.name.text}: {print_type(f.type)}" for f in variant_fields) + ")"
        index: Final = symbols.add(
            {
                "name": name.text,
                "kind": kind,
                "type": None,
                "detail": detail,
                "declaration": _span(name.span),
                "scope": None,
                "siblings": _texts(other.name.text for other in all_members if other is not member),
            }
        )
        self.declarations.append((name, index))
        return index

    def record_of(self, type_: Optional[Type]) -> Optional[str]:
        """The name of the script's record that `type_` (or `type_?`) is, if it is one."""
        if isinstance(type_, OptionType):
            type_ = type_.inner
        return self._records.get(id(type_)) if isinstance(type_, RecordType) else None


def _option(label: str, kind: str, detail: str, apply: Optional[str] = None) -> Json:
    option: Final[dict[str, Json]] = {"label": label, "type": kind, "detail": detail}
    if apply is not None:
        option["apply"] = apply
    return option


def _libraries_json(script: ast.Script, context: CheckContext) -> dict[str, Json]:
    """What each import (by the name the script uses) exports, as completion options."""
    found: Final[dict[str, Json]] = {}
    for item in script.items:
        if not isinstance(item, ast.ImportDeclaration):
            continue
        interface = context.libraries.get(item.library.text)
        if interface is None:
            continue
        library = item.library.text
        options: list[Json] = [
            _option(name, "function", _library_function_text(library, function), f"{name}(")
            for name, function in interface.functions.items()
        ]
        options += [
            _option(name, "constant", f"const {name}: {describe(type_)}") for name, type_ in interface.constants.items()
        ]
        options += [
            _option(name, "variable", f"store {name}: {'per User ' if store.per_user else ''}{describe(store.type)}")
            for name, store in interface.stores.items()
        ]
        options += [_option(name, "variable", f"signal {name}") for name in sorted(interface.signals)]
        options += [_option(name, "type", describe(type_)) for name, type_ in interface.types.items()]
        found[(item.alias or item.library).text] = options
    return found


def analyze(script: ast.Script, check: ScriptCheck, context: CheckContext) -> dict[str, Json]:  # noqa: C901, PLR0912
    """The symbols, occurrences, expression types, calls and types of a parsed and checked script."""
    declarations: Final = check.declarations
    calls: Final = Calls(script, declarations, check.expressions)
    symbols: Final = _Symbols(calls.functions)
    own: Final = _OwnTypes(script, declarations, symbols)
    occurrences: Final[list[Json]] = []
    seen: Final[set[tuple[int, int, int, int, int]]] = set()
    expressions: Final[list[Json]] = []
    call_targets: Final[list[Json]] = []
    # `Entry { user }`: the name is both the field and the variable (`user: user`); rename writes it out.
    shorthands: Final = {
        id(node.name) for node, _ in _walk(script) if isinstance(node, ast.FieldInitializer) and node.shorthand
    }
    # `x.f(…)`: `f` is a method or a function (UFCS), not a field.
    callees: Final = {id(node.callee) for node, _ in _walk(script) if isinstance(node, ast.Call)}

    def occurrence(name: ast.Name, index: Optional[int], receiver: Optional[Type] = None) -> None:
        if index is None:
            return
        key: Final = (name.span.start.line, name.span.start.column, name.span.end.line, name.span.end.column, index)
        if key in seen:  # (A shorthand's name is the field's and the value's: the walk meets it twice.)
            return
        seen.add(key)
        extra: Final[dict[str, Json]] = {}
        if id(name) in shorthands:
            extra["shorthand"] = True
        if receiver is not None:  # UFCS: a method of this type would take the name's place (the clash check).
            extra["receiver"] = describe(receiver)
        occurrences.append([*_span(name.span), index, *([extra] if extra else [])])

    # The top-level names first: their scope is the whole script.
    for item in script.items:
        if isinstance(item, ast.RecordDeclaration | ast.EnumDeclaration):
            continue
        name = item.alias or item.library if isinstance(item, ast.ImportDeclaration) else item.name
        symbol = declarations.scope.lookup_here(name.text)
        if symbol is not None and symbol.declaration is name:
            occurrence(name, symbols.index(symbol))
    for name, index in own.declarations:
        occurrence(name, index)

    for node, ancestors in _walk(script):
        match node:
            case ast.Name() if node in declarations.bindings:
                symbol = declarations.bindings[node]
                occurrence(node, symbols.index(symbol, _scope_of_binding(node, ancestors)))
            case ast.Name() if node in declarations.references:
                occurrence(node, symbols.index(declarations.references[node]))
            case ast.Call(callee=callee):
                target = calls.target(node)
                name_span = callee.field.span if isinstance(callee, ast.FieldAccess) else callee.span
                detail: Optional[str] = None
                if target.kind is CallKind.BUILTIN and target.builtin is not None:
                    detail = target.builtin.text
                elif target.kind is CallKind.METHOD and target.method is not None:
                    detail = target.method.text
                elif target.kind is CallKind.FUNCTION and target.function is not None:
                    detail = _function_text(target.function)
                    if isinstance(callee, ast.FieldAccess):  # UFCS: `x.f()` names the script's function `f`.
                        symbol = declarations.scope.lookup_here(callee.field.text)
                        if symbol is not None:
                            receiver = check.expressions.types.get(callee.target)
                            occurrence(callee.field, symbols.index(symbol), receiver)
                elif target.kind is CallKind.LIBRARY and target.library_function is not None:
                    detail = _library_function_text(target.library or "", target.library_function)
                if detail is not None:
                    call_targets.append([*_span(name_span), target.kind.value, detail])
            case ast.NamedType(library=None, name=name):
                occurrence(name, own.types.get(name.text))
            case ast.RecordLiteral(library=None, name=name, fields=fields):
                occurrence(name, own.types.get(name.text))
                for field in fields:
                    occurrence(field.name, own.fields.get((name.text, field.name.text)))
            case (
                ast.VariantReference(library=None, enum=enum, variant=variant)
                | ast.VariantPattern(library=None, enum=enum, variant=variant)
            ):
                occurrence(enum, own.types.get(enum.text))
                occurrence(variant, own.variants.get((enum.text, variant.text)))
            case ast.FieldAccess(target=target, field=field) if id(node) not in callees:
                record = own.record_of(check.expressions.types.get(target))
                if record is not None:
                    occurrence(field, own.fields.get((record, field.text)))
            case _:
                pass
        if isinstance(node, ast.NameReference | ast.FieldAccess | ast.Call | ast.Index):
            type_ = check.expressions.types.get(node)
            if type_ is not None:
                expressions.append([*_span(node.span), describe(type_)])

    return {
        "symbols": symbols.json,
        "occurrences": occurrences,
        "expressions": expressions,
        "calls": call_targets,
        "types": _types_json(check, context),
        "libraries": _libraries_json(script, context),
        "scripts": _texts(sorted(context.scripts or {})),
    }
