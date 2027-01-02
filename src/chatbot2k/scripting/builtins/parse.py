"""`parse<T>(s) ~> T?` (spec §4.13): text to a value, `none` when the text doesn't fit.

The compiler calls it with the target type before the text (see `runtime.run`). The checker allows only the targets
of §4.13: `Int`, `Float`, `Bool`, `Duration`, the name types and enums without data (not `Trigger`).
"""

import math
import re
from collections.abc import Callable
from typing import Final
from typing import Optional

from chatbot2k.scripting.builtins.host import host_of
from chatbot2k.scripting.checker.types import BOOL
from chatbot2k.scripting.checker.types import DURATION
from chatbot2k.scripting.checker.types import FLOAT
from chatbot2k.scripting.checker.types import INT
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.checker.types import PrimitiveType
from chatbot2k.scripting.checker.types import Type
from chatbot2k.scripting.runtime.run import Native
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.values import INT_LIMIT
from chatbot2k.scripting.runtime.values import NONE
from chatbot2k.scripting.runtime.values import Duration
from chatbot2k.scripting.runtime.values import EnumValue
from chatbot2k.scripting.runtime.values import variant_value

_INT: Final = re.compile(r"[+-]?[0-9]+(?:_[0-9]+)*")
_FLOAT: Final = re.compile(r"[+-]?(?:[0-9_]+\.?[0-9_]*|\.[0-9_]+)(?:[eE][+-]?[0-9_]+)?")
_BOOLS: Final = {"true": True, "yes": True, "on": True, "false": False, "no": False, "off": False}
_DURATION_PART: Final = re.compile(r"([0-9]+)\s*(ms|h|m|s)", re.IGNORECASE)
_UNITS: Final = {"h": 3_600_000, "m": 60_000, "s": 1_000, "ms": 1}  # Largest first.
_MAX_DIGITS: Final = len(str(INT_LIMIT))


def parse_int(text: str) -> Optional[int]:
    """An optional sign, decimal digits, `_` separators; surrounding whitespace is ignored."""
    stripped: Final = text.strip()
    if _INT.fullmatch(stripped) is None or len(stripped) > _MAX_DIGITS + 1 + stripped.count("_"):
        return None
    value: Final = int(stripped)
    return value if -INT_LIMIT <= value <= INT_LIMIT else None


def parse_float(text: str) -> Optional[float]:
    """Python's `float` syntax without `nan` and `inf` (and nothing that overflows to infinity); `3` is `3.0`."""
    stripped: Final = text.strip()
    if _FLOAT.fullmatch(stripped) is None:
        return None
    try:
        value: Final = float(stripped)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def parse_bool(text: str) -> Optional[bool]:
    """`true`/`false`, `yes`/`no`, `on`/`off`, case-insensitive."""
    return _BOOLS.get(text.strip().lower())


def parse_duration(text: str) -> Optional[Duration]:
    """The forms of command arguments (§5.4): `500ms`, `30s`, `5m`, `1h`, combinations largest unit first (`1m30s`,
    `1h 5m`), each unit at most once, or a bare number of seconds."""
    stripped: Final = text.strip()
    if stripped.isascii() and stripped.isdigit():
        return Duration(int(stripped) * 1000) if len(stripped) <= _MAX_DIGITS else None
    total = 0
    position = 0
    last_unit = -1
    while position < len(stripped):
        found = _DURATION_PART.match(stripped, position)
        if found is None:
            return None
        unit = list(_UNITS).index(found.group(2).lower())
        if unit <= last_unit or len(found.group(1)) > _MAX_DIGITS:
            return None
        last_unit = unit
        total += int(found.group(1)) * _UNITS[found.group(2).lower()]
        position = found.end()
        while position < len(stripped) and stripped[position].isspace():
            position += 1
    if position == 0 or total > INT_LIMIT:
        return None
    return Duration(total)


def snake_case(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def variant_named(enum: EnumType, text: str) -> Optional[EnumValue]:
    """A variant name in snake_case or as written, case-insensitive (`GoldenKappa`, `golden_kappa`); `None` if it
    isn't one of `enum`'s (data-less) variants."""
    wanted: Final = text.strip().lower()
    for variant in enum.variants:
        if wanted in (variant.name.lower(), snake_case(variant.name)):
            return variant_value(enum, variant.name)
    return None


def _parse_variant(enum: EnumType, text: str) -> object:
    found: Final = variant_named(enum, text)
    return NONE if found is None else found


_PARSERS: Final[dict[Type, Callable[[str], object]]] = {
    INT: parse_int,
    FLOAT: parse_float,
    BOOL: parse_bool,
    DURATION: parse_duration,
}


def _parse(run: Run, type_: Type, text: str) -> object:
    if isinstance(type_, PrimitiveType) and type_.name_type:
        # An existing name, looked up now; names are kept lowercase (§4.8.1). An asset by its name or its ID (#704):
        # the value is its ID.
        name: Final = text.strip().lower()
        resolved: Final = host_of(run).resolve_name(type_.name, name) if name else None
        return NONE if resolved is None else resolved
    if isinstance(type_, EnumType):
        return _parse_variant(type_, text)
    value: Final = _PARSERS[type_](text)
    return NONE if value is None else value


FUNCTIONS: Final[dict[str, Native]] = {"parse": _parse}
