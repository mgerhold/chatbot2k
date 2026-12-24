from abc import ABC
from abc import abstractmethod
from enum import StrEnum
from typing import Annotated
from typing import Final
from typing import Literal
from typing import Optional
from typing import final
from typing import override

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Discriminator

from chatbot2k.scripting_engine.types.data_types import BoolType
from chatbot2k.scripting_engine.types.data_types import DataType
from chatbot2k.scripting_engine.types.data_types import ListType
from chatbot2k.scripting_engine.types.data_types import MapType
from chatbot2k.scripting_engine.types.data_types import NumberType
from chatbot2k.scripting_engine.types.data_types import RecordType
from chatbot2k.scripting_engine.types.data_types import StringType


@final
class ValueKind(StrEnum):
    NUMBER = "number"
    STRING = "string"
    BOOL = "bool"
    LIST = "list"
    RECORD = "record"
    MAP = "map"


class BasicValue(BaseModel, ABC):
    @abstractmethod
    def get_data_type(self) -> DataType: ...

    @abstractmethod
    def to_string(self) -> str: ...


@final
class NumberValue(BasicValue):
    model_config = ConfigDict(frozen=True)

    kind: Literal[ValueKind.NUMBER] = ValueKind.NUMBER
    value: float

    @override
    def get_data_type(self) -> DataType:
        return NumberType()

    @override
    def to_string(self) -> str:
        if self.value.is_integer():
            return str(int(self.value))
        return str(self.value)


@final
class StringValue(BasicValue):
    model_config = ConfigDict(frozen=True)

    kind: Literal[ValueKind.STRING] = ValueKind.STRING
    value: str

    @override
    def get_data_type(self) -> DataType:
        return StringType()

    @override
    def to_string(self) -> str:
        return self.value


@final
class BoolValue(BasicValue):
    model_config = ConfigDict(frozen=True)

    kind: Literal[ValueKind.BOOL] = ValueKind.BOOL
    value: bool

    @override
    def get_data_type(self) -> DataType:
        return BoolType()

    @override
    def to_string(self) -> str:
        return str(self.value).lower()


@final
class ListValue(BasicValue):
    model_config = ConfigDict(frozen=True)

    kind: Literal[ValueKind.LIST] = ValueKind.LIST
    element_type: DataType  # Needed for empty lists.
    elements: list["Value"]

    @override
    def get_data_type(self) -> DataType:
        return ListType(of_type=self.element_type)

    @override
    def to_string(self) -> str:
        return "[" + ", ".join(element.to_string() for element in self.elements) + "]"


@final
class RecordValue(BasicValue):
    """A record (#332): a value for every field of its type, in the order of the type's fields."""

    model_config = ConfigDict(frozen=True)

    kind: Literal[ValueKind.RECORD] = ValueKind.RECORD
    record_type: RecordType
    fields: dict[str, "Value"]

    @override
    def get_data_type(self) -> DataType:
        return self.record_type

    @override
    def to_string(self) -> str:
        if not self.fields:
            return f"{self.record_type} {{}}"
        inner: Final = ", ".join(f"{name}: {value.to_string()}" for name, value in self.fields.items())
        return f"{self.record_type} {{{inner}}}"

    def with_field(self, name: str, value: "Value") -> "RecordValue":
        return RecordValue(record_type=self.record_type, fields={**self.fields, name: value})


@final
class MapValue(BasicValue):
    """A map (#332): its entries as `[key, value]` pairs, in insertion order (a list of pairs keeps the order and allows
    number keys in JSON). Keys are unique."""

    model_config = ConfigDict(frozen=True)

    kind: Literal[ValueKind.MAP] = ValueKind.MAP
    key_type: DataType
    value_type: DataType
    entries: list[tuple["Value", "Value"]]

    @override
    def get_data_type(self) -> DataType:
        return MapType(key_type=self.key_type, value_type=self.value_type)

    @override
    def to_string(self) -> str:
        if not self.entries:
            return "[:]"
        return "[" + ", ".join(f"{key.to_string()}: {value.to_string()}" for key, value in self.entries) + "]"

    def index_of(self, key: "Value") -> Optional[int]:
        wanted: Final = map_key(key)
        return next((index for index, (other, _) in enumerate(self.entries) if map_key(other) == wanted), None)

    def get(self, key: "Value") -> Optional["Value"]:
        index: Final = self.index_of(key)
        return None if index is None else self.entries[index][1]

    def with_entry(self, key: "Value", value: "Value") -> "MapValue":
        """A copy with the entry inserted (at the end) or replaced (at its place)."""
        index: Final = self.index_of(key)
        entries: Final = list(self.entries)
        if index is None:
            entries.append((key, value))
        else:
            entries[index] = (key, value)
        return MapValue(key_type=self.key_type, value_type=self.value_type, entries=entries)

    def without(self, key: "Value") -> "MapValue":
        wanted: Final = map_key(key)
        return MapValue(
            key_type=self.key_type,
            value_type=self.value_type,
            entries=[(other, value) for other, value in self.entries if map_key(other) != wanted],
        )


type Value = Annotated[
    NumberValue | StringValue | BoolValue | ListValue | RecordValue | MapValue, Discriminator("kind")
]

ListValue.model_rebuild()
RecordValue.model_rebuild()
MapValue.model_rebuild()


def map_key(key: Value) -> object:
    """The key of a map entry as a Python value (keys are strings or numbers)."""
    match key:
        case NumberValue(value=number):
            return ("number", number)
        case StringValue(value=text):
            return ("string", text)
        case _:
            return ("other", key.to_string())


def values_equal(left: Value, right: Value) -> bool:
    """`==` of the language (#332): deep, lists element by element, records field by field, maps by their keys and
    values (in any order)."""
    match left, right:
        case ListValue(elements=left_elements), ListValue(elements=right_elements):
            return len(left_elements) == len(right_elements) and all(
                values_equal(a, b) for a, b in zip(left_elements, right_elements, strict=True)
            )
        case RecordValue(), RecordValue():
            return left.record_type == right.record_type and all(
                name in right.fields and values_equal(value, right.fields[name]) for name, value in left.fields.items()
            )
        case MapValue(), MapValue():
            if len(left.entries) != len(right.entries):
                return False
            for key, value in left.entries:
                other = right.get(key)
                if other is None or not values_equal(value, other):
                    return False
            return True
        case _:
            return left == right


def empty_value(data_type: DataType) -> Value:
    """The empty value of a type (#332): `0`, `''`, `false`, `[]`, `[:]`, and records with every field empty."""
    match data_type:
        case NumberType():
            return NumberValue(value=0.0)
        case StringType():
            return StringValue(value="")
        case BoolType():
            return BoolValue(value=False)
        case ListType(of_type=element_type):
            return ListValue(element_type=element_type, elements=[])
        case MapType(key_type=key_type, value_type=value_type):
            return MapValue(key_type=key_type, value_type=value_type, entries=[])
        case RecordType(fields=fields):
            return RecordValue(
                record_type=data_type, fields={field.name: empty_value(field.data_type) for field in fields}
            )
