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

from chatbot2k.scripting_engine.types.builtin_types import TWITCH_EVENT_TYPE
from chatbot2k.scripting_engine.types.data_types import BoolType
from chatbot2k.scripting_engine.types.data_types import DataType
from chatbot2k.scripting_engine.types.data_types import ListType
from chatbot2k.scripting_engine.types.data_types import MapType
from chatbot2k.scripting_engine.types.data_types import NumberType
from chatbot2k.scripting_engine.types.data_types import StringType

# Whether a function takes arguments of these types.
type _ArgumentCheck = Callable[[Sequence[DataType]], bool]
# The result type of a generic function, from the types of its arguments (which it accepts).
type _ResultOf = Callable[[Sequence[DataType]], DataType]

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
    # For generic functions (`get(map, key, default)`): the result type from the argument types, instead of `result`.
    result_of: Optional[_ResultOf] = None

    def result_for(self, argument_types: Sequence[DataType]) -> Optional[DataType]:
        """The result type of a call with arguments of these types (that the function accepts)."""
        return self.result if self.result_of is None else self.result_of(argument_types)


def _fixed(*types: DataType, optional: int = 0) -> _ArgumentCheck:
    """Exactly these types; the last `optional` ones may be left out."""

    def accepts(arguments: Sequence[DataType]) -> bool:
        return len(types) - optional <= len(arguments) <= len(types) and all(
            argument == expected for argument, expected in zip(arguments, types, strict=False)
        )

    return accepts


def _any_one(arguments: Sequence[DataType]) -> bool:
    return len(arguments) == 1


def _string_list_or_map(arguments: Sequence[DataType]) -> bool:
    return len(arguments) == 1 and isinstance(arguments[0], StringType | ListType | MapType)


def _map_and_key(arguments: Sequence[DataType]) -> bool:
    match arguments:
        case [MapType(key_type=key_type), key]:
            return key == key_type
        case _:
            return False


def _map_key_and_default(arguments: Sequence[DataType]) -> bool:
    match arguments:
        case [MapType(key_type=key_type, value_type=value_type), key, default]:
            return key == key_type and default == value_type
        case _:
            return False


def _one_map(arguments: Sequence[DataType]) -> bool:
    return len(arguments) == 1 and isinstance(arguments[0], MapType)


def _map_argument(arguments: Sequence[DataType]) -> MapType:
    map_type: Final = arguments[0]
    if not isinstance(map_type, MapType):
        raise AssertionError("The argument check accepts only maps here.")
    return map_type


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
    name: str,
    parameters: str,
    result: Optional[DataType],
    accepts: Optional[_ArgumentCheck] = None,
    *,
    result_of: Optional[_ResultOf] = None,
) -> BuiltinSignature:
    return BuiltinSignature(
        name=name, parameters=parameters, result=result, accepts=accepts or _fixed(), result_of=result_of
    )


_SIGNATURES: Final = [
    # Core functions.
    _signature("type", "(value)", _STRING, _any_one),
    _signature("length", "(value: string | list | map)", _NUMBER, _string_list_or_map),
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
    _signature("random_int", "(min: number, max: number)", _NUMBER, _fixed(_NUMBER, _NUMBER)),
    _signature("timestamp", "()", _NUMBER),
    _signature("date", "(format: string)", _STRING, _fixed(_STRING)),
    _signature("trigger", "()", _STRING),
    _signature("read_file", "(path: string)", _STRING, _fixed(_STRING)),
    # Maps (#332).
    _signature("has", "(map: map<K, V>, key: K)", _BOOL, _map_and_key),
    _signature(
        "get",
        "(map: map<K, V>, key: K, default: V)",
        None,
        _map_key_and_default,
        result_of=lambda arguments: _map_argument(arguments).value_type,
    ),
    _signature(
        "keys",
        "(map: map<K, V>)",
        None,
        _one_map,
        result_of=lambda arguments: ListType(of_type=_map_argument(arguments).key_type),
    ),
    _signature(
        "values",
        "(map: map<K, V>)",
        None,
        _one_map,
        result_of=lambda arguments: ListType(of_type=_map_argument(arguments).value_type),
    ),
    _signature("without", "(map: map<K, V>, key: K)", None, _map_and_key, result_of=lambda arguments: arguments[0]),
    # The event of an event script as one record (#332).
    _signature("event", "()", TWITCH_EVENT_TYPE),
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
BUILTIN_DESCRIPTIONS: Final[dict[str, str]] = {
    "type": "The type of the value as text: 'string', 'number', 'bool' or 'list<type>'.",
    "length": "The length of a text, a list or a map (its number of entries).",
    "upper": "The text in uppercase.",
    "lower": "The text in lowercase.",
    "trim": "The text without leading and trailing whitespace.",
    "replace": "The text with every occurrence of 'old' replaced by 'new'.",
    "substring": "The part of the text from index 'start' (inclusive) to 'end' (exclusive, or to the end).",
    "contains": "Whether the text (or list) contains the needle.",
    "starts_with": "Whether the text starts with the prefix.",
    "ends_with": "Whether the text ends with the suffix.",
    "abs": "The absolute value of the number.",
    "round": "The number rounded to the nearest whole number.",
    "floor": "The number rounded down.",
    "ceil": "The number rounded up.",
    "sqrt": "The square root of the number.",
    "pow": "The base to the power of the exponent.",
    "min": "The smallest of the numbers (or of a list of numbers).",
    "max": "The largest of the numbers (or of a list of numbers).",
    "random": "A random number between min and max.",
    "random_int": "A random whole number from min to max (both included).",
    "timestamp": "The current Unix timestamp (seconds since 1970).",
    "date": "The current UTC date and time, formatted with a strftime format, e.g. '%H:%M'.",
    "trigger": "What started the run: 'command', 'reward', or 'event:' and the event's kind.",
    "read_file": "The content of a text file of the bot.",
    "has": "Whether the map has an entry with the key.",
    "get": "The value of the map's entry with the key, or the default if there is none.",
    "keys": "The keys of the map, in the order they were added.",
    "values": "The values of the map, in the order of their keys.",
    "without": "A copy of the map without the entry with the key.",
    "event": "The event the script runs for, as a TwitchEvent record (e.g. event().kind, event().user.name).",
    "chat_send": "Sends a chat message right away (before the script's output).",
    "discord_send": "Posts a message to a Discord channel right away.",
    "tts_say": "Reads the text out on the overlay (in the language, or the detected one) and waits until it is done.",
    "text_check": "Checks the text against the terms of the text moderation.",
    "text_clean": "The text without links and noise (long runs of digits or symbols).",
    "text_language": "Guesses the language of the text: 'en' or 'de'.",
    "moderator_review": "Asks a moderator whether the text may be used, and waits for the answer.",
    "redeem_user": "The display name of the viewer who redeemed the reward.",
    "redeem_user_login": "The login of the viewer who redeemed the reward.",
    "redeem_input": "The text the viewer entered, cleaned up.",
    "redeem_input_raw": "The text exactly as the viewer entered it.",
    "redeem_reward": "The title of the reward.",
    "redeem_cost": "The cost of the reward in channel points.",
    "redeem_fulfill": "Marks the redemption as fulfilled.",
    "redeem_refund": "Refunds the channel points, with a reason.",
    "event_type": "The kind of event, e.g. 'follow', 'cheer' or 'raid' (older form of event().kind).",
    "event_user": "The display name of the viewer who caused the event (older form of event().user.name).",
    "event_user_login": "The login of the viewer who caused the event (older form of event().user.login).",
    "event_field": "A field of the event, e.g. 'bits', 'months' or 'viewers' (as text; older form of event()).",
    "overlay_show": "Shows an element of a template on the overlay; returns its handle.",
    "overlay_hide": "Lets the element leave; whether it was still shown.",
    "overlay_wait": "Waits until the element has been shown for a while; whether it is still shown.",
    "overlay_persist": "Keeps the element after the script has ended; whether it is still shown.",
    "overlay_connected": "Whether an overlay is connected.",
    "sound_play": "Plays a sound in the mixer channel 'Overlay'.",
    "lane_busy": "Whether a run is running or waiting in the lane (its own lane, too).",
}
