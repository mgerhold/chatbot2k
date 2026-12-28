"""The static signatures of the built-in functions, for the typed call forms of language v2 (#329, #327):

- bare calls of a core function or a flat name: `length(names)`, `chat_send('hi')`;
- namespaced calls: `chat.send('hi')`, `redeem.cost()`.

Their arguments are checked when the script is saved, and they return typed values: `length(x)` is a `number`,
`contains(...)` a `bool`, and functions with an effect like `chat_send` return nothing, so they can only stand as call
statements. The quoted v1 form (`'length'(x)`) is unchanged: it returns a `string` and checks its arguments when it
runs.

Calls run the functions of `BUILTIN_FUNCTIONS` (by their v1 name): this module only adds the types. A built-in without
a signature here can only be called with its quoted name.
"""

from collections.abc import Callable
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting.migration.legacy.data_types import BoolType
from chatbot2k.scripting.migration.legacy.data_types import DataType
from chatbot2k.scripting.migration.legacy.data_types import ListType
from chatbot2k.scripting.migration.legacy.data_types import NumberType
from chatbot2k.scripting.migration.legacy.data_types import StringType

# Whether a function takes arguments of these types.
type _ArgumentCheck = Callable[[Sequence[DataType]], bool]

_NUMBER: Final = NumberType()
_STRING: Final = StringType()
_BOOL: Final = BoolType()


@final
@dataclass(frozen=True)
class BuiltinSignature:
    """The types of a built-in function."""

    # The v1 name, under which `BUILTIN_FUNCTIONS` has the function.
    name: str
    # The parameters for messages, e.g. "(text: string, language: string = detected)".
    parameters: str
    # `None`: the function returns nothing.
    result: Optional[DataType]
    accepts: _ArgumentCheck


def _fixed(*types: DataType, optional: int = 0) -> _ArgumentCheck:
    """Exactly these types; the last `optional` ones may be left out."""

    def accepts(arguments: Sequence[DataType]) -> bool:
        return len(types) - optional <= len(arguments) <= len(types) and all(
            argument == expected for argument, expected in zip(arguments, types, strict=False)
        )

    return accepts


def _any_one(arguments: Sequence[DataType]) -> bool:
    return len(arguments) == 1


def _string_or_list(arguments: Sequence[DataType]) -> bool:
    return len(arguments) == 1 and isinstance(arguments[0], StringType | ListType)


def _contains(arguments: Sequence[DataType]) -> bool:
    match arguments:
        case [StringType(), StringType()]:
            return True
        case [ListType(of_type=element_type), needle]:
            return needle == element_type
        case _:
            return False


def _numbers_or_list_of_numbers(arguments: Sequence[DataType]) -> bool:
    if len(arguments) == 1 and arguments[0] == ListType(of_type=_NUMBER):
        return True
    return len(arguments) >= 1 and all(argument == _NUMBER for argument in arguments)


def _signature(
    name: str, parameters: str, result: Optional[DataType], accepts: Optional[_ArgumentCheck] = None
) -> BuiltinSignature:
    return BuiltinSignature(name=name, parameters=parameters, result=result, accepts=accepts or _fixed())


_SIGNATURES: Final = [
    # Core functions.
    _signature("type", "(value)", _STRING, _any_one),
    _signature("length", "(value: string | list)", _NUMBER, _string_or_list),
    _signature("upper", "(text: string)", _STRING, _fixed(_STRING)),
    _signature("lower", "(text: string)", _STRING, _fixed(_STRING)),
    _signature("trim", "(text: string)", _STRING, _fixed(_STRING)),
    _signature("replace", "(text: string, old: string, new: string)", _STRING, _fixed(_STRING, _STRING, _STRING)),
    _signature(
        "substring",
        "(text: string, start: number, end: number = length)",
        _STRING,
        _fixed(_STRING, _NUMBER, _NUMBER, optional=1),
    ),
    _signature("contains", "(haystack: string, needle: string) or (haystack: list<T>, needle: T)", _BOOL, _contains),
    _signature("starts_with", "(text: string, prefix: string)", _BOOL, _fixed(_STRING, _STRING)),
    _signature("ends_with", "(text: string, suffix: string)", _BOOL, _fixed(_STRING, _STRING)),
    _signature("abs", "(n: number)", _NUMBER, _fixed(_NUMBER)),
    _signature("round", "(n: number)", _NUMBER, _fixed(_NUMBER)),
    _signature("floor", "(n: number)", _NUMBER, _fixed(_NUMBER)),
    _signature("ceil", "(n: number)", _NUMBER, _fixed(_NUMBER)),
    _signature("sqrt", "(n: number)", _NUMBER, _fixed(_NUMBER)),
    _signature("pow", "(base: number, exponent: number)", _NUMBER, _fixed(_NUMBER, _NUMBER)),
    _signature("min", "(numbers: number, ...) or (numbers: list<number>)", _NUMBER, _numbers_or_list_of_numbers),
    _signature("max", "(numbers: number, ...) or (numbers: list<number>)", _NUMBER, _numbers_or_list_of_numbers),
    _signature("random", "(min: number, max: number)", _NUMBER, _fixed(_NUMBER, _NUMBER)),
    _signature("timestamp", "()", _NUMBER),
    _signature("date", "(format: string)", _STRING, _fixed(_STRING)),
    _signature("trigger", "()", _STRING),
    _signature("read_file", "(path: string)", _STRING, _fixed(_STRING)),
    # Flat names of namespaced functions (`NAMESPACED_BUILTINS`).
    _signature("chat_send", "(text: string)", None, _fixed(_STRING)),
    _signature("discord_send", "(channel: string, text: string)", _STRING, _fixed(_STRING, _STRING)),
    _signature("tts_say", "(text: string, language: string = detected)", _STRING, _fixed(_STRING, _STRING, optional=1)),
    _signature("text_check", "(text: string)", _STRING, _fixed(_STRING)),
    _signature("text_clean", "(text: string)", _STRING, _fixed(_STRING)),
    _signature("text_language", "(text: string)", _STRING, _fixed(_STRING)),
    _signature("moderator_review", "(text: string)", _STRING, _fixed(_STRING)),
    _signature("redeem_user", "()", _STRING),
    _signature("redeem_user_login", "()", _STRING),
    _signature("redeem_input", "()", _STRING),
    _signature("redeem_input_raw", "()", _STRING),
    _signature("redeem_reward", "()", _STRING),
    _signature("redeem_cost", "()", _NUMBER),
    _signature("redeem_fulfill", "()", None),
    _signature("redeem_refund", "(reason: string)", None, _fixed(_STRING)),
    # The interim event functions of #340 (replaced by `event()` with records, #332).
    _signature("event_type", "()", _STRING),
    _signature("event_user", "()", _STRING),
    _signature("event_user_login", "()", _STRING),
    _signature("event_field", "(name: string)", _STRING, _fixed(_STRING)),
    # The overlay (#347). `overlay_hide`, `overlay_wait` and `overlay_persist` tell whether the element still shows.
    _signature(
        "overlay_show",
        "(template: string, text: string = '', animation: string = template's, layer: string = default)",
        _STRING,
        _fixed(_STRING, _STRING, _STRING, _STRING, optional=3),
    ),
    _signature(
        "overlay_hide", "(handle: string, animation: string = template's)", _BOOL, _fixed(_STRING, _STRING, optional=1)
    ),
    _signature(
        "overlay_wait",
        "(handle: string, milliseconds: number = template's duration)",
        _BOOL,
        _fixed(_STRING, _NUMBER, optional=1),
    ),
    _signature("overlay_persist", "(handle: string)", _BOOL, _fixed(_STRING)),
    _signature("overlay_connected", "()", _BOOL),
    _signature("sound_play", "(sound: string)", None, _fixed(_STRING)),
    # Lanes (#342).
    _signature("lane_busy", "(lane: string)", _BOOL, _fixed(_STRING)),
]

BUILTIN_SIGNATURES: Final[dict[str, BuiltinSignature]] = {signature.name: signature for signature in _SIGNATURES}

# The namespaced names of built-in functions, with their flat (v1) names.
NAMESPACED_BUILTINS: Final[dict[str, str]] = {
    "chat.send": "chat_send",
    "discord.send": "discord_send",
    "tts.say": "tts_say",
    "text.check": "text_check",
    "text.clean": "text_clean",
    "text.language": "text_language",
    "text.review": "moderator_review",
    "redeem.user": "redeem_user",
    "redeem.user_login": "redeem_user_login",
    "redeem.input": "redeem_input",
    "redeem.input_raw": "redeem_input_raw",
    "redeem.reward": "redeem_reward",
    "redeem.cost": "redeem_cost",
    "redeem.fulfill": "redeem_fulfill",
    "redeem.refund": "redeem_refund",
    "overlay.show": "overlay_show",
    "overlay.hide": "overlay_hide",
    "overlay.wait": "overlay_wait",
    "overlay.persist": "overlay_persist",
    "overlay.connected": "overlay_connected",
    "sound.play": "sound_play",
    "lane.busy": "lane_busy",
}

# The names of the built-in namespaces, also those of planned functions (libraries can't be imported under them).
BUILTIN_NAMESPACES: Final = frozenset(
    {"chat", "discord", "lane", "obs", "overlay", "raid", "redeem", "script", "sound", "store", "stream", "text", "tts"}
)

# One-line descriptions of the built-in functions with a signature (by their v1 name), e.g. for the tooltips of the
# visual script editor (#436). The README's section "Built-in Functions" has the details.


# The v1 names of all built-in functions (the keys of the old engine's `BUILTIN_FUNCTIONS`): the parser tells a function
# that can only be called with its quoted name (`'redeem_fulfill'()`) from an unknown one by it.
# (Every one of them has a signature.)
BUILTIN_FUNCTIONS: Final = frozenset(BUILTIN_SIGNATURES)
