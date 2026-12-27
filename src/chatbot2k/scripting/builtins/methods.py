# ruff: noqa: B901 (the higher-order methods are generators that pause with `yield` and `return` their result)
"""The methods of built-in types (spec §6.4), by receiver type name and method name (see `runtime.run` for the calling
convention).

Methods count the elements they create or visit, and sort comparisons, as steps (§7.3); lambdas count their own
calls. The higher-order methods (those taking lambdas) are generator functions that pause after every
`HIGHER_ORDER_YIELD_ELEMENTS` elements or comparisons. Option values follow `runtime.values`: an element returned as
`T?` is wrapped with `wrap()`, which boxes it only if it's an option value itself.
"""

import math
import re
from collections.abc import Callable
from collections.abc import Generator
from collections.abc import Iterator
from collections.abc import Mapping
from datetime import UTC
from datetime import datetime
from typing import Any
from typing import Final

from chatbot2k.scripting.catalogue.records import BUILTIN_ENUMS
from chatbot2k.scripting.checker.types import FLOAT
from chatbot2k.scripting.checker.types import USER
from chatbot2k.scripting.checker.types import ListType
from chatbot2k.scripting.checker.types import Type
from chatbot2k.scripting.compiler.operators import checked_int
from chatbot2k.scripting.compiler.operators import int_too_large
from chatbot2k.scripting.compiler.operators import not_finite
from chatbot2k.scripting.runtime.errors import ScriptFailure
from chatbot2k.scripting.runtime.run import HIGHER_ORDER_YIELD_ELEMENTS
from chatbot2k.scripting.runtime.run import Native
from chatbot2k.scripting.runtime.run import PerType
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.values import INT_LIMIT
from chatbot2k.scripting.runtime.values import NONE
from chatbot2k.scripting.runtime.values import Duration
from chatbot2k.scripting.runtime.values import RangeValue
from chatbot2k.scripting.runtime.values import Timestamp
from chatbot2k.scripting.runtime.values import field_index
from chatbot2k.scripting.runtime.values import unwrap
from chatbot2k.scripting.runtime.values import variant_value
from chatbot2k.scripting.runtime.values import wrap

type Value = Any
type Items = tuple[Value, ...]
type Lambda = Callable[..., Value]
type Pausing = Generator[None, None, Value]

_N: Final = HIGHER_ORDER_YIELD_ELEMENTS


def _chunks(items: Items) -> Iterator[tuple[Items, bool]]:
    """`items` in chunks of `_N`, each with whether more follow (then the caller pauses after it)."""
    for start in range(0, len(items), _N):
        yield items[start : start + _N], start + _N < len(items)


def _clamp(index: int, length: int) -> int:
    return max(0, min(index, length))


def _sort_comparisons(length: int) -> int:
    """The comparisons a sort of `length` elements is counted with: `n·⌈log2 n⌉`."""
    return length * max(1, (length - 1).bit_length()) if length > 1 else 0


# `String`.


def _string_length(_run: Run, text: str) -> int:
    return len(text)


def _string_is_empty(_run: Run, text: str) -> bool:
    return not text


def _upper(_run: Run, text: str) -> str:
    return text.upper()


def _lower(_run: Run, text: str) -> str:
    return text.lower()


def _trim(_run: Run, text: str) -> str:
    return text.strip()


def _trim_start(_run: Run, text: str) -> str:
    return text.lstrip()


def _trim_end(_run: Run, text: str) -> str:
    return text.rstrip()


def _string_contains(_run: Run, text: str, part: str) -> bool:
    return part in text


def _starts_with(_run: Run, text: str, prefix: str) -> bool:
    return text.startswith(prefix)


def _ends_with(_run: Run, text: str, suffix: str) -> bool:
    return text.endswith(suffix)


def _replace(run: Run, text: str, old: str, new: str) -> str:
    result: Final = text.replace(old, new)
    run.count(len(result))  # Characters created: repeated replacing can't grow a text without bound.
    return result


def _split(run: Run, text: str, separator: str) -> Items:
    if not separator:
        raise ScriptFailure("`split` needs a separator that isn't empty: use `chars()` to get the characters")
    parts: Final = tuple(text.split()) if separator == " " else tuple(text.split(separator))
    run.count(len(parts))
    return parts


def _substring(_run: Run, text: str, start: int, end: Value) -> str:
    first: Final = _clamp(start, len(text))
    last: Final = len(text) if end is NONE else _clamp(end, len(text))
    return text[first:last] if first <= last else ""


def _char_at(_run: Run, text: str, index: int) -> Value:
    return text[index] if 0 <= index < len(text) else NONE


def _chars(run: Run, text: str) -> Items:
    run.count(len(text))
    return tuple(text)


def _string_index_of(_run: Run, text: str, part: str) -> Value:
    index: Final = text.find(part)
    return NONE if index < 0 else index


def _repeat(run: Run, text: str, count: int) -> str:
    run.count(len(text) * max(count, 0))  # Before building it: a huge count fails on the budget, not on memory.
    return text * count


def _matches(_run: Run, text: str, regex: str) -> bool:
    try:
        return re.search(regex, text) is not None
    except re.error as error:
        raise ScriptFailure(f"`{regex}` isn't a valid regular expression: {error}") from None


# `Int` and `Float`.


def _abs(_run: Run, number: Value) -> Value:
    return abs(number)


def _min(_run: Run, number: Value, other: Value) -> Value:
    return min(number, other)


def _max(_run: Run, number: Value, other: Value) -> Value:
    return max(number, other)


def _number_clamp(_run: Run, number: Value, low: Value, high: Value) -> Value:
    return max(low, min(high, number))


def _int_pow(_run: Run, base: int, exponent: int) -> int:
    if exponent < 0:
        raise ScriptFailure(f"`pow` of a whole number needs an exponent ≥ 0, got {exponent}")
    if abs(base) > 1 and (abs(base).bit_length() - 1) * exponent > INT_LIMIT.bit_length():
        raise int_too_large(None)  # Before computing it: the result has more than 4096 bits.
    return checked_int(base**exponent, None)


def _float_pow(_run: Run, base: float, exponent: float) -> float:
    try:
        result: Final = math.pow(base, exponent)
    except (OverflowError, ValueError):
        raise not_finite(None) from None
    if not math.isfinite(result):
        raise not_finite(None)
    return result


def _sqrt(_run: Run, number: float) -> float:
    if number < 0:
        raise ScriptFailure(f"`sqrt` of a negative number ({number!r})")
    return math.sqrt(number)


def _round(_run: Run, number: float) -> int:
    return round(number)  # Half to even.


def _floor(_run: Run, number: float) -> int:
    return math.floor(number)


def _ceil(_run: Run, number: float) -> int:
    return math.ceil(number)


def _to_fixed(run: Run, number: float, digits: int) -> str:
    if digits < 0:
        raise ScriptFailure(f"`to_fixed` needs a number of decimals ≥ 0, got {digits}")
    run.count(digits)  # Characters created.
    return f"{number:.{digits}f}"


# `Duration` and `Timestamp`.


def _total_ms(_run: Run, duration: Duration) -> int:
    return duration.ms


def _total_seconds(_run: Run, duration: Duration) -> float:
    return duration.ms / 1000


def _format(run: Run, timestamp: Timestamp, pattern: str) -> str:
    try:
        moment: Final = datetime.fromtimestamp(timestamp.ms / 1000, UTC)
    except (OverflowError, OSError, ValueError):
        raise ScriptFailure("the time is outside the years 1 to 9999 and can't be formatted") from None
    result: Final = moment.strftime(pattern)
    run.count(len(result))
    return result


def _unix(_run: Run, timestamp: Timestamp) -> int:
    return timestamp.ms // 1000


# `List<T>`.


def _length(_run: Run, items: Items | dict[Value, Value]) -> int:
    return len(items)


def _is_empty(_run: Run, items: Items | dict[Value, Value]) -> bool:
    return not items


def _get(_run: Run, items: Items, index: int) -> Value:
    return wrap(items[index]) if 0 <= index < len(items) else NONE


def _first(_run: Run, items: Items) -> Value:
    return wrap(items[0]) if items else NONE


def _last(_run: Run, items: Items) -> Value:
    return wrap(items[-1]) if items else NONE


def _position(run: Run, items: Items, x: Value) -> int:
    """The index of the first element equal to `x`, or -1; counts the elements visited."""
    for index, item in enumerate(items):
        if item == x:
            run.count(index + 1)
            return index
    run.count(len(items))
    return -1


def _list_contains(run: Run, items: Items, x: Value) -> bool:
    return _position(run, items, x) >= 0


def _list_index_of(run: Run, items: Items, x: Value) -> Value:
    index: Final = _position(run, items, x)
    return NONE if index < 0 else index


def _map(run: Run, items: Items, f: Lambda) -> Pausing:
    result: Final[list[Value]] = []
    for chunk, more in _chunks(items):
        run.count(len(chunk))
        result.extend([f(item) for item in chunk])
        if more:
            yield
    return tuple(result)


def _filter(run: Run, items: Items, f: Lambda) -> Pausing:
    result: Final[list[Value]] = []
    for chunk, more in _chunks(items):
        run.count(len(chunk))
        result.extend([item for item in chunk if f(item)])
        if more:
            yield
    return tuple(result)


def _fold(run: Run, items: Items, initial: Value, f: Lambda) -> Pausing:
    accumulator = initial
    for chunk, more in _chunks(items):
        run.count(len(chunk))
        for item in chunk:
            accumulator = f(accumulator, item)
        if more:
            yield
    return accumulator


def _find_index(run: Run, items: Items, f: Lambda, *, wanted: bool) -> Generator[None, None, int]:
    """The index of the first element for which `f` gives `wanted`, or -1; counts the elements visited."""
    for start in range(0, len(items), _N):
        for index in range(start, min(start + _N, len(items))):
            if bool(f(items[index])) is wanted:
                run.count(index - start + 1)
                return index
        run.count(min(_N, len(items) - start))
        if start + _N < len(items):
            yield
    return -1


def _any(run: Run, items: Items, f: Lambda) -> Pausing:
    return (yield from _find_index(run, items, f, wanted=True)) >= 0


def _all(run: Run, items: Items, f: Lambda) -> Pausing:
    return (yield from _find_index(run, items, f, wanted=False)) < 0


def _find(run: Run, items: Items, f: Lambda) -> Pausing:
    index: Final = yield from _find_index(run, items, f, wanted=True)
    return NONE if index < 0 else wrap(items[index])


def _count(run: Run, items: Items, f: Lambda) -> Pausing:
    found = 0
    for chunk, more in _chunks(items):
        run.count(len(chunk))
        found += sum(1 for item in chunk if f(item))
        if more:
            yield
    return found


def _sort(run: Run, items: Items) -> Items:
    run.count(_sort_comparisons(len(items)))
    return tuple(sorted(items))


def _sort_by(run: Run, items: Items, less: Lambda) -> Pausing:
    """A stable bottom-up merge sort that takes an element of the right run only if it's `less` than the left one."""
    current: list[Value] = list(items)
    comparisons = 0
    width = 1
    while width < len(current):
        merged: list[Value] = []
        for low in range(0, len(current), 2 * width):
            left = current[low : low + width]
            right = current[low + width : low + 2 * width]
            i = j = 0
            while i < len(left) and j < len(right):
                run.count(1)
                comparisons += 1
                if less(right[j], left[i]):
                    merged.append(right[j])
                    j += 1
                else:
                    merged.append(left[i])
                    i += 1
                if comparisons >= _N:
                    comparisons = 0
                    yield
            merged.extend(left[i:])
            merged.extend(right[j:])
        current = merged
        width *= 2
    return tuple(current)


def _sort_by_key(run: Run, items: Items, key: Lambda) -> Pausing:
    keys: Final[list[Value]] = []
    for chunk, more in _chunks(items):
        run.count(len(chunk))
        keys.extend([key(item) for item in chunk])
        if more:
            yield
    run.count(_sort_comparisons(len(items)))
    order: Final = sorted(range(len(items)), key=keys.__getitem__)  # Stable.
    return tuple(items[index] for index in order)


def _reverse(run: Run, items: Items) -> Items:
    run.count(len(items))
    return items[::-1]


def _take(run: Run, items: Items, n: int) -> Items:
    result: Final = items[: max(n, 0)]
    run.count(len(result))
    return result


def _skip(run: Run, items: Items, n: int) -> Items:
    result: Final = items[max(n, 0) :]
    run.count(len(result))
    return result


def _slice(run: Run, items: Items, start: int, end: Value) -> Items:
    first: Final = _clamp(start, len(items))
    last: Final = len(items) if end is NONE else _clamp(end, len(items))
    result: Final = items[first:last] if first <= last else ()
    run.count(len(result))
    return result


def _list_with(run: Run, items: Items, index: int, value: Value) -> Items:
    if not 0 <= index < len(items):
        raise ScriptFailure(f"the index {index} is outside the list (length {len(items)})")
    run.count(len(items))
    return (*items[:index], value, *items[index + 1 :])


def _join(run: Run, items: Items, separator: str) -> str:
    run.count(len(items))
    return separator.join(items)


def _sum_of(element: Type) -> Native:
    if element == FLOAT:

        def sum_floats(run: Run, items: Items) -> float:
            run.count(len(items))
            result: Final = math.fsum(items) if items else 0.0
            if not math.isfinite(result):
                raise not_finite(None)
            return result

        return sum_floats

    def sum_ints(run: Run, items: Items) -> int:
        run.count(len(items))
        return checked_int(sum(items), None)

    return sum_ints


def _sum(receiver: Type) -> Native:
    if not isinstance(receiver, ListType):
        raise AssertionError(receiver)
    return _sum_of(receiver.element)


def _list_min(run: Run, items: Items) -> Value:
    run.count(len(items))
    return wrap(min(items)) if items else NONE


def _list_max(run: Run, items: Items) -> Value:
    run.count(len(items))
    return wrap(max(items)) if items else NONE


def _distinct(run: Run, items: Items) -> Items:
    """The first occurrence of each element, in order (by the equality of §4.8.1)."""
    run.count(len(items))
    try:
        return tuple(dict.fromkeys(items))
    except TypeError:  # Elements that contain maps can't be hashed: compare them one by one.
        result: Final[list[Value]] = []
        for item in items:
            if item not in result:
                run.count(len(result))
                result.append(item)
        return tuple(result)


# `Map<K, V>`.


def _map_get(_run: Run, items: dict[Value, Value], key: Value) -> Value:
    return wrap(items[key]) if key in items else NONE


def _has(_run: Run, items: dict[Value, Value], key: Value) -> bool:
    return key in items


def _keys(run: Run, items: dict[Value, Value]) -> Items:
    run.count(len(items))
    return tuple(items)


def _values(run: Run, items: dict[Value, Value]) -> Items:
    run.count(len(items))
    return tuple(items.values())


def _map_with(run: Run, items: dict[Value, Value], key: Value, value: Value) -> dict[Value, Value]:
    run.count(len(items) + 1)
    result: Final = dict(items)
    result[key] = value  # A replaced value keeps its position.
    return result


def _without(run: Run, items: dict[Value, Value], key: Value) -> dict[Value, Value]:
    run.count(len(items))
    result: Final = dict(items)
    result.pop(key, None)
    return result


def _map_values(run: Run, items: dict[Value, Value], f: Lambda) -> Pausing:
    result: Final[dict[Value, Value]] = {}
    for chunk, more in _chunks(tuple(items.items())):
        run.count(len(chunk))
        for key, value in chunk:
            result[key] = f(value)
        if more:
            yield
    return result


def _map_filter(run: Run, items: dict[Value, Value], f: Lambda) -> Pausing:
    result: Final[dict[Value, Value]] = {}
    for chunk, more in _chunks(tuple(items.items())):
        run.count(len(chunk))
        for key, value in chunk:
            if f(key, value):
                result[key] = value
        if more:
            yield
    return result


# `Option<T>`.


def _is_some(_run: Run, option: Value) -> bool:
    return option is not NONE


def _is_none(_run: Run, option: Value) -> bool:
    return option is NONE


def _unwrap_or(_run: Run, option: Value, default: Value) -> Value:
    return default if option is NONE else unwrap(option)


def _unwrap(_run: Run, option: Value) -> Value:
    if option is NONE:
        raise ScriptFailure("`unwrap()` on `none`")
    return unwrap(option)


def _option_map(_run: Run, option: Value, f: Lambda) -> Value:
    return NONE if option is NONE else wrap(f(unwrap(option)))


# `Range`.


def _range_contains(_run: Run, range_: RangeValue, x: int) -> bool:
    return x in range_.range


def _range_length(_run: Run, range_: RangeValue) -> int:
    return max(0, range_.range.stop - range_.range.start)  # `len()` would fail beyond `sys.maxsize`.


def _to_list(run: Run, range_: RangeValue) -> Items:
    run.count(_range_length(run, range_))
    return tuple(range_.range)


def _rev(run: Run, range_: RangeValue) -> Items:
    run.count(_range_length(run, range_))
    return tuple(reversed(range_.range))


# `User`.

_LEVEL: Final = field_index(USER, "level")
_LEVELS: Final = BUILTIN_ENUMS["Level"]
_ORDER: Final = {variant.name: index for index, variant in enumerate(_LEVELS.variants)}  # Regular < … < Broadcaster.
_MODERATOR: Final = variant_value(_LEVELS, "Moderator")
_VIP: Final = variant_value(_LEVELS, "Vip")
_BROADCASTER: Final = variant_value(_LEVELS, "Broadcaster")


def _is_moderator(_run: Run, user: Items) -> bool:
    return user[_LEVEL] in (_MODERATOR, _BROADCASTER)


def _is_vip(_run: Run, user: Items) -> bool:
    return user[_LEVEL] == _VIP


def _is_broadcaster(_run: Run, user: Items) -> bool:
    return user[_LEVEL] == _BROADCASTER


def _has_level(_run: Run, user: Items, minimum: Value) -> bool:
    return _ORDER[user[_LEVEL].variant.name] >= _ORDER[minimum.variant.name]


METHODS: Final[Mapping[tuple[str, str], Native | PerType]] = {
    ("String", "length"): _string_length,
    ("String", "is_empty"): _string_is_empty,
    ("String", "upper"): _upper,
    ("String", "lower"): _lower,
    ("String", "trim"): _trim,
    ("String", "trim_start"): _trim_start,
    ("String", "trim_end"): _trim_end,
    ("String", "contains"): _string_contains,
    ("String", "starts_with"): _starts_with,
    ("String", "ends_with"): _ends_with,
    ("String", "replace"): _replace,
    ("String", "split"): _split,
    ("String", "substring"): _substring,
    ("String", "char_at"): _char_at,
    ("String", "chars"): _chars,
    ("String", "index_of"): _string_index_of,
    ("String", "repeat"): _repeat,
    ("String", "matches"): _matches,
    **{(number, "abs"): _abs for number in ("Int", "Float")},
    **{(number, "min"): _min for number in ("Int", "Float")},
    **{(number, "max"): _max for number in ("Int", "Float")},
    **{(number, "clamp"): _number_clamp for number in ("Int", "Float")},
    ("Int", "pow"): _int_pow,
    ("Float", "pow"): _float_pow,
    ("Float", "sqrt"): _sqrt,
    ("Float", "round"): _round,
    ("Float", "floor"): _floor,
    ("Float", "ceil"): _ceil,
    ("Float", "to_fixed"): _to_fixed,
    ("Duration", "total_ms"): _total_ms,
    ("Duration", "total_seconds"): _total_seconds,
    ("Timestamp", "format"): _format,
    ("Timestamp", "unix"): _unix,
    ("List", "length"): _length,
    ("List", "is_empty"): _is_empty,
    ("List", "get"): _get,
    ("List", "first"): _first,
    ("List", "last"): _last,
    ("List", "contains"): _list_contains,
    ("List", "index_of"): _list_index_of,
    ("List", "map"): _map,
    ("List", "filter"): _filter,
    ("List", "fold"): _fold,
    ("List", "any"): _any,
    ("List", "all"): _all,
    ("List", "find"): _find,
    ("List", "count"): _count,
    ("List", "sort"): _sort,
    ("List", "sort_by"): _sort_by,
    ("List", "sort_by_key"): _sort_by_key,
    ("List", "reverse"): _reverse,
    ("List", "take"): _take,
    ("List", "skip"): _skip,
    ("List", "slice"): _slice,
    ("List", "with"): _list_with,
    ("List", "join"): _join,
    ("List", "sum"): PerType(_sum),
    ("List", "min"): _list_min,
    ("List", "max"): _list_max,
    ("List", "distinct"): _distinct,
    ("Map", "length"): _length,
    ("Map", "is_empty"): _is_empty,
    ("Map", "get"): _map_get,
    ("Map", "has"): _has,
    ("Map", "keys"): _keys,
    ("Map", "values"): _values,
    ("Map", "with"): _map_with,
    ("Map", "without"): _without,
    ("Map", "map_values"): _map_values,
    ("Map", "filter"): _map_filter,
    ("Option", "is_some"): _is_some,
    ("Option", "is_none"): _is_none,
    ("Option", "unwrap_or"): _unwrap_or,
    ("Option", "unwrap"): _unwrap,
    ("Option", "map"): _option_map,
    ("Range", "contains"): _range_contains,
    ("Range", "length"): _range_length,
    ("Range", "to_list"): _to_list,
    ("Range", "rev"): _rev,
    ("User", "is_moderator"): _is_moderator,
    ("User", "is_vip"): _is_vip,
    ("User", "is_broadcaster"): _is_broadcaster,
    ("User", "has_level"): _has_level,
}
