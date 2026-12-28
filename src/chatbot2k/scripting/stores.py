"""The stores of new-language scripts (spec §5.6, #333): live, typed and saved at once.

- **Live:** `LiveStores` (one per bot) keeps one in-memory copy of each store, shared by all runs of the script
  (`ScriptStores`, the run's `Stores`). Reads see the current value; every write is saved (write-through): the
  values written while a run's code runs without waiting are saved together, right after it (one transaction per
  event-loop step), so a loop of assignments doesn't write the database a thousand times.
- **Atomic:** the runs share one thread; a write and the read before it can't be interleaved unless the run waits in
  between (see the compiler's store assignments and `builtins.store`).
- **Typed JSON:** a store's `ScriptStore` row keeps its type and value as JSON, `{"type": …, "value": …}`. The type is
  structural (records and enums with their fields and variants), so a store keeps its value when its script is saved
  again, unless its type changed (`save_stores`). A per-user store's row has only its type (`{"per User": …}`); each
  user's value is a `UserStoreValue` row with the user's platform, ID, login and display name.
- **Test runs** (`PreviewStores`) read the real values and write to a private copy, and list what they changed.
- **Listeners** (the store inspector and widgets, later) hear about every change (`LiveStores.add_listener`).

The persistence of the old language (`script_runs.stores`, read at the start and written at the end of a run) stays
for the old engine until it's removed; `StoreKey` is shared.
"""

import asyncio
import json
import logging
import math
from collections.abc import Callable
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final
from typing import Optional
from typing import cast
from typing import final

from chatbot2k.database.engine import Database
from chatbot2k.database.engine import ScriptStoreData
from chatbot2k.database.tables import ScriptStore
from chatbot2k.database.tables import UserStoreValue
from chatbot2k.script_runs.stores import StoreKey
from chatbot2k.scripting.builtins.host import Platform
from chatbot2k.scripting.builtins.users import user_value
from chatbot2k.scripting.checker.types import USER
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.checker.types import ListType
from chatbot2k.scripting.checker.types import MapType
from chatbot2k.scripting.checker.types import OptionType
from chatbot2k.scripting.checker.types import PrimitiveType
from chatbot2k.scripting.checker.types import RecordType
from chatbot2k.scripting.checker.types import StoreEntryType
from chatbot2k.scripting.checker.types import Type
from chatbot2k.scripting.checker.types import describe
from chatbot2k.scripting.compiler.program import CompiledScript
from chatbot2k.scripting.runtime.values import NONE
from chatbot2k.scripting.runtime.values import Duration
from chatbot2k.scripting.runtime.values import EnumValue
from chatbot2k.scripting.runtime.values import RangeValue
from chatbot2k.scripting.runtime.values import SignalValue
from chatbot2k.scripting.runtime.values import Timestamp
from chatbot2k.scripting.runtime.values import UserValue
from chatbot2k.scripting.runtime.values import record_class
from chatbot2k.scripting.runtime.values import unwrap
from chatbot2k.scripting.runtime.values import variant_value
from chatbot2k.scripting.runtime.values import wrap

logger: Final = logging.getLogger(__name__)

type Json = None | bool | int | float | str | list["Json"] | dict[str, "Json"]
type UserKey = tuple[str, str]  # (platform in lowercase as in `User.key`, user ID)


# --- Types and values as JSON ---


@final
class StoreValueError(Exception):
    """A stored value doesn't fit the store's type."""


def type_json(type_: Type, *, per_user: bool = False) -> Json:
    """The type as JSON, structurally: records and enums with their fields and variants (a record or enum inside
    itself only by name), so two types have the same JSON if a value of one is a value of the other."""
    described: Final = _type_json(type_, ())
    return {"per User": described} if per_user else described


def _type_json(type_: Type, around: tuple[RecordType | EnumType, ...]) -> Json:  # noqa: PLR0911
    match type_:
        case PrimitiveType(name=name):
            return name
        case ListType(element=element):
            return {"List": _type_json(element, around)}
        case MapType(key=key, value=value):
            return {"Map": [_type_json(key, around), _type_json(value, around)]}
        case OptionType(inner=inner):
            return {"Option": _type_json(inner, around)}
        case StoreEntryType(value=value):
            return {"StoreEntry": _type_json(value, around)}
        case RecordType():
            if type_ in around:
                return {"record": describe(type_)}
            inside = (*around, type_)
            return {
                "record": describe(type_),
                "fields": [[field.name, _type_json(field.type, inside)] for field in type_.fields],
            }
        case EnumType():
            # The generated `Role` (#505) changes whenever a role is added: by name, so stores keep their values.
            if type_ in around or (type_.builtin and not type_.exhaustive):
                return {"enum": describe(type_)}
            inside = (*around, type_)
            return {
                "enum": describe(type_),
                "variants": [
                    [
                        variant.name,
                        None
                        if variant.fields is None
                        else [[field.name, _type_json(field.type, inside)] for field in variant.fields],
                    ]
                    for variant in type_.variants
                ],
            }
        case _:
            raise ValueError(f"a store can't have the type `{describe(type_)}`")


def value_json(value: object, type_: Type) -> Json:  # noqa: C901, PLR0911
    """A value of `type_` as JSON (without the type)."""
    match type_:
        case PrimitiveType(name="Duration" | "Timestamp"):
            return cast(Duration | Timestamp, value).ms
        case PrimitiveType(name="Range"):
            range_: Final = cast(RangeValue, value)
            return {"low": range_.low, "high": range_.high, "inclusive": range_.inclusive}
        case PrimitiveType(name="Signal"):
            return cast(SignalValue, value).name
        case PrimitiveType():
            return cast(Json, value)  # `Int`, `Float`, `Bool`, `String`, the name types and `Element` (its ID).
        case ListType(element=element):
            return [value_json(item, element) for item in cast(tuple[object, ...], value)]
        case MapType(key=key, value=value_type):
            items: Final = cast(dict[object, object], value).items()
            return [[value_json(k, key), value_json(v, value_type)] for k, v in items]
        case OptionType(inner=inner):
            if value is NONE:
                return None
            if isinstance(inner, OptionType):
                return {"some": value_json(unwrap(value), inner)}
            return value_json(value, inner)
        case StoreEntryType(value=entry_value):
            entry: Final = cast(tuple[object, object], value)
            return {"user": value_json(entry[0], USER), "value": value_json(entry[1], entry_value)}
        case RecordType(fields=fields):
            record: Final = cast(tuple[object, ...], value)
            return {field.name: value_json(item, field.type) for field, item in zip(fields, record, strict=True)}
        case EnumType():
            enum_value: Final = cast(EnumValue, value)
            variant: Final = enum_value.variant
            if variant.fields is None:
                return variant.name
            data = {
                field.name: value_json(item, field.type) for field, item in zip(variant.fields, enum_value, strict=True)
            }
            return {"variant": variant.name, "fields": data}
        case _:
            raise ValueError(f"a store can't have the type `{describe(type_)}`")


def from_json(data: Json, type_: Type, signals: Mapping[str, SignalValue]) -> object:  # noqa: C901, PLR0911, PLR0912
    """The value of `type_` that `data` describes; `StoreValueError` if it doesn't fit."""
    match type_:
        case PrimitiveType(name="Int"):
            return _expect(data, int)
        case PrimitiveType(name="Float"):
            number: Final = data if isinstance(data, float) else float(_expect(data, int))
            if not math.isfinite(number):
                raise StoreValueError(f"{number} isn't a finite number")
            return number
        case PrimitiveType(name="Bool"):
            return _expect(data, bool)
        case PrimitiveType(name="Duration"):
            return Duration(_expect(data, int))
        case PrimitiveType(name="Timestamp"):
            return Timestamp(_expect(data, int))
        case PrimitiveType(name="Range"):
            fields: Final = _object(data)
            return RangeValue(
                _expect(fields.get("low"), int),
                _expect(fields.get("high"), int),
                inclusive=_expect(fields.get("inclusive"), bool),
            )
        case PrimitiveType(name="Signal"):
            signal: Final = signals.get(_expect(data, str))
            if signal is None:
                raise StoreValueError(f"the script has no signal `{data}`")
            return signal
        case PrimitiveType():
            return _expect(data, str)  # `String`, the name types and `Element`.
        case ListType(element=element):
            return tuple(from_json(item, element, signals) for item in _array(data))
        case MapType(key=key, value=value_type):
            result: Final[dict[object, object]] = {}
            for pair in _array(data):
                if not (isinstance(pair, list) and len(pair) == 2):  # noqa: PLR2004
                    raise StoreValueError("a map entry isn't a [key, value] pair")
                result[from_json(pair[0], key, signals)] = from_json(pair[1], value_type, signals)
            return result
        case OptionType(inner=inner):
            if data is None:
                return NONE
            if isinstance(inner, OptionType):
                return wrap(from_json(_object(data).get("some"), inner, signals))
            return from_json(data, inner, signals)
        case StoreEntryType(value=entry_value):
            entry: Final = _object(data)
            user: Final = from_json(entry.get("user"), USER, signals)
            return record_class(type_)((user, from_json(entry.get("value"), entry_value, signals)))
        case RecordType(fields=record_fields):
            record: Final = _object(data)
            if set(record) != {field.name for field in record_fields}:
                raise StoreValueError(f"the fields don't match `{describe(type_)}`")
            return record_class(type_)(
                tuple(from_json(record[field.name], field.type, signals) for field in record_fields)
            )
        case EnumType():
            name: Final = data if isinstance(data, str) else _expect(_object(data).get("variant"), str)
            variant: Final = type_.variant(name)
            if variant is None:
                raise StoreValueError(f"`{describe(type_)}` has no variant `{name}`")
            if variant.fields is None:
                return variant_value(type_, name)
            values: Final = _object(_object(data).get("fields"))
            if set(values) != {field.name for field in variant.fields}:
                raise StoreValueError(f"the fields don't match `{describe(type_)}::{name}`")
            return variant_value(type_, name, tuple(from_json(values[f.name], f.type, signals) for f in variant.fields))
        case _:
            raise StoreValueError(f"a store can't have the type `{describe(type_)}`")


def _expect[T](data: object, kind: type[T]) -> T:
    if type(data) is not kind:  # `bool` is a subclass of `int`, so no `isinstance`.
        raise StoreValueError(f"expected {kind.__name__}, got {json.dumps(data)}")
    return cast(T, data)


def _object(data: object) -> dict[str, Json]:
    return cast(dict[str, Json], _expect(data, dict))


def _array(data: object) -> list[Json]:
    return cast(list[Json], _expect(data, list))


def _dumps(data: Json) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _row_type(row: ScriptStore) -> Json:
    """The type a store's row was saved with (`None` if the row isn't one of a new-language store)."""
    try:
        data: Final = cast(Json, json.loads(row.value_json))
    except ValueError:
        return None
    return data.get("type") if isinstance(data, dict) else None


# --- Live stores ---


@final
@dataclass(frozen=True, slots=True)
class StoreChange:
    """For listeners: a store changed (`user`: the key of the per-user entry, e.g. `twitch:123`)."""

    script: str
    store: str
    user: Optional[str] = None


@final
class _Row:
    """A user's entry of a per-user store, with the names of the last write."""

    __slots__ = ("login", "name", "value")

    def __init__(self, login: str, name: str, value: object) -> None:
        self.login: Final = login
        self.name: Final = name
        self.value: Final = value


@final
class _Entry:
    """The in-memory copy of one store. A detached entry isn't saved: it belongs to runs of a script version whose
    store has another type than the saved one (an older version still running, or unsaved code)."""

    __slots__ = (
        "attached",
        "defined",
        "initial",
        "key",
        "per_user",
        "rows",
        "signals",
        "type",
        "type_json",
        "value",
        "version",
    )

    def __init__(  # noqa: PLR0913
        self, key: StoreKey, type_: Type, type_json_: Json, initial: object, *, per_user: bool, attached: bool
    ) -> None:
        self.key: Final = key
        self.type = type_  # Replaced by an equal type of a newer compiled version (`retype`).
        self.type_json: Final = type_json_
        self.initial = initial
        self.signals: Mapping[str, SignalValue] = {}
        self.per_user: Final = per_user
        self.value: object = initial  # Of a store that isn't per user.
        self.rows: Final[dict[UserKey, _Row]] = {}
        self.version = 0
        self.attached = attached
        self.defined = False  # Whether its `ScriptStore` row exists with its type.

    def retype(self, type_: Type, initial: object, signals: Mapping[str, SignalValue]) -> None:
        """A newer compiled version of the script has a structurally equal but new type (records and enums are
        nominal: every compilation makes new ones, also when a library it imports changes). The values are converted,
        so the new version's code recognises them (e.g. in patterns)."""
        old: Final = self.type

        def convert(value: object) -> object:
            return from_json(value_json(value, old), type_, signals)

        if not self.per_user:
            self.value = convert(self.value)
        for key, row in list(self.rows.items()):
            self.rows[key] = _Row(row.login, row.name, convert(row.value))
        self.type, self.initial, self.signals = type_, initial, signals

    def definition(self) -> ScriptStoreData:
        stored: Final[dict[str, Json]] = {"type": self.type_json}
        if not self.per_user:
            stored["value"] = value_json(self.value, self.type)
        return ScriptStoreData(
            store_name=self.key.store_name, store_json=_dumps(self.type_json), value_json=_dumps(stored)
        )


def user_key(user: object) -> UserKey:
    value: Final = cast(UserValue, user)
    platform: Final = cast(EnumValue, value[1])
    return platform.variant.name.lower(), cast(str, value[2])


def _user_of(key: UserKey, row: _Row) -> UserValue:
    """The `User` of a per-user entry."""
    platform: Final = next(platform for platform in Platform if platform.value.lower() == key[0])
    return user_value(platform, key[1], row.login, row.name)


@final
class LiveStores:
    """The stores of all new-language scripts (one instance per bot, `AppState.live_stores`)."""

    def __init__(self, database: Database) -> None:
        self.database: Final = database
        self._entries: Final[dict[StoreKey, _Entry]] = {}
        self._listeners: Final[list[Callable[[StoreChange], None]]] = []
        self._dirty: Final[dict[StoreKey, _Entry]] = {}  # Stores whose row must be written.
        self._dirty_users: Final[dict[tuple[StoreKey, UserKey], _Entry]] = {}  # Per-user entries written or removed.
        self._flush_scheduled = False

    def for_script(self, script: CompiledScript) -> "ScriptStores":
        """The stores of a run of `script`."""
        return ScriptStores(self, script)

    def preview(self, script: CompiledScript) -> "PreviewStores":
        """The stores of a test run of `script`: the real values, but writes go to a private copy."""
        return PreviewStores(self.for_script(script))

    def add_listener(self, listener: Callable[[StoreChange], None]) -> Callable[[], None]:
        """Calls `listener` on every change of a store; returns the function that removes it."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    def entry(self, script: CompiledScript, name: str) -> _Entry:
        key: Final = StoreKey(script.name, name)
        type_: Final = script.store_types[name]
        per_user: Final = name in script.per_user_stores
        described: Final = type_json(type_, per_user=per_user)
        initial: Final = script.store_initial_values[name]
        found: Final = self._entries.get(key)
        if found is not None:
            if found.type_json == described:
                if found.type is not type_:
                    found.retype(type_, initial, script.signals)
                return found
            return _Entry(key, type_, described, initial, per_user=per_user, attached=False)
        entry: Final = _Entry(key, type_, described, initial, per_user=per_user, attached=True)
        row: Final = self.database.get_script_store(script_name=script.name, store_name=name)
        if row is not None:
            if _row_type(row) != described:
                entry.attached = False  # Saved with another type: this script version isn't the saved one.
                return entry
            entry.defined = True
            self._load(entry, row, script.signals)
        self._entries[key] = entry
        return entry

    def _load(self, entry: _Entry, row: ScriptStore, signals: Mapping[str, SignalValue]) -> None:
        """The saved values; one that doesn't fit the type (which shouldn't happen) is left out with a warning."""
        key: Final = entry.key
        if not entry.per_user:
            try:
                stored = cast(dict[str, Json], json.loads(row.value_json))
                entry.value = from_json(stored.get("value"), entry.type, signals)
            except (StoreValueError, ValueError) as error:
                logger.warning(f"The store {key.store_name!r} of {key.script_name!r} can't be read: {error}")
            return
        for user_row in self.database.get_user_store_values(script_name=key.script_name, store_name=key.store_name):
            try:
                value = from_json(json.loads(user_row.value_json), entry.type, signals)
            except (StoreValueError, ValueError) as error:
                logger.warning(f"A value of the store {key.store_name!r} of {key.script_name!r} can't be read: {error}")
                continue
            entry.rows[(user_row.platform, user_row.user_id)] = _Row(user_row.login, user_row.display_name, value)

    def written(self, entry: _Entry, user: Optional[UserKey]) -> None:
        """`entry` changed: saved soon (if attached), and the listeners are told."""
        entry.version += 1
        if not entry.attached:
            return
        if user is None or not entry.defined:
            self._dirty[entry.key] = entry
        if user is not None:
            self._dirty_users[(entry.key, user)] = entry
        self._schedule_flush()
        self._notify(entry, user)

    def _notify(self, entry: _Entry, user: Optional[UserKey]) -> None:
        change: Final = StoreChange(
            entry.key.script_name, entry.key.store_name, None if user is None else ":".join(user)
        )
        for listener in list(self._listeners):
            try:
                listener(change)
            except Exception:
                logger.exception("A store listener failed.")

    def _schedule_flush(self) -> None:
        if self._flush_scheduled:
            return
        try:
            loop: Final = asyncio.get_running_loop()
        except RuntimeError:  # Outside the event loop (e.g. in tests): at once.
            self.flush()
            return
        self._flush_scheduled = True
        loop.call_soon(self.flush)

    def flush(self) -> None:
        """Saves the changes not saved yet (also called when the bot stops)."""
        self._flush_scheduled = False
        stores: Final[list[tuple[str, ScriptStoreData]]] = []
        users: Final[list[UserStoreValue]] = []
        deleted: Final[list[tuple[str, str, str, str]]] = []
        for key, entry in self._dirty.items():
            if entry.attached:
                stores.append((key.script_name, entry.definition()))
                entry.defined = True
        for (key, user), entry in self._dirty_users.items():
            if not entry.attached:
                continue
            row = entry.rows.get(user)
            if row is None:
                deleted.append((key.script_name, key.store_name, *user))
                continue
            users.append(
                UserStoreValue(
                    script_name=key.script_name,
                    store_name=key.store_name,
                    platform=user[0],
                    user_id=user[1],
                    login=row.login,
                    display_name=row.name,
                    value_json=_dumps(value_json(row.value, entry.type)),
                )
            )
        self._dirty.clear()
        self._dirty_users.clear()
        if not (stores or users or deleted):
            return
        try:
            self.database.write_store_values(stores=stores, user_values=users, deleted_user_values=deleted)
        except Exception:
            logger.exception("Saving store values failed.")

    # When scripts and users change.

    def saved(self, script_name: str, kept: set[str]) -> None:
        """The script was saved: its stores not in `kept` start again (their copies are detached)."""
        for key in [key for key in self._entries if key.script_name == script_name and key.store_name not in kept]:
            self._entries.pop(key).attached = False

    def forget_script(self, script_name: str) -> None:
        """The script was deleted."""
        self.saved(script_name, set())

    def forget_user(self, platform: str, user_id: str) -> None:
        """A user's per-user entries were deleted (privacy page): also in memory, and not saved again."""
        self._forget(lambda entry: entry.per_user, (platform, user_id))

    def forget_user_value(self, script_name: str, store_name: str, platform: str, user_id: str) -> None:
        """One per-user entry was deleted (privacy page)."""
        self._forget(lambda entry: entry.key == StoreKey(script_name, store_name), (platform, user_id))

    def _forget(self, matches: Callable[[_Entry], bool], user: UserKey) -> None:
        for dirty in [dirty for dirty in self._dirty_users if dirty[1] == user and matches(self._dirty_users[dirty])]:
            del self._dirty_users[dirty]
        for entry in self._entries.values():
            if matches(entry) and entry.rows.pop(user, None) is not None:
                entry.version += 1
                self._notify(entry, user)


@final
class ScriptStores:
    """The stores of one run (the `Stores` of `runtime.run`): the live copies, shared with the script's other runs."""

    def __init__(self, live: LiveStores, script: CompiledScript) -> None:
        self._live: Final = live
        self.script: Final = script
        self._entries: Final[dict[str, _Entry]] = {}  # A run keeps the copies it started with.
        self._libraries: Final[dict[str, ScriptStores]] = {}

    def _entry(self, name: str) -> _Entry:
        entry = self._entries.get(name)
        if entry is None:
            entry = self._entries[name] = self._live.entry(self.script, name)
        return entry

    def get(self, name: str, user: Optional[object]) -> object:
        entry: Final = self._entry(name)
        if user is None:
            return entry.value
        row: Final = entry.rows.get(user_key(user))
        return entry.initial if row is None else row.value

    def set(self, name: str, user: Optional[object], value: object) -> None:
        entry: Final = self._entry(name)
        if user is None:
            entry.value = value
            self._live.written(entry, None)
            return
        key: Final = user_key(user)
        user_: Final = cast(UserValue, user)
        entry.rows[key] = _Row(cast(str, user_[3]), cast(str, user_[4]), value)
        self._live.written(entry, key)

    def reset(self, name: str, user: Optional[object]) -> None:
        entry: Final = self._entry(name)
        if user is None:
            entry.value = entry.initial
            self._live.written(entry, None)
            return
        key: Final = user_key(user)
        if entry.rows.pop(key, None) is not None:
            self._live.written(entry, key)

    def entries(self, name: str) -> list[tuple[object, object]]:
        return [(_user_of(key, row), row.value) for key, row in self._entry(name).rows.items()]

    def version(self, name: str) -> int:
        return self._entry(name).version

    def library(self, script: CompiledScript) -> "ScriptStores":
        """The live stores of a library the run uses (§5.5), kept for the run like its own."""
        found: Final = self._libraries.get(script.name)
        if found is not None and found.script is script:
            return found
        created: Final = ScriptStores(self._live, script)
        self._libraries[script.name] = created
        return created


@final
@dataclass(frozen=True, slots=True)
class StoreValueChange:
    """What a test run changed: a store, or a user's entry of a per-user store (`removed`: by `store.reset`)."""

    store: str
    user: Optional[UserValue]
    before: object
    after: object
    removed: bool = False
    library: Optional[str] = None  # The library whose store it is; `None`: the script's own.


@final
class PreviewStores:
    """The stores of a test run (§7.7): the real values, but writes go to a private copy (also for per-user
    stores), so the real values don't change; `changes()` lists what the run changed."""

    def __init__(self, base: ScriptStores, library: Optional[str] = None) -> None:
        self._base: Final = base
        self._library: Final = library
        self._libraries: Final[dict[str, PreviewStores]] = {}
        self._written: Final[dict[tuple[str, Optional[object]], object]] = {}  # (store, user): value
        self._removed: Final[set[tuple[str, object]]] = set()
        self._versions: Final[dict[str, int]] = {}

    def _changed(self, name: str) -> None:
        self._versions[name] = self._versions.get(name, 0) + 1

    def get(self, name: str, user: Optional[object]) -> object:
        key: Final = (name, user)
        if key in self._written:
            return self._written[key]
        if key in self._removed:
            return self._base.script.store_initial_values[name]
        return self._base.get(name, user)

    def set(self, name: str, user: Optional[object], value: object) -> None:
        self._written[(name, user)] = value
        self._removed.discard((name, user))
        self._changed(name)

    def reset(self, name: str, user: Optional[object]) -> None:
        if user is None:
            self.set(name, None, self._base.script.store_initial_values[name])
            return
        self._written.pop((name, user), None)
        self._removed.add((name, user))
        self._changed(name)

    def entries(self, name: str) -> list[tuple[object, object]]:
        found: Final = {user: value for user, value in self._base.entries(name) if (name, user) not in self._removed}
        for (store, user), value in self._written.items():
            if store == name and user is not None:
                found[user] = value
        return list(found.items())

    def version(self, name: str) -> int:
        return self._base.version(name) + self._versions.get(name, 0)

    def library(self, script: CompiledScript) -> "PreviewStores":
        """A library's stores in a test run: also a private copy (§5.6)."""
        found: Final = self._libraries.get(script.name)
        if found is not None and found._base.script is script:  # noqa: SLF001
            return found
        created: Final = PreviewStores(self._base.library(script), script.name)
        self._libraries[script.name] = created
        return created

    def changes(self) -> list[StoreValueChange]:
        """What the run changed, compared with the real values now (also in the libraries' stores)."""
        changes: Final[list[StoreValueChange]] = []
        library: Final = self._library
        for (name, user), value in self._written.items():
            before = self._base.get(name, user)
            if before != value:
                changes.append(StoreValueChange(name, cast(Optional[UserValue], user), before, value, library=library))
        for name, user in self._removed:
            before = self._base.get(name, user)
            initial = self._base.script.store_initial_values[name]
            if any(user == other for other, _ in self._base.entries(name)):
                changes.append(
                    StoreValueChange(name, cast(UserValue, user), before, initial, removed=True, library=library)
                )
        for stores in self._libraries.values():
            changes.extend(stores.changes())
        return changes


# --- Saving a script ---


def save_stores(live: LiveStores, database: Database, script: CompiledScript) -> None:
    """When a new-language script is saved (after its row is written): each store keeps its value (and its users'
    values) unless its type changed; then it starts with the new initial value. Stores the script no longer has are
    deleted with their users' values."""
    live.flush()
    rows: Final = {row.store_name: row for row in database.get_script_stores(script.name)}
    kept: Final[set[str]] = set()
    new: Final[list[ScriptStoreData]] = []
    for name, type_ in script.store_types.items():
        per_user = name in script.per_user_stores
        described = type_json(type_, per_user=per_user)
        row = rows.get(name)
        if row is not None and _row_type(row) == described:
            kept.add(name)
            continue
        entry = _Entry(
            StoreKey(script.name, name),
            type_,
            described,
            script.store_initial_values[name],
            per_user=per_user,
            attached=False,
        )
        new.append(entry.definition())
    database.replace_v3_store_definitions(script.name, kept=kept, new=new)
    live.saved(script.name, kept)
