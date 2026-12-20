"""The channel's own moderation settings on Twitch, for the texts of channel point redemptions (#314): AutoMod and the
blocked terms.

Both need the broadcaster's channel connection with an optional permission (see `OPTIONAL_SCOPES`): `moderation:read`
for AutoMod, `moderator:read:blocked_terms` for the blocked terms. Without it, the bot's own checks apply alone.
"""

import asyncio
import logging
from abc import ABC
from abc import abstractmethod
from collections.abc import Sequence
from typing import Final
from typing import Optional
from typing import final
from typing import override

from twitchAPI.type import AuthScope
from twitchAPI.type import AutoModCheckEntry

from chatbot2k.channel_connection import ChannelConnectionManager

logger: Final = logging.getLogger(__name__)

# Twitch's AutoMod check has a low rate limit (a few requests a minute). When it's reached, twitchAPI waits for the
# reset; a redemption doesn't wait that long, but is checked by the bot alone.
AUTOMOD_TIMEOUT_SECONDS: Final = 5.0


@final
class TwitchModerationError(Exception):
    """Twitch couldn't be asked (e.g. a missing permission or Twitch is down). The message is for the broadcaster."""


class TwitchModerationApi(ABC):
    @abstractmethod
    async def automod_permits(self, texts: Sequence[str]) -> Optional[bool]:
        """Whether AutoMod lets all the texts through. `None` if AutoMod couldn't be asked (e.g. without the
        permission, or because of the rate limit)."""

    @abstractmethod
    async def blocked_terms(self) -> list[str]:
        """The channel's blocked terms on Twitch (as Twitch has them, e.g. with `*`). Raises `TwitchModerationError`."""


@final
class LiveTwitchModerationApi(TwitchModerationApi):
    def __init__(self, channel_connection: ChannelConnectionManager) -> None:
        self._connection: Final = channel_connection

    @override
    async def automod_permits(self, texts: Sequence[str]) -> Optional[bool]:
        broadcaster_id: Final = self._connection.status().user_id
        if not texts or broadcaster_id is None or not self._connection.has_scope(AuthScope.MODERATION_READ):
            return None
        entries: Final = [AutoModCheckEntry(msg_id=str(index), msg_text=text) for index, text in enumerate(texts)]

        async def ask() -> bool:
            twitch = await self._connection.get_twitch()
            statuses = [status async for status in twitch.check_automod_status(broadcaster_id, entries)]
            return len(statuses) == len(entries) and all(status.is_permitted for status in statuses)

        try:
            return await asyncio.wait_for(ask(), timeout=AUTOMOD_TIMEOUT_SECONDS)
        except Exception:
            # Including the time limit: the rate limit is reached.
            logger.warning("Twitch's AutoMod couldn't check a text; only the bot's own checks apply.", exc_info=True)
            return None

    @override
    async def blocked_terms(self) -> list[str]:
        broadcaster_id: Final = self._connection.status().user_id
        if broadcaster_id is None:
            raise TwitchModerationError("The Twitch channel isn't connected. Connect it on the Twitch Channel page.")
        if not self._connection.has_scope(AuthScope.MODERATOR_READ_BLOCKED_TERMS):
            raise TwitchModerationError(
                "The bot may not read the blocked terms yet. Reconnect the channel on the Twitch Channel page."
            )
        try:
            twitch: Final = await self._connection.get_twitch()
            return [term.text async for term in twitch.get_blocked_terms(broadcaster_id, broadcaster_id, first=100)]
        except Exception as e:
            logger.exception("Getting the channel's blocked terms from Twitch failed.")
            raise TwitchModerationError("Twitch didn't send the blocked terms. Try again later.") from e
