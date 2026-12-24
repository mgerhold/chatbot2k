"""The built-in record types (#332, spec section 8.5): `Viewer`, `TwitchEvent`, `ChatMessage` and `StoreEntry`. Their
names are reserved as type names; scripts use them in annotations, but can't construct them with a literal."""

from typing import Final
from typing import Optional

from chatbot2k.scripting_engine.event_data import EVENT_FIELDS
from chatbot2k.scripting_engine.event_data import EventFieldValue
from chatbot2k.scripting_engine.types.data_types import BUILTIN_ORIGIN
from chatbot2k.scripting_engine.types.data_types import BoolType
from chatbot2k.scripting_engine.types.data_types import DataType
from chatbot2k.scripting_engine.types.data_types import NumberType
from chatbot2k.scripting_engine.types.data_types import RecordField
from chatbot2k.scripting_engine.types.data_types import RecordType
from chatbot2k.scripting_engine.types.data_types import StringType
from chatbot2k.scripting_engine.types.value import BoolValue
from chatbot2k.scripting_engine.types.value import NumberValue
from chatbot2k.scripting_engine.types.value import RecordValue
from chatbot2k.scripting_engine.types.value import StringValue
from chatbot2k.scripting_engine.types.value import Value


def _record(name: str, fields: list[tuple[str, DataType]]) -> RecordType:
    return RecordType(
        name=name,
        origin=BUILTIN_ORIGIN,
        fields=[RecordField(name=field_name, data_type=data_type) for field_name, data_type in fields],
    )


_STRING: Final = StringType()
_NUMBER: Final = NumberType()
_BOOL: Final = BoolType()

VIEWER_TYPE: Final = _record(
    "Viewer",
    [
        ("key", _STRING),
        ("platform", _STRING),
        ("id", _STRING),
        ("login", _STRING),
        ("name", _STRING),
        ("level", _STRING),
    ],
)

CHAT_MESSAGE_TYPE: Final = _record(
    "ChatMessage", [("found", _BOOL), ("user", VIEWER_TYPE), ("text", _STRING), ("time", _NUMBER)]
)

STORE_ENTRY_TYPE: Final = _record("StoreEntry", [("user", VIEWER_TYPE), ("value", _NUMBER)])

# The flat user fields of the interim event functions (#340), which `TwitchEvent` has as one `Viewer` record.
_FLAT_USER_FIELDS: Final = frozenset({"user", "user_login", "user_id"})


def _field_type(empty: EventFieldValue) -> DataType:
    match empty:
        case bool():
            return _BOOL
        case int():
            return _NUMBER
        case str():
            return _STRING


def _event_fields() -> list[tuple[str, DataType]]:
    fields: Final[list[tuple[str, DataType]]] = []
    for name, field in EVENT_FIELDS.items():
        if name == "user":
            fields.append(("user", VIEWER_TYPE))
        elif name not in _FLAT_USER_FIELDS:
            fields.append((name, _field_type(field.empty)))
    return fields


# One type for every kind of event (decided in #327): the fields of #340, with the viewer as a `Viewer` record.
TWITCH_EVENT_TYPE: Final = _record("TwitchEvent", _event_fields())

BUILTIN_RECORD_TYPES: Final[dict[str, RecordType]] = {
    record_type.name: record_type
    for record_type in (VIEWER_TYPE, TWITCH_EVENT_TYPE, CHAT_MESSAGE_TYPE, STORE_ENTRY_TYPE)
}

# The prefix of the viewer keys of each platform (`Viewer.key`, e.g. 'twitch:123456').
VIEWER_KEY_PLATFORMS: Final = ("twitch", "discord")


def viewer_key(platform: str, user_id: str) -> str:
    return f"{platform}:{user_id}" if user_id else ""


def viewer_value(
    *, platform: str = "", user_id: str = "", login: str = "", name: str = "", level: Optional[str] = None
) -> RecordValue:
    """A `Viewer` record. Without a user ID it is the empty viewer (every field `''`); with one, the level is `'viewer'`
    unless it is known."""
    is_nobody: Final = not user_id
    fields: Final[dict[str, Value]] = {
        "key": StringValue(value=viewer_key(platform, user_id)),
        "platform": StringValue(value="" if is_nobody else platform),
        "id": StringValue(value=user_id),
        "login": StringValue(value=login),
        "name": StringValue(value=name),
        "level": StringValue(value="" if is_nobody else (level or "viewer")),
    }
    return RecordValue(record_type=VIEWER_TYPE, fields=fields)


def _field_value(value: EventFieldValue) -> Value:
    match value:
        case bool():
            return BoolValue(value=value)
        case int():
            return NumberValue(value=float(value))
        case str():
            return StringValue(value=value)


def twitch_event_value(fields: dict[str, EventFieldValue]) -> RecordValue:
    """The `TwitchEvent` record of an event, from its fields (`event_fields()`)."""
    user_id: Final = str(fields.get("user_id", ""))
    values: Final[dict[str, Value]] = {}
    for field in TWITCH_EVENT_TYPE.fields:
        if field.name == "user":
            values["user"] = viewer_value(
                platform="twitch",
                user_id=user_id,
                login=str(fields.get("user_login", "")),
                name=str(fields.get("user", "")),
            )
        else:
            values[field.name] = _field_value(fields[field.name])
    return RecordValue(record_type=TWITCH_EVENT_TYPE, fields=values)
