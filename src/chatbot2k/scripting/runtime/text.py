"""Text forms of values (spec §4.10): plain interpolation `{x}`, `as<String>(x)` and the debug form `{x:?}`.

`formatter()` picks the function for a static type once, at compile time.
"""

from collections.abc import Callable
from typing import Any
from typing import Final

from chatbot2k.scripting.checker.types import BOOL
from chatbot2k.scripting.checker.types import DURATION
from chatbot2k.scripting.checker.types import FLOAT
from chatbot2k.scripting.checker.types import INT
from chatbot2k.scripting.checker.types import RANGE
from chatbot2k.scripting.checker.types import STRING
from chatbot2k.scripting.checker.types import TIMESTAMP
from chatbot2k.scripting.checker.types import USER
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.checker.types import ListType
from chatbot2k.scripting.checker.types import MapType
from chatbot2k.scripting.checker.types import OptionType
from chatbot2k.scripting.checker.types import PrimitiveType
from chatbot2k.scripting.checker.types import RecordType
from chatbot2k.scripting.checker.types import StoreEntryType
from chatbot2k.scripting.checker.types import Type
from chatbot2k.scripting.checker.types import describe
from chatbot2k.scripting.printer import escape_text
from chatbot2k.scripting.runtime.values import NONE
from chatbot2k.scripting.runtime.values import Duration
from chatbot2k.scripting.runtime.values import EnumValue
from chatbot2k.scripting.runtime.values import RecordValue
from chatbot2k.scripting.runtime.values import Timestamp
from chatbot2k.scripting.runtime.values import duration_text
from chatbot2k.scripting.runtime.values import field_index
from chatbot2k.scripting.runtime.values import float_text
from chatbot2k.scripting.runtime.values import timestamp_text
from chatbot2k.scripting.runtime.values import unwrap

type Formatter = Callable[[Any], str]


def _bool(value: object) -> str:
    return "true" if value else "false"


def _quoted(value: object) -> str:
    return f'"{escape_text(str(value))}"'


def _duration(value: object) -> str:
    if not (isinstance(value, Duration)):
        raise AssertionError
    return duration_text(value.ms)


def _timestamp(value: object) -> str:
    if not (isinstance(value, Timestamp)):
        raise AssertionError
    return timestamp_text(value.ms)


def _float(value: object) -> str:
    if not (isinstance(value, float)):
        raise AssertionError
    return float_text(value)


_PLAIN: Final[dict[Type, Formatter]] = {
    STRING: str,
    INT: str,
    FLOAT: _float,
    BOOL: _bool,
    DURATION: _duration,
    TIMESTAMP: _timestamp,
}


def formatter(type_: Type, *, debug: bool) -> Formatter:  # noqa: C901, PLR0911
    """The text form of values of `type_`; plain forms exist only for text-like types (the checker makes sure)."""
    if not debug:
        if type_ in _PLAIN:
            return _PLAIN[type_]
        if type_ == USER:
            name: Final = field_index(USER, "name")
            return lambda value: str(value[name])
        if isinstance(type_, EnumType):
            return lambda value: value.variant.name
        return str  # Name types.
    match type_:
        case PrimitiveType() if type_ == STRING or type_.name_type:
            return _quoted
        case PrimitiveType() if type_ in _PLAIN:
            return _PLAIN[type_]
        case PrimitiveType() if type_ == RANGE:
            return repr
        case OptionType(inner=inner):
            inner_text = formatter(inner, debug=True)
            return lambda value: "Option::None" if value is NONE else f"Option::Some({inner_text(unwrap(value))})"
        case ListType(element=element):
            element_text = formatter(element, debug=True)
            return lambda value: "[" + ", ".join(element_text(item) for item in value) + "]"
        case MapType(key=key, value=value_type):
            key_text = formatter(key, debug=True)
            value_text = formatter(value_type, debug=True)
            return lambda value: (
                "[" + ", ".join(f"{key_text(k)}: {value_text(v)}" for k, v in value.items()) + "]" if value else "[:]"
            )
        case RecordType() | StoreEntryType():
            return _record_debug(type_)
        case EnumType():
            return _enum_debug(type_)
        case _:
            return repr


def _record_debug(type_: RecordType | StoreEntryType) -> Formatter:
    fields: Final = type_.fields if isinstance(type_, RecordType) else ()
    name: Final = describe(type_)
    if isinstance(type_, StoreEntryType):
        user_text = formatter(USER, debug=True)
        value_text = formatter(type_.value, debug=True)
        return lambda value: f"{name} {{ user: {user_text(value[0])}, value: {value_text(value[1])} }}"
    texts: list[Formatter] = []

    def text(value: object) -> str:
        if not (isinstance(value, RecordValue)):
            raise AssertionError
        if not texts:  # Lazily: records may contain themselves (through lists, maps and options).
            texts.extend(formatter(field.type, debug=True) for field in fields)
        inside = ", ".join(f"{field.name}: {texts[i](value[i])}" for i, field in enumerate(fields))
        return f"{name} {{ {inside} }}" if inside else f"{name} {{}}"

    return text


def _enum_debug(type_: EnumType) -> Formatter:
    name: Final = describe(type_)
    texts: dict[str, list[Formatter]] = {}

    def text(value: object) -> str:
        if not (isinstance(value, EnumValue)):
            raise AssertionError
        variant = value.variant
        if variant.fields is None:
            return f"{name}::{variant.name}"
        if variant.name not in texts:
            texts[variant.name] = [formatter(field.type, debug=True) for field in variant.fields]
        found = texts[variant.name]
        return f"{name}::{variant.name}({', '.join(found[i](item) for i, item in enumerate(value))})"

    return text
