"""`store.*` (spec §6.3.6): atomic helpers on store places. The compiler resolves the place, so each implementation
gets the store's name and, for a per-user entry, the `User` (`None` otherwise). They don't wait, so each is atomic:
no other run can write the store between the read and the write."""

import math
from collections.abc import Callable
from typing import Final
from typing import Optional
from typing import cast

from chatbot2k.scripting.checker.types import INT
from chatbot2k.scripting.checker.types import StoreEntryType
from chatbot2k.scripting.compiler.operators import checked_int
from chatbot2k.scripting.compiler.operators import not_finite
from chatbot2k.scripting.runtime.errors import ScriptFailure
from chatbot2k.scripting.runtime.run import Native
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.values import UserValue
from chatbot2k.scripting.runtime.values import record_class


def _add(run: Run, name: str, user: Optional[object], amount: int | float) -> object:
    current: Final = cast(int | float, run.stores.get(name, user))
    value: Final = current + amount
    if isinstance(value, float):
        if not math.isfinite(value):
            raise not_finite(None)
    else:
        checked_int(value, None)
    run.stores.set(name, user, value)
    return value


def _push(run: Run, name: str, user: Optional[object], value: object, max_length: int) -> None:
    if max_length < 0:
        raise ScriptFailure(f"`store.push` needs a `max_length` of 0 or more, not {max_length}.")
    items: Final = (*cast(tuple[object, ...], run.stores.get(name, user)), value)
    run.count(1)
    run.stores.set(name, user, items[max(len(items) - max_length, 0) :])


def _update(run: Run, name: str, user: Optional[object], change: Callable[[object], object]) -> object:
    value: Final = change(run.stores.get(name, user))
    run.stores.set(name, user, value)
    return value


def _reset(run: Run, name: str, user: Optional[object]) -> None:
    run.stores.reset(name, user)


_STORE_ENTRY: Final = record_class(StoreEntryType(INT))  # One class for every `StoreEntry<T>`.


def _top(run: Run, name: str, count: int) -> tuple[object, ...]:
    """The `count` highest values, highest first; ties by the user's key."""
    if count < 0:
        raise ScriptFailure(f"`store.top` needs a `count` of 0 or more, not {count}.")
    entries: Final = run.stores.entries(name)
    run.count(len(entries))
    ranked: Final = sorted(entries, key=lambda entry: (-cast(float, entry[1]), cast(UserValue, entry[0])[0]))
    return tuple(_STORE_ENTRY((user, value)) for user, value in ranked[:count])


FUNCTIONS: Final[dict[str, Native]] = {
    "store.add": _add,
    "store.push": _push,
    "store.update": _update,
    "store.reset": _reset,
    "store.top": _top,
}
