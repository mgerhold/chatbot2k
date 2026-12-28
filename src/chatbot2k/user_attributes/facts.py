"""The values of user attributes, and their caches (#505, R2).

Each value is **known**, **known absent** (e.g. not following, not a member) or **unavailable** (the source can't be
asked: Twitch or Discord unreachable, a permission (scope) missing). Unavailable values fail closed: a role rule that
needs one isn't granted (decision 12, N4).

A `FactCache` keeps the answers of a source in memory, by key (e.g. Twitch user ID): a known or known-absent answer is
used without asking again for its freshness (e.g. 10 minutes). When asking fails, the last known answer is used for up
to `LAST_KNOWN_FOR` (24 hours) after it was fetched, marked as such; after that the value is unavailable. Nothing is
stored on disk, so nothing here outlives a restart; `forget` drops a user's entries (the privacy page).
"""

import logging
from collections import OrderedDict
from collections.abc import Awaitable
from collections.abc import Callable
from dataclasses import dataclass
from dataclasses import replace
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from enum import Enum
from enum import auto
from typing import Any
from typing import Final
from typing import Optional
from typing import final

logger: Final = logging.getLogger(__name__)

# How long the last known value is used while its source is unavailable (decision 12).
LAST_KNOWN_FOR: Final = timedelta(hours=24)
# How many keys a cache keeps at most (the least recently fetched are dropped first).
MAX_CACHE_ENTRIES: Final = 10_000


@final
class FactState(Enum):
    KNOWN = auto()
    # Known not to exist (e.g. not following, not subscribed, not a member of the server).
    ABSENT = auto()
    # Not known: the source can't be asked.
    UNAVAILABLE = auto()


@final
@dataclass(frozen=True, kw_only=True)
class Fact[T]:
    """The value of a user attribute."""

    state: FactState
    # Only for `KNOWN`.
    value: Optional[T] = None
    # For a last known value that is used because the source is unavailable now: when it was fetched.
    last_known_at: Optional[datetime] = None
    # For `UNAVAILABLE`: why, e.g. "the scope channel:read:vips is missing" (for logs and the roles page).
    reason: Optional[str] = None

    @property
    def is_available(self) -> bool:
        return self.state != FactState.UNAVAILABLE


def known[V](value: V) -> Fact[V]:
    return Fact[V](state=FactState.KNOWN, value=value)


def absent() -> Fact[Any]:
    """Known absent (of any type)."""
    return Fact[Any](state=FactState.ABSENT)


def unavailable(reason: str) -> Fact[Any]:
    """Unavailable (of any type)."""
    return Fact[Any](state=FactState.UNAVAILABLE, reason=reason)


def of_optional[V](value: Optional[V]) -> Fact[V]:
    """Known if there is a value, otherwise known absent."""
    return absent() if value is None else known(value)


@final
class SourceUnavailableError(Exception):
    """A source can't answer; the message says why (it becomes the fact's `reason`)."""


@final
class ScopeMissingError(Exception):
    """The broadcaster's channel connection lacks a permission (scope) a source needs."""

    def __init__(self, scope: str) -> None:
        super().__init__(f"the scope {scope} is missing")
        self.scope: Final = scope


@dataclass(kw_only=True)
class _Entry[V]:
    fact: Fact[V]
    fetched_at: datetime


@final
class FactCache[K, V]:
    """The answers of one source by key, in memory (see the module's description)."""

    def __init__(
        self,
        *,
        name: str,
        freshness: timedelta,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        last_known_for: timedelta = LAST_KNOWN_FOR,
        max_entries: int = MAX_CACHE_ENTRIES,
    ) -> None:
        self._name: Final = name
        self._freshness: Final = freshness
        self._now: Final = now
        self._last_known_for: Final = last_known_for
        self._max_entries: Final = max_entries
        self._entries: Final[OrderedDict[K, _Entry[V]]] = OrderedDict()

    @property
    def freshness(self) -> timedelta:
        return self._freshness

    async def get(self, key: K, fetch: Callable[[], Awaitable[Fact[V]]]) -> Fact[V]:
        """The cached answer if it is fresh; otherwise asks the source (`fetch`). If the source is unavailable (or
        raises), the last known answer up to `LAST_KNOWN_FOR` old, else unavailable."""
        now: Final = self._now()
        entry: Final = self._entries.get(key)
        if entry is not None and now - entry.fetched_at < self._freshness:
            return entry.fact
        fact: Fact[V]
        try:
            fact = await fetch()
        except (SourceUnavailableError, ScopeMissingError) as error:
            fact = unavailable(str(error))
        except Exception as error:
            logger.warning(f"Asking the source of '{self._name}' failed ({type(error).__name__}).")
            fact = unavailable(f"asking failed ({type(error).__name__})")
        if fact.is_available:
            self.put(key, fact, fetched_at=now)
            return fact
        last_known: Final = self.last_known(key)
        return fact if last_known is None else last_known

    def last_known(self, key: K) -> Optional[Fact[V]]:
        """The cached answer without asking: as it is while fresh, marked as last known up to `LAST_KNOWN_FOR` old;
        `None` if there is none (or it is older)."""
        entry: Final = self._entries.get(key)
        if entry is None:
            return None
        age: Final = self._now() - entry.fetched_at
        if age < self._freshness:
            return entry.fact
        if age <= self._last_known_for:
            return replace(entry.fact, last_known_at=entry.fetched_at)
        del self._entries[key]
        return None

    def put(self, key: K, fact: Fact[V], *, fetched_at: Optional[datetime] = None) -> None:
        """Keeps an answer (e.g. from a chat message or an event) as if it was fetched just now."""
        if not fact.is_available:
            return
        self._entries.pop(key, None)
        self._entries[key] = _Entry(fact=replace(fact, last_known_at=None), fetched_at=fetched_at or self._now())
        while len(self._entries) > self._max_entries:
            self._entries.popitem(last=False)

    def forget(self, key: K) -> None:
        self._entries.pop(key, None)

    def clear(self) -> None:
        self._entries.clear()

    def __len__(self) -> int:
        return len(self._entries)
