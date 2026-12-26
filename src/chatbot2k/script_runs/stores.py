"""Where the values of scripts' stores persist (`BasicPersistentStore`), and the private copy test runs write to
(`PreviewPersistentStore`). Generic in the representation of the values (`V`), which is the engine's business."""

from abc import ABC
from abc import abstractmethod
from typing import Final
from typing import NamedTuple
from typing import Optional
from typing import final
from typing import override


@final
class StoreKey(NamedTuple):
    script_name: str
    store_name: str


class BasicPersistentStore[V](ABC):
    @abstractmethod
    def read_values(self, keys: set[StoreKey]) -> dict[StoreKey, V]: ...

    @abstractmethod
    def store_values(self, values: dict[StoreKey, V]) -> None: ...


@final
class AlwaysEmptyPersistentStore[V](BasicPersistentStore[V]):
    def read_values(self, keys: set[StoreKey]) -> dict[StoreKey, V]:
        return {}

    def store_values(self, values: dict[StoreKey, V]) -> None:
        pass


@final
class PreviewPersistentStore[V](BasicPersistentStore[V]):
    """Reads from another store, but keeps all writes in memory, so a preview doesn't change anything."""

    def __init__(self, base: BasicPersistentStore[V]) -> None:
        self._base: Final = base
        self._original: Final[dict[StoreKey, V]] = {}
        self._written: Final[dict[StoreKey, V]] = {}

    @override
    def read_values(self, keys: set[StoreKey]) -> dict[StoreKey, V]:
        from_base: Final = self._base.read_values(keys - self._written.keys())
        for key, value in from_base.items():
            self._original.setdefault(key, value)
        return from_base | {key: value for key, value in self._written.items() if key in keys}

    @override
    def store_values(self, values: dict[StoreKey, V]) -> None:
        self._written.update(values)

    def changes(self) -> dict[StoreKey, tuple[Optional[V], V]]:
        """The stores whose values the script changed: (value before, value after)."""
        return {
            key: (self._original.get(key), value)
            for key, value in self._written.items()
            if self._original.get(key) != value
        }
