"""Store values (spec §9.3): the old engine saved a store's value as its `Value` JSON (`{"kind": "number", "value":
3.0}`); the new one keeps it as plain JSON of the store's new type (`chatbot2k.scripting.stores`). Numbers become `Int`
(whole values) or `Float`, lists are converted element by element; a value that doesn't fit the new type is reset to the
initial value and listed.
"""

import json
from typing import Final
from typing import Optional
from typing import cast

from chatbot2k.scripting.migration.model import Json
from chatbot2k.scripting.migration.model import ReviewNote
from chatbot2k.scripting.migration.model import StoreConversion
from chatbot2k.scripting.migration.types import BOOL
from chatbot2k.scripting.migration.types import FLOAT
from chatbot2k.scripting.migration.types import INT
from chatbot2k.scripting.migration.types import STRING
from chatbot2k.scripting.migration.types import element_of
from chatbot2k.scripting.migration.types import join
from chatbot2k.scripting.migration.types import list_of


class _Unfit(Exception):
    """A value doesn't fit a type."""


def old_value(value_json: str) -> Json:
    """The old `Value` JSON as a plain value (numbers as floats); raises `ValueError` for anything else."""
    return _plain(json.loads(value_json))


def _plain(data: object) -> Json:
    if not isinstance(data, dict):
        raise ValueError(f"not an old store value: {data!r}")
    value: Final = cast(dict[str, object], data)
    match value.get("kind"):
        case "number" if isinstance(value.get("value"), int | float) and not isinstance(value.get("value"), bool):
            return float(cast(float, value["value"]))
        case "string" if isinstance(value.get("value"), str):
            return cast(str, value["value"])
        case "bool" if isinstance(value.get("value"), bool):
            return cast(bool, value["value"])
        case "list" if isinstance(value.get("elements"), list):
            return [_plain(element) for element in cast(list[object], value["elements"])]
        case _:
            raise ValueError(f"not an old store value: {value!r}")


def _type_of(value: Json, declared: str) -> Optional[str]:
    """The new type that holds the value, as far as it tells (`None`: it doesn't fit the declared type at all)."""
    match value:
        case bool():
            return BOOL if declared == BOOL else None
        case float():
            if declared not in {INT, FLOAT}:
                return None
            return INT if value.is_integer() else FLOAT
        case str():
            return STRING if declared == STRING else None
        case list():
            element: Final = element_of(declared)
            if element is None:
                return None
            found: Optional[str] = None
            for item in value:
                item_type = _type_of(item, element)
                if item_type is None:
                    return None
                found = item_type if found is None else join(found, item_type, element)
            return list_of(found or element)
        case _:
            return None


def stored_type(value_json: str, declared: str) -> Optional[str]:
    """The type the stored value needs (e.g. `Float` for a number store holding 2.5); `None` if it doesn't fit."""
    try:
        return _type_of(old_value(value_json), declared)
    except ValueError:
        return None


def _converted(value: Json, type_: str) -> Json:
    match value:
        case bool() if type_ == BOOL:
            return value
        case float() if type_ == INT and value.is_integer():
            return int(value)
        case float() if type_ == FLOAT:
            return value
        case str() if type_ == STRING:
            return value
        case list() if element_of(type_) is not None:
            element: Final = element_of(type_) or ""
            return [_converted(item, element) for item in value]
        case _:
            raise _Unfit


def convert_store(
    name: str, new_name: str, type_: str, value_json: Optional[str], notes: list[ReviewNote]
) -> StoreConversion:
    """The store's conversion; adds a review note for number stores and for values that are reset."""
    if type_ in {INT, FLOAT} or element_of(type_) in {INT, FLOAT}:
        whole: Final = "are all whole" if INT in type_ else "aren't all whole"
        notes.append(ReviewNote(f"The store `{new_name}` holds numbers, which {whole}: its type is `{type_}`."))
    if value_json is None:
        return StoreConversion(name=name, new_name=new_name, type_text=type_, old_value=None, new_value=None)
    try:
        old: Final = old_value(value_json)
    except ValueError:
        notes.append(
            ReviewNote(f"The value of the store `{new_name}` can't be read: it starts with its initial value.")
        )
        return StoreConversion(
            name=name, new_name=new_name, type_text=type_, old_value=None, new_value=None, reset=True
        )
    try:
        return StoreConversion(
            name=name, new_name=new_name, type_text=type_, old_value=old, new_value=_converted(old, type_)
        )
    except _Unfit:
        notes.append(
            ReviewNote(
                f"The value of the store `{new_name}` doesn't fit its type `{type_}`: it starts with its initial value."
            )
        )
        return StoreConversion(name=name, new_name=new_name, type_text=type_, old_value=old, new_value=None, reset=True)
