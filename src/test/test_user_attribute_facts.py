"""Tests for `chatbot2k.user_attributes.facts` (#505, R2): known, known absent and unavailable values, and the caches
with their freshness and the 24 h last known values."""

from collections.abc import Awaitable
from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Final

import pytest

from chatbot2k.user_attributes.facts import Fact
from chatbot2k.user_attributes.facts import FactCache
from chatbot2k.user_attributes.facts import FactState
from chatbot2k.user_attributes.facts import ScopeMissingError
from chatbot2k.user_attributes.facts import SourceUnavailableError
from chatbot2k.user_attributes.facts import absent
from chatbot2k.user_attributes.facts import known
from chatbot2k.user_attributes.facts import of_optional
from chatbot2k.user_attributes.facts import unavailable

_START: Final = datetime(2026, 12, 28, 12, tzinfo=UTC)


class _Clock:
    def __init__(self) -> None:
        self.now = _START

    def __call__(self) -> datetime:
        return self.now


class _Source:
    def __init__(self) -> None:
        self.answer: Fact[int] = known(1)
        self.error: Exception | None = None
        self.calls = 0

    def fetch(self) -> Callable[[], Awaitable[Fact[int]]]:
        async def _fetch() -> Fact[int]:
            self.calls += 1
            if self.error is not None:
                raise self.error
            return self.answer

        return _fetch


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


@pytest.fixture
def cache(clock: _Clock) -> FactCache[str, int]:
    return FactCache[str, int](name="test", freshness=timedelta(minutes=10), now=clock)


def test_the_states() -> None:
    assert known(3) == Fact[int](state=FactState.KNOWN, value=3)
    assert of_optional(None) == absent()
    assert of_optional(0) == known(0)
    assert unavailable("down").reason == "down"
    assert known(3).is_available and absent().is_available and not unavailable("down").is_available


@pytest.mark.asyncio
async def test_a_fresh_answer_is_used_without_asking_again(cache: FactCache[str, int], clock: _Clock) -> None:
    source: Final = _Source()
    assert await cache.get("a", source.fetch()) == known(1)
    clock.now += timedelta(minutes=9)
    source.answer = known(2)

    assert await cache.get("a", source.fetch()) == known(1)
    assert source.calls == 1

    clock.now += timedelta(minutes=1)
    assert await cache.get("a", source.fetch()) == known(2)
    assert source.calls == 2


@pytest.mark.asyncio
async def test_a_known_absent_answer_is_kept_as_long(cache: FactCache[str, int], clock: _Clock) -> None:
    source: Final = _Source()
    source.answer = absent()
    assert await cache.get("a", source.fetch()) == absent()
    clock.now += timedelta(minutes=5)

    assert await cache.get("a", source.fetch()) == absent()
    assert source.calls == 1


@pytest.mark.asyncio
async def test_the_last_known_value_is_used_for_24_hours_while_the_source_is_unavailable(
    cache: FactCache[str, int], clock: _Clock
) -> None:
    source: Final = _Source()
    await cache.get("a", source.fetch())
    source.error = ConnectionError("down")

    clock.now += timedelta(hours=24)
    last_known: Final = await cache.get("a", source.fetch())
    assert (last_known.state, last_known.value, last_known.last_known_at) == (FactState.KNOWN, 1, _START)

    clock.now += timedelta(seconds=1)
    gone: Final = await cache.get("a", source.fetch())
    assert gone.state == FactState.UNAVAILABLE
    assert gone.reason == "asking failed (ConnectionError)"


@pytest.mark.asyncio
async def test_an_answer_after_being_unavailable_is_fresh_again(cache: FactCache[str, int], clock: _Clock) -> None:
    source: Final = _Source()
    await cache.get("a", source.fetch())
    clock.now += timedelta(hours=1)
    source.error = SourceUnavailableError("the bot isn't connected to Discord")
    assert (await cache.get("a", source.fetch())).last_known_at == _START

    source.error = None
    source.answer = known(5)
    assert await cache.get("a", source.fetch()) == known(5)


@pytest.mark.asyncio
async def test_without_a_last_known_value_unavailable_says_why(cache: FactCache[str, int]) -> None:
    source: Final = _Source()
    source.error = ScopeMissingError("channel:read:vips")

    assert await cache.get("a", source.fetch()) == unavailable("the scope channel:read:vips is missing")
    source.error = None
    source.answer = unavailable("not now")
    assert await cache.get("a", source.fetch()) == unavailable("not now")


@pytest.mark.asyncio
async def test_put_keeps_an_answer_and_forget_drops_it(cache: FactCache[str, int], clock: _Clock) -> None:
    source: Final = _Source()
    cache.put("a", known(7))
    cache.put("a", unavailable("ignored"))

    assert await cache.get("a", source.fetch()) == known(7)
    assert source.calls == 0
    assert cache.last_known("a") == known(7)

    cache.forget("a")
    assert cache.last_known("a") is None
    assert len(cache) == 0


def test_the_oldest_entries_are_dropped_beyond_the_limit(clock: _Clock) -> None:
    cache: Final = FactCache[str, int](name="test", freshness=timedelta(minutes=1), now=clock, max_entries=2)
    cache.put("a", known(1))
    cache.put("b", known(2))
    cache.put("c", known(3))

    assert cache.last_known("a") is None
    assert cache.last_known("c") == known(3)
    assert len(cache) == 2


def test_last_known_drops_entries_older_than_24_hours(cache: FactCache[str, int], clock: _Clock) -> None:
    cache.put("a", known(1))
    clock.now += timedelta(hours=25)

    assert cache.last_known("a") is None
    assert len(cache) == 0
