"""How the values of the language are represented at run time (spec §7.2 "Values", §4.2).

- `Int`, `Float`, `Bool`, `String` and the name types (`Asset`, …) are Python values; `List` is a tuple; `Map` a
  `dict` that is never changed in place (a change copies it).
- Records are instances of a class generated per record type; enum values are instances of a class generated per
  variant (data-less variants are singletons). Both are tuples of their fields, so field access is an index.
- `Option` needs no allocation: `none` is the `NONE` sentinel and `Some(x)` is `x` itself, unless `x` is an option
  value too (`NONE` or a boxed value): then it's boxed in `Some`. So `wrap()`/`unwrap()` only do something for
  nested options, and the compiler calls them only where the inner type is an option.
- `Duration` and `Timestamp` are milliseconds in a tiny class; `Range` keeps its bounds and kind.
"""

from datetime import UTC
from datetime import datetime
from functools import total_ordering
from typing import Final
from typing import Optional
from typing import cast
from typing import final

from chatbot2k.scripting.checker.types import USER
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.checker.types import RecordType
from chatbot2k.scripting.checker.types import StoreEntryType
from chatbot2k.scripting.checker.types import Variant

# The largest magnitude of an `Int` (§4.2): larger results fail the run.
INT_LIMIT: Final = 2**4096


@final
class NoneValue:
    """The empty option, `none` (one instance: `NONE`)."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "NONE"


NONE: Final = NoneValue()


@final
class Some:
    """A present option value whose value is an option value itself (only nested options are boxed)."""

    __slots__ = ("value",)

    def __init__(self, value: object) -> None:
        self.value: Final = value

    def __eq__(self, other: object) -> bool:
        return type(other) is Some and self.value == other.value

    def __hash__(self) -> int:
        return hash(("Some", self.value))

    def __repr__(self) -> str:
        return f"Some({self.value!r})"


def wrap(value: object) -> object:
    """`Some(value)` for a value whose type is an option (for other values, `Some(x)` is `x`)."""
    return Some(value) if value is NONE or type(value) is Some else value


def unwrap(value: object) -> object:
    """The value inside a present option whose inner type is an option."""
    return value.value if type(value) is Some else value


@final
@total_ordering
class Duration:
    __slots__ = ("ms",)

    def __init__(self, ms: int) -> None:
        self.ms: Final = ms

    def __eq__(self, other: object) -> bool:
        return type(other) is Duration and self.ms == other.ms

    def __lt__(self, other: "Duration") -> bool:
        return self.ms < other.ms

    def __hash__(self) -> int:
        return hash(("Duration", self.ms))

    def __repr__(self) -> str:
        return f"Duration({self.ms})"


@final
@total_ordering
class Timestamp:
    """A point in time: milliseconds since the Unix epoch (UTC)."""

    __slots__ = ("ms",)

    def __init__(self, ms: int) -> None:
        self.ms: Final = ms

    def __eq__(self, other: object) -> bool:
        return type(other) is Timestamp and self.ms == other.ms

    def __lt__(self, other: "Timestamp") -> bool:
        return self.ms < other.ms

    def __hash__(self) -> int:
        return hash(("Timestamp", self.ms))

    def __repr__(self) -> str:
        return f"Timestamp({self.ms})"


@final
class RangeValue:
    """`low..<high` or `low..=high`; empty when the end is below the start (§4.6)."""

    __slots__ = ("high", "inclusive", "low", "range")

    def __init__(self, low: int, high: int, *, inclusive: bool) -> None:
        self.low: Final = low
        self.high: Final = high
        self.inclusive: Final = inclusive
        self.range: Final = range(low, high + 1 if inclusive else high)

    def __eq__(self, other: object) -> bool:
        return type(other) is RangeValue and self.range == other.range  # By their elements.

    def __hash__(self) -> int:
        return hash(self.range)

    def __repr__(self) -> str:
        return f"{self.low}{'..=' if self.inclusive else '..<'}{self.high}"


@final
class SignalValue:
    """A declared signal; compares by declaration (spec §5.7): the script or library that declares it (`owner`) and its
    name, so it stays the same signal when its script is compiled again."""

    __slots__ = ("name", "owner")

    def __init__(self, name: str, owner: str = "") -> None:
        self.name: Final = name
        self.owner: Final = owner

    def __eq__(self, other: object) -> bool:
        return isinstance(other, SignalValue) and (other.owner, other.name) == (self.owner, self.name)

    def __hash__(self) -> int:
        return hash((self.owner, self.name))

    def __repr__(self) -> str:
        return f"SignalValue({self.owner}.{self.name})" if self.owner else f"SignalValue({self.name})"


class RecordValue(tuple[object, ...]):
    """Base of the generated record classes: a tuple of the fields in declaration order."""

    __slots__ = ()
    record_type: RecordType

    def __eq__(self, other: object) -> bool:
        return type(other) is type(self) and super().__eq__(other)

    def __ne__(self, other: object) -> bool:
        return not self == other

    def __hash__(self) -> int:
        return super().__hash__()


class UserValue(RecordValue):
    """`User` compares by `key` (platform + user ID) only (§4.8.1)."""

    __slots__ = ()

    def __eq__(self, other: object) -> bool:
        return isinstance(other, UserValue) and self[0] == other[0]

    def __hash__(self) -> int:
        return hash(self[0])


class EnumValue(tuple[object, ...]):
    """Base of the generated variant classes: a tuple of the variant's data."""

    __slots__ = ()
    enum_type: EnumType
    variant: Variant

    def __eq__(self, other: object) -> bool:
        return type(other) is type(self) and super().__eq__(other)

    def __ne__(self, other: object) -> bool:
        return not self == other

    def __hash__(self) -> int:
        return super().__hash__()


_records: Final[dict[int, tuple[object, type[RecordValue]]]] = {}
_variants: Final[dict[tuple[int, str], tuple[object, type[EnumValue]]]] = {}
_singletons: Final[dict[type[EnumValue], EnumValue]] = {}
_STORE_ENTRY: Final = RecordType("StoreEntry", builtin=True)


def record_class(record: RecordType | StoreEntryType) -> type[RecordValue]:
    """The class of the values of `record`: one per record type (the type is kept alive with it)."""
    type_: Final = _STORE_ENTRY if isinstance(record, StoreEntryType) else record
    found: Final = _records.get(id(type_))
    if found is not None:
        return found[1]
    base: Final = UserValue if type_ is USER else RecordValue
    created: Final = cast(type[RecordValue], type(type_.name, (base,), {"__slots__": (), "record_type": type_}))
    _records[id(type_)] = (type_, created)
    return created


def field_index(record: RecordType | StoreEntryType, name: str) -> int:
    if isinstance(record, StoreEntryType):
        return ("user", "value").index(name)
    return next(index for index, field in enumerate(record.fields) if field.name == name)


def variant_class(enum: EnumType, name: str) -> type[EnumValue]:
    """The class of the values of `enum`'s variant `name`."""
    key: Final = (id(enum), name)
    found: Final = _variants.get(key)
    if found is not None:
        return found[1]
    variant: Final = enum.variant(name)
    if variant is None:
        raise ValueError(f"`{enum.name}` has no variant `{name}`")
    created: Final = cast(
        type[EnumValue], type(name, (EnumValue,), {"__slots__": (), "enum_type": enum, "variant": variant})
    )
    _variants[key] = (enum, created)
    return created


def variant_value(enum: EnumType, name: str, data: tuple[object, ...] = ()) -> EnumValue:
    """A value of `enum`'s variant `name`; a data-less variant is a singleton."""
    class_: Final = variant_class(enum, name)
    if data:
        return class_(data)
    singleton: Final = _singletons.get(class_)
    if singleton is not None:
        return singleton
    created: Final = class_(())
    _singletons[class_] = created
    return created


def duration_text(ms: int) -> str:
    """`1h 2m 3s`, `500ms`, `0s`: the largest units first (§4.10); negative durations get a `-`."""
    if ms == 0:
        return "0s"
    sign: Final = "-" if ms < 0 else ""
    rest = abs(ms)
    parts: Final[list[str]] = []
    for unit, size in (("h", 3_600_000), ("m", 60_000), ("s", 1_000), ("ms", 1)):
        amount, rest = divmod(rest, size)
        if amount:
            parts.append(f"{amount}{unit}")
    return sign + " ".join(parts)


def timestamp_text(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def float_text(value: float) -> str:
    """The shortest round-trip form, always with a `.` or an exponent (§4.10): `3.0`, `0.1`, `1e+20`."""
    return repr(value)


def optional_value(value: Optional[object]) -> object:
    """A Python `Optional` as an option value (for built-ins)."""
    return NONE if value is None else wrap(value)
