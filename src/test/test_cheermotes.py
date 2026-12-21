"""Tests for removing cheermotes from cheer messages, and for the cache of the channel's cheermote prefixes."""

import asyncio
from collections.abc import Iterable
from dataclasses import replace
from typing import Final

import pytest

from chatbot2k.scripting_engine.event_data import event_fields
from chatbot2k.twitch_events.cheermotes import DEFAULT_CHEERMOTE_PREFIXES
from chatbot2k.twitch_events.cheermotes import CheermotePrefixes
from chatbot2k.twitch_events.cheermotes import strip_cheermotes
from chatbot2k.twitch_events.models import CheerEvent
from chatbot2k.twitch_events.models import ResubMessageEvent
from test.test_event_scripts import _cheer  # type: ignore[reportPrivateUsage]
from test.test_event_scripts import _resub  # type: ignore[reportPrivateUsage]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Cheer250 hype!", "hype!"),
        ("Kappa100 BibleThump5 love it", "love it"),
        ("great Cheer1 stream 4Head100 !", "great stream !"),
        ("Anon100 from someone", "from someone"),
    ],
)
def test_the_default_cheermotes_are_removed(text: str, expected: str) -> None:
    assert strip_cheermotes(text) == expected


def test_cheermotes_are_found_whatever_their_case() -> None:
    assert strip_cheermotes("cheer100 CHEER200 kAPPA5 hi") == "hi"


def test_the_channels_own_cheermotes_are_removed_with_its_prefixes() -> None:
    prefixes: Final = DEFAULT_CHEERMOTE_PREFIXES | {"myprefix"}
    assert strip_cheermotes("MyPrefix1000 thanks Cheer5", prefixes) == "thanks"
    assert strip_cheermotes("MyPrefix1000 thanks") == "MyPrefix1000 thanks"


@pytest.mark.parametrize(
    "text",
    [
        "Cheers mate",
        "cheer up",
        "Kappa",
        "Cheer100!",
        "100Cheer",
        "Cheer100x",
        "Kappa-100",
        "I have 100 bits",
        "Cheerio100",
    ],
)
def test_ordinary_words_stay(text: str) -> None:
    assert strip_cheermotes(text) == text


def test_the_whitespace_left_over_is_collapsed() -> None:
    assert strip_cheermotes("  hello   Cheer100   world  ") == "hello world"


def test_a_message_of_only_cheermotes_becomes_empty() -> None:
    assert strip_cheermotes("Cheer100 Kappa50   Party1") == ""


def test_the_message_field_of_a_cheer_has_no_cheermotes_but_the_raw_one_has() -> None:
    cheer: Final = replace(_cheer(), message="Cheer100 myprefix50 see https://example.com")
    assert isinstance(cheer, CheerEvent)
    fields: Final = event_fields(cheer, cheermote_prefixes=DEFAULT_CHEERMOTE_PREFIXES | {"myprefix"})
    assert fields["message"] == "see"
    assert fields["message_raw"] == "Cheer100 myprefix50 see https://example.com"
    assert event_fields(replace(cheer, message="Cheer100"))["message"] == ""


def test_only_cheers_lose_their_cheermotes() -> None:
    resub: Final = _resub("Cheer100 still here")
    assert isinstance(resub, ResubMessageEvent)
    assert event_fields(resub)["message"] == "Cheer100 still here"


class _Fetcher:
    def __init__(self) -> None:
        self.calls = 0
        self.result: Iterable[str] = ["Cheer", "MyPrefix"]
        self.error: Exception | None = None

    async def __call__(self) -> Iterable[str]:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.result


class _Clock:
    def __init__(self) -> None:
        self.time = 1000.0

    def __call__(self) -> float:
        return self.time


@pytest.mark.asyncio
async def test_the_prefixes_are_fetched_on_first_use_and_kept_until_the_refresh() -> None:
    fetch: Final = _Fetcher()
    clock: Final = _Clock()
    prefixes: Final = CheermotePrefixes(fetch, refresh_seconds=3600, clock=clock)
    assert fetch.calls == 0

    first: Final = await prefixes.get()
    assert "myprefix" in first
    assert DEFAULT_CHEERMOTE_PREFIXES <= first
    clock.time += 3599
    await prefixes.get()
    assert fetch.calls == 1

    fetch.result = ["Cheer", "OtherPrefix"]
    clock.time += 1
    refreshed: Final = await prefixes.get()
    assert fetch.calls == 2
    assert "otherprefix" in refreshed
    assert "myprefix" not in refreshed


@pytest.mark.asyncio
async def test_a_failing_fetch_falls_back_to_the_default_prefixes_and_is_retried_later() -> None:
    fetch: Final = _Fetcher()
    fetch.error = RuntimeError("Twitch can't be reached")
    clock: Final = _Clock()
    prefixes: Final = CheermotePrefixes(fetch, retry_seconds=300, clock=clock)

    assert await prefixes.get() == DEFAULT_CHEERMOTE_PREFIXES
    clock.time += 299
    assert await prefixes.get() == DEFAULT_CHEERMOTE_PREFIXES
    assert fetch.calls == 1

    fetch.error = None
    clock.time += 1
    assert "myprefix" in await prefixes.get()
    assert fetch.calls == 2


@pytest.mark.asyncio
async def test_a_failing_refresh_keeps_the_last_fetched_prefixes() -> None:
    fetch: Final = _Fetcher()
    clock: Final = _Clock()
    prefixes: Final = CheermotePrefixes(fetch, refresh_seconds=3600, clock=clock)
    await prefixes.get()

    fetch.error = RuntimeError("Twitch can't be reached")
    clock.time += 3600
    assert "myprefix" in await prefixes.get()
    assert fetch.calls == 2


@pytest.mark.asyncio
async def test_a_fetch_that_takes_too_long_falls_back() -> None:
    async def slow_fetch() -> Iterable[str]:
        await asyncio.sleep(10)
        return ["MyPrefix"]

    prefixes: Final = CheermotePrefixes(slow_fetch, timeout_seconds=0.01)
    assert await prefixes.get() == DEFAULT_CHEERMOTE_PREFIXES
