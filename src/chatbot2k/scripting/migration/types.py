"""The new types the converter works with, written as in the source (`"Int"`, `"List<String>"`, `"TtsResult"`).

Old values are strings, numbers, bools and lists. The converter gives each converted expression its new type, which
can be richer than the old one: the outcome strings of `tts_say` and friends become enums, overlay handles become
`Element`s, and event fields that the old engine returned as text are numbers or bools now. Where an old value meets an
operation that needs the old type, the converter turns the new value back into it (`expressions.coerce`).
"""

from collections.abc import Mapping
from typing import Final
from typing import Optional

from chatbot2k.scripting.catalogue.records import BUILTIN_ENUMS
from chatbot2k.scripting.checker.names import NameKind
from chatbot2k.scripting.checker.names import convert
from chatbot2k.scripting.migration.legacy.data_types import BoolType
from chatbot2k.scripting.migration.legacy.data_types import DataType
from chatbot2k.scripting.migration.legacy.data_types import ListType
from chatbot2k.scripting.migration.legacy.data_types import NumberType
from chatbot2k.scripting.migration.legacy.data_types import StringType

STRING: Final = "String"
INT: Final = "Int"
FLOAT: Final = "Float"
BOOL: Final = "Bool"
ELEMENT: Final = "Element"
UNIT: Final = ""  # A call without a result (`chat.send`).

# The built-in enums whose variants were strings in the old language: the old string of a variant is its name in
# snake_case (`TtsResult::Played` was 'played', `DiscordResult::UnknownChannel` was 'unknown_channel').
_STRING_ENUMS: Final = (
    "TtsResult",
    "DiscordResult",
    "CheckResult",
    "ReviewResult",
    "Language",
    "HypeTrainType",
    "StreamType",
)


def _old_strings(enum: str) -> dict[str, str]:
    return {
        variant.name: convert(variant.name, NameKind.VALUE) or variant.name.lower()
        for variant in BUILTIN_ENUMS[enum].variants
    }


# The old string of each variant, per enum: `OLD_STRINGS["TtsResult"]["Played"] == "played"`.
OLD_STRINGS: Final[Mapping[str, Mapping[str, str]]] = {enum: _old_strings(enum) for enum in _STRING_ENUMS}


def list_of(element: str) -> str:
    return f"List<{element}>"


def element_of(type_: str) -> Optional[str]:
    if type_.startswith("List<") and type_.endswith(">"):
        return type_[len("List<") : -1]
    return None


def is_number(type_: str) -> bool:
    return type_ in {INT, FLOAT}


def old_type(data_type: DataType) -> str:
    """The new type of an old type before anything is known: numbers are `Int` until a value isn't whole."""
    match data_type:
        case StringType():
            return STRING
        case NumberType():
            return INT
        case BoolType():
            return BOOL
        case ListType(of_type=element):
            return list_of(old_type(element))


def join(first: str, second: str, fallback: str) -> str:
    """The type of a variable that gets values of both types: `Float` for `Int` and `Float`, otherwise `fallback`
    (the old type: a rich value is turned back into it)."""
    if first == second:
        return first
    if is_number(first) and is_number(second):
        return FLOAT
    first_element: Final = element_of(first)
    second_element: Final = element_of(second)
    fallback_element: Final = element_of(fallback)
    if first_element is not None and second_element is not None and fallback_element is not None:
        return list_of(join(first_element, second_element, fallback_element))
    return fallback
