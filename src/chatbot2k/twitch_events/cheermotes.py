"""Cheermotes in cheer messages: a viewer cheers by writing e.g. "Cheer100" or "Kappa50" into the message, and TTS
shouldn't read those out. `strip_cheermotes` removes them from the cleaned text event scripts get (the `message` field
of cheers); the text as the viewer wrote it stays as it is.

A cheermote is a word made of a cheermote prefix (case doesn't matter) followed directly by the number of bits, e.g.
"cheer100", but not "Cheers", "Kappa" or "Cheer100!" (Twitch doesn't count those either). Besides Twitch's global
prefixes, a channel can have its own ones: `CheermotePrefixes` asks Twitch for the channel's list (Get Cheermotes, which
needs no permission) and keeps it for an hour. If Twitch can't be asked (e.g. the channel isn't connected), the global
prefixes that Twitch had when this was written are used (`DEFAULT_CHEERMOTE_PREFIXES`).
"""

import asyncio
import logging
import time
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Iterable
from typing import Final
from typing import Optional
from typing import cast
from typing import final

import aiohttp

from chatbot2k.channel_connection import ChannelConnectionManager

logger: Final = logging.getLogger(__name__)

# Twitch's global cheermote prefixes (lowercase), for when the channel's list can't be fetched. "Anon" is what
# anonymous cheers use.
DEFAULT_CHEERMOTE_PREFIXES: Final = frozenset(
    prefix.lower()
    for prefix in (
        "Cheer",
        "DoodleCheer",
        "BibleThump",
        "cheerwhal",
        "Corgo",
        "Scoops",
        "uni",
        "ShowLove",
        "Party",
        "SeemsGood",
        "Pride",
        "Kappa",
        "FrankerZ",
        "HeyGuys",
        "DansGame",
        "EleGiggle",
        "TriHard",
        "Kreygasm",
        "4Head",
        "SwiftRage",
        "NotLikeThis",
        "FailFish",
        "VoHiYo",
        "PJSalt",
        "MrDestructoid",
        "bday",
        "RIPCheer",
        "Shamrock",
        "Anon",
        "Charity",
        "HolidayCheer",
        "BitBoss",
        "Muxy",
        "Streamlabs",
    )
)

# How long a fetched list is used before it is fetched again.
REFRESH_SECONDS: Final = 60 * 60
# After a failed fetch, how long the fallback is used before Twitch is asked again.
RETRY_SECONDS: Final = 5 * 60
# Cheer scripts wait for the list, so Twitch gets only this long to answer.
FETCH_TIMEOUT_SECONDS: Final = 5.0

_DIGITS: Final = "0123456789"
_GET_CHEERMOTES_URL: Final = "https://api.twitch.tv/helix/bits/cheermotes"


def strip_cheermotes(text: str, prefixes: Iterable[str] = DEFAULT_CHEERMOTE_PREFIXES) -> str:
    """The text without its cheermotes, with its whitespace collapsed. `prefixes` are compared case-insensitively."""
    lowercase_prefixes: Final = frozenset(prefix.lower() for prefix in prefixes)

    def is_cheermote(word: str) -> bool:
        prefix: Final = word.rstrip(_DIGITS)
        return len(prefix) < len(word) and prefix.lower() in lowercase_prefixes

    return " ".join(word for word in text.split() if not is_cheermote(word))


@final
class CheermotePrefixes:
    """The channel's cheermote prefixes, fetched with `fetch` when first needed and again after `REFRESH_SECONDS`.
    `get` never fails: if `fetch` fails, it returns the last fetched list, or else `DEFAULT_CHEERMOTE_PREFIXES`."""

    def __init__(
        self,
        fetch: Callable[[], Awaitable[Iterable[str]]],
        *,
        refresh_seconds: float = REFRESH_SECONDS,
        retry_seconds: float = RETRY_SECONDS,
        timeout_seconds: float = FETCH_TIMEOUT_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._fetch: Final = fetch
        self._refresh_seconds: Final = refresh_seconds
        self._retry_seconds: Final = retry_seconds
        self._timeout_seconds: Final = timeout_seconds
        self._clock: Final = clock
        self._lock: Final = asyncio.Lock()
        self._prefixes: frozenset[str] = DEFAULT_CHEERMOTE_PREFIXES
        # When to fetch again; `None` before the first fetch.
        self._next_fetch_at: Optional[float] = None

    async def get(self) -> frozenset[str]:
        async with self._lock:
            if self._next_fetch_at is not None and self._clock() < self._next_fetch_at:
                return self._prefixes
            try:
                async with asyncio.timeout(self._timeout_seconds):
                    fetched: Final = await self._fetch()
                # The global prefixes stay in, in case Twitch leaves one out (e.g. retired ones viewers still type).
                self._prefixes = DEFAULT_CHEERMOTE_PREFIXES | {prefix.lower() for prefix in fetched if prefix}
                self._next_fetch_at = self._clock() + self._refresh_seconds
            except Exception as e:
                logger.warning(f"Fetching the channel's cheermotes failed, using the last known ones: {e!r}")
                self._next_fetch_at = self._clock() + self._retry_seconds
            return self._prefixes


async def fetch_channel_cheermote_prefixes(channel_connection: ChannelConnectionManager) -> list[str]:
    """The cheermote prefixes of the connected channel, global and its own ones (Helix "Get Cheermotes"). Raises if the
    channel isn't connected or Twitch refuses.

    Asked directly instead of with `Twitch.get_cheermotes`: twitchAPI 4.5 only returns the first cheermote of the list.
    """
    twitch: Final = await channel_connection.get_twitch()
    broadcaster_id: Final = channel_connection.status().user_id
    token: Final = twitch.get_user_auth_token()
    if broadcaster_id is None or token is None:
        raise RuntimeError("The channel isn't connected.")
    async with (
        aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=FETCH_TIMEOUT_SECONDS)) as session,
        session.get(
            _GET_CHEERMOTES_URL,
            params={"broadcaster_id": broadcaster_id},
            headers={"Client-Id": twitch.app_id, "Authorization": f"Bearer {token}"},
        ) as response,
    ):
        response.raise_for_status()
        body: Final[object] = await response.json()
    data: Final = cast(dict[str, object], body).get("data") if isinstance(body, dict) else None
    if not isinstance(data, list):
        raise RuntimeError("Twitch's answer has no list of cheermotes.")
    return [
        str(cast(dict[str, object], entry)["prefix"])
        for entry in cast(list[object], data)
        if isinstance(entry, dict) and "prefix" in entry
    ]
