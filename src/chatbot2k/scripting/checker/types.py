"""The types of the scripting language (spec §4.1–§4.4).

Built-in scalar types and name types are `PrimitiveType`s; the generic built-ins (`List<T>`, `Map<K, V>`, `Option<T>`,
`StoreEntry<T>`) are structural and compare by their arguments; records and enums are nominal: two declarations are
different types even with the same fields, so `RecordType` and `EnumType` compare by identity. Their fields and
variants are filled in after creation, so declarations may refer to each other (and records to themselves through
`List`, `Map` or `Option`).

The built-in records and enums of §6.2 (`ChatMessage`, `Decision`, …) and the per-script `Trigger` enum come from the
catalogue (`chatbot2k.scripting.catalogue`); `User` is defined here because §4.2 lists it, and the catalogue fills in
its fields. `TypeParameter` and `FunctionType` only occur in the catalogue's signatures of built-ins.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final
from typing import Optional
from typing import final


@final
@dataclass(frozen=True, slots=True)
class PrimitiveType:
    """A built-in type without type arguments: `Int`, `String`, `Duration`, … and the name types (`Asset`, …)."""

    name: str
    name_type: bool = False  # `Asset`, `Clip`, `Template`, `Layer`: a string literal is accepted where expected.


@final
@dataclass(frozen=True, slots=True)
class ListType:
    element: "Type"


@final
@dataclass(frozen=True, slots=True)
class MapType:
    key: "Type"
    value: "Type"


@final
@dataclass(frozen=True, slots=True)
class OptionType:
    """`Option<T>`, written `T?`."""

    inner: "Type"


@final
@dataclass(frozen=True, slots=True)
class StoreEntryType:
    """The built-in generic record `StoreEntry<T> { user: User, value: T }` (from `store.top`)."""

    value: "Type"


@final
@dataclass(frozen=True, slots=True)
class Field:
    """A field of a record or of an enum variant."""

    name: str
    type: "Type"


@final
class RecordType:
    """A record type; nominal (compares by identity). `fields` is filled in after creation."""

    __slots__ = ("builtin", "fields", "library", "name")

    def __init__(self, name: str, *, library: Optional[str] = None, builtin: bool = False) -> None:
        self.name: Final = name
        # The library that declares it, for `lib.Entry`; `None` in its own script. A library's types get their library's
        # name once the library has checked cleanly (`chatbot2k.scripting.libraries`), so importers describe them so.
        self.library = library
        self.builtin: Final = builtin  # Built-in records can be read but not constructed (§4.3).
        self.fields: tuple[Field, ...] = ()

    def __repr__(self) -> str:
        return f"RecordType({describe(self)})"


@final
@dataclass(frozen=True, slots=True)
class Variant:
    """An enum variant; `fields` is `None` for a variant without data."""

    name: str
    fields: Optional[tuple[Field, ...]]


@final
class EnumType:
    """An enum type; nominal (compares by identity). `variants` is filled in after creation."""

    __slots__ = ("builtin", "constructible", "exhaustive", "library", "name", "variants")

    def __init__(
        self,
        name: str,
        *,
        library: Optional[str] = None,
        builtin: bool = False,
        constructible: bool = True,
        exhaustive: bool = True,
    ) -> None:
        self.name: Final = name
        self.library = library  # As for records.
        self.builtin: Final = builtin
        self.constructible: Final = constructible  # `Trigger` can't be constructed in code (§5.2).
        # `False` for the generated `Role` enum (#505): variants come and go with the roles, so a `match` on it always
        # needs a `_` arm.
        self.exhaustive: Final = exhaustive
        self.variants: tuple[Variant, ...] = ()

    @property
    def has_data(self) -> bool:
        return any(variant.fields is not None for variant in self.variants)

    def variant(self, name: str) -> Optional[Variant]:
        return next((variant for variant in self.variants if variant.name == name), None)

    def __repr__(self) -> str:
        return f"EnumType({describe(self)})"


@final
@dataclass(frozen=True, slots=True)
class TypeParameter:
    """A generic parameter of a built-in signature (`T` in `random.choice<T>`); only the catalogue uses it.

    `bound` lists the types it may stand for (`T: Int | Float`); `None` means any type.
    """

    name: str
    bound: Optional[tuple["Type", ...]] = None


@final
@dataclass(frozen=True, slots=True)
class FunctionType:
    """The type of a lambda parameter of a built-in (`|T| ~> U`); there are no function-typed values (§4.7)."""

    parameters: tuple["Type", ...]
    result: "Type"


type Type = (
    PrimitiveType
    | ListType
    | MapType
    | OptionType
    | StoreEntryType
    | RecordType
    | EnumType
    | TypeParameter
    | FunctionType
)


INT: Final = PrimitiveType("Int")
FLOAT: Final = PrimitiveType("Float")
BOOL: Final = PrimitiveType("Bool")
STRING: Final = PrimitiveType("String")
DURATION: Final = PrimitiveType("Duration")
TIMESTAMP: Final = PrimitiveType("Timestamp")
RANGE: Final = PrimitiveType("Range")
SIGNAL: Final = PrimitiveType("Signal")
ELEMENT: Final = PrimitiveType("Element")
ASSET: Final = PrimitiveType("Asset", name_type=True)
CLIP: Final = PrimitiveType("Clip", name_type=True)
TEMPLATE: Final = PrimitiveType("Template", name_type=True)
LAYER: Final = PrimitiveType("Layer", name_type=True)
USER: Final = RecordType("User", builtin=True)  # Fields: from the catalogue (§6.2).

# The built-in types of §4.2 that take no type arguments, by name.
BUILTIN_TYPES: Final[Mapping[str, Type]] = {
    type_.name: type_
    for type_ in (
        INT,
        FLOAT,
        BOOL,
        STRING,
        DURATION,
        TIMESTAMP,
        RANGE,
        SIGNAL,
        ELEMENT,
        ASSET,
        CLIP,
        TEMPLATE,
        LAYER,
        USER,
    )
}

# The generic built-in types and their number of type arguments.
GENERIC_TYPES: Final[Mapping[str, int]] = {"List": 1, "Map": 2, "Option": 1, "StoreEntry": 1}

TRIGGER_TYPE_NAME: Final = "Trigger"


def generic_type(name: str, arguments: tuple[Type, ...]) -> Type:
    """The generic built-in `name` applied to `arguments` (their number must match `GENERIC_TYPES`)."""
    match name, arguments:
        case "List", (element,):
            return ListType(element)
        case "Map", (key, value):
            return MapType(key, value)
        case "Option", (inner,):
            return OptionType(inner)
        case "StoreEntry", (value,):
            return StoreEntryType(value)
        case _:
            msg = f"`{name}` with {len(arguments)} type arguments isn't a generic built-in type."
            raise ValueError(msg)


def is_valid_map_key(type_: Type) -> bool:
    """Map keys are `String`, `Int` or an enum without data (§4.2)."""
    if isinstance(type_, EnumType):
        return not type_.has_data
    return type_ in (STRING, INT)


def describe(type_: Type) -> str:
    """The type as it's written in source: `Int`, `List<Int>`, `Int?`, `lib.Entry`."""
    match type_:
        case PrimitiveType(name=name):
            return name
        case ListType(element=element):
            return f"List<{describe(element)}>"
        case MapType(key=key, value=value):
            return f"Map<{describe(key)}, {describe(value)}>"
        case OptionType(inner=OptionType() as inner):
            return f"Option<{describe(inner)}>"
        case OptionType(inner=inner):
            return f"{describe(inner)}?"
        case StoreEntryType(value=value):
            return f"StoreEntry<{describe(value)}>"
        case RecordType() | EnumType():
            return type_.name if type_.library is None else f"{type_.library}.{type_.name}"
        case TypeParameter(name=name):
            return name
        case FunctionType(parameters=parameters, result=result):
            return f"|{', '.join(describe(parameter) for parameter in parameters)}| ~> {describe(result)}"
