"""Built-in functions of language v2 that only have a typed form (#332): they take and return values of any type (maps,
records), which the v1 form (quoted calls, results as text) can't express. So they have no v1 name: `'has'(...)` calls a
script named "has". Their signatures are in `builtin_signatures`; the parser has checked the arguments' types."""

from collections.abc import Awaitable
from collections.abc import Callable
from random import Random
from typing import TYPE_CHECKING
from typing import Final

from chatbot2k.scripting_engine.types.builtin_types import twitch_event_value
from chatbot2k.scripting_engine.types.execution_error import ExecutionError
from chatbot2k.scripting_engine.types.value import BoolValue
from chatbot2k.scripting_engine.types.value import ListValue
from chatbot2k.scripting_engine.types.value import MapValue
from chatbot2k.scripting_engine.types.value import NumberValue
from chatbot2k.scripting_engine.types.value import Value

if TYPE_CHECKING:
    from chatbot2k.scripting_engine.types.execution_context import ExecutionContext
    from chatbot2k.scripting_engine.types.expressions import Expression

type TypedBuiltin = Callable[[list["Expression"], "ExecutionContext"], Awaitable[Value]]

_random: Final = Random()  # noqa: S311


async def _values(arguments: list["Expression"], context: "ExecutionContext") -> list[Value]:
    return [await argument.evaluate(context) for argument in arguments]


def _map(value: Value, function_name: str) -> MapValue:
    if not isinstance(value, MapValue):
        raise ExecutionError(f"'{function_name}' takes a map, got {value.get_data_type()}.")
    return value


async def _event(arguments: list["Expression"], context: "ExecutionContext") -> Value:
    event: Final = context.environment.event
    if event is None:
        raise ExecutionError("'event' is only available in event scripts.")
    return twitch_event_value(event.fields)


async def _has(arguments: list["Expression"], context: "ExecutionContext") -> Value:
    map_value, key = await _values(arguments, context)
    return BoolValue(value=_map(map_value, "has").index_of(key) is not None)


async def _get(arguments: list["Expression"], context: "ExecutionContext") -> Value:
    map_value, key, default = await _values(arguments, context)
    value: Final = _map(map_value, "get").get(key)
    return default if value is None else value


async def _keys(arguments: list["Expression"], context: "ExecutionContext") -> Value:
    map_value: Final = _map((await _values(arguments, context))[0], "keys")
    await context.environment.budget.step(len(map_value.entries))
    return ListValue(element_type=map_value.key_type, elements=[key for key, _ in map_value.entries])


async def _map_values(arguments: list["Expression"], context: "ExecutionContext") -> Value:
    map_value: Final = _map((await _values(arguments, context))[0], "values")
    await context.environment.budget.step(len(map_value.entries))
    return ListValue(element_type=map_value.value_type, elements=[value for _, value in map_value.entries])


async def _without(arguments: list["Expression"], context: "ExecutionContext") -> Value:
    map_value, key = await _values(arguments, context)
    result: Final = _map(map_value, "without")
    await context.environment.budget.step(len(result.entries))
    return result.without(key)


async def _random_int(arguments: list["Expression"], context: "ExecutionContext") -> Value:
    low, high = await _values(arguments, context)
    if not isinstance(low, NumberValue) or not isinstance(high, NumberValue):
        raise ExecutionError("'random_int' takes two numbers.")
    if not low.value.is_integer() or not high.value.is_integer():
        raise ExecutionError(f"'random_int' takes whole numbers, got {low.to_string()} and {high.to_string()}.")
    if low.value > high.value:
        raise ExecutionError(f"'random_int': min ({low.to_string()}) is greater than max ({high.to_string()}).")
    return NumberValue(value=float(_random.randint(int(low.value), int(high.value))))


TYPED_BUILTINS: Final[dict[str, TypedBuiltin]] = {
    "event": _event,
    "has": _has,
    "get": _get,
    "keys": _keys,
    "values": _map_values,
    "without": _without,
    "random_int": _random_int,
}
