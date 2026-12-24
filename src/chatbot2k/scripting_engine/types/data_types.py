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
from pydantic import Discriminator


@final
class DataTypeKind(StrEnum):
    NUMBER = "number"
    STRING = "string"
    BOOL = "bool"
    LIST = "list"
    RECORD = "record"
    MAP = "map"


class BaseDataType(BaseModel, ABC):
    @abstractmethod
    def __str__(self) -> str: ...

    @final
    def __repr__(self) -> str:
        return str(self)


@final
class NumberType(BaseDataType):
    kind: Literal[DataTypeKind.NUMBER] = DataTypeKind.NUMBER

    @override
    def __str__(self) -> str:
        return "number"


@final
class StringType(BaseDataType):
    kind: Literal[DataTypeKind.STRING] = DataTypeKind.STRING

    @override
    def __str__(self) -> str:
        return "string"


@final
class BoolType(BaseDataType):
    kind: Literal[DataTypeKind.BOOL] = DataTypeKind.BOOL

    @override
    def __str__(self) -> str:
        return "bool"


@final
class ListType(BaseDataType):
    kind: Literal[DataTypeKind.LIST] = DataTypeKind.LIST

    of_type: "DataType"

    @override
    def __str__(self) -> str:
        return f"list<{self.of_type}>"


# The origin of the built-in record types (`Viewer`, `TwitchEvent`, ...).
BUILTIN_ORIGIN: Final = "builtin"


@final
class RecordField(BaseModel):
    name: str
    data_type: "DataType"


@final
class RecordType(BaseDataType):
    """A named record type (#332), declared with `TYPE Name = {field: type, ...};` or built in. Records are nominal: two
    types with the same fields are different types if their names or origins differ."""

    kind: Literal[DataTypeKind.RECORD] = DataTypeKind.RECORD

    name: str
    # Where the type is declared: `""` in the script that uses it, `BUILTIN_ORIGIN` for the built-in types, or the name
    # of the library script that declares it (#331).
    origin: str = ""
    fields: list[RecordField]

    def field_type(self, name: str) -> Optional["DataType"]:
        return next((field.data_type for field in self.fields if field.name == name), None)

    @override
    def __str__(self) -> str:
        """The type as code writes it: `Entry`, `TwitchEvent`, or `alerts.Entry` for a library type."""
        if self.origin in ("", BUILTIN_ORIGIN):
            return self.name
        return f"{self.origin}.{self.name}"


@final
class MapType(BaseDataType):
    """`map<K, V>` (#332): keys are strings or numbers."""

    kind: Literal[DataTypeKind.MAP] = DataTypeKind.MAP

    key_type: "DataType"
    value_type: "DataType"

    @override
    def __str__(self) -> str:
        return f"map<{self.key_type}, {self.value_type}>"


type DataType = Annotated[
    NumberType | StringType | BoolType | ListType | RecordType | MapType,
    Discriminator("kind"),
]

ListType.model_rebuild()
RecordField.model_rebuild()
RecordType.model_rebuild()
MapType.model_rebuild()
