"""Who moderates the broadcaster's Twitch channel, for the moderator area of the web interface.

The bot asks Twitch with the broadcaster's channel connection (`moderation:read`), so it works for every login: also
for a Discord login linked to a Twitch account, which has no Twitch tokens of its own. Until the broadcaster has
granted that permission (it was added later, see `OPTIONAL_SCOPES`), it falls back to asking with the user's own
Twitch login, which only works for Twitch logins.
"""

import logging
from typing import Final

from cachetools import TTLCache
from twitchAPI.twitch import Twitch
from twitchAPI.type import AuthScope

from chatbot2k.app_state import AppState
from chatbot2k.channel_connection import ChannelConnectionState
from chatbot2k.utils.auth import get_authenticated_twitch_client
from chatbot2k.utils.auth import get_broadcaster_id
from chatbot2k.utils.auth import is_user_moderator
from chatbot2k.utils.twitch import get_twitch_user_by_login

logger: Final = logging.getLogger(__name__)

# How long an answer is kept, by Twitch user ID. Live pages (e.g. the TTS queue) load often; a moderator who loses
# the role loses access within this time.
MODERATOR_CHECK_CACHE_SECONDS: Final = 60.0
_MODERATOR_CHECK_CACHE: Final = TTLCache[str, bool](maxsize=500, ttl=MODERATOR_CHECK_CACHE_SECONDS)


def forget_moderator_checks() -> None:
    """For tests."""
    _MODERATOR_CHECK_CACHE.clear()


async def is_channel_moderator(app_state: AppState, twitch_user_id: str) -> bool:
    """Whether the Twitch account moderates the channel (the broadcaster does, implicitly). If Twitch can't be asked,
    the answer is `False` and isn't kept, so the next page load asks again."""
    cached: Final = _MODERATOR_CHECK_CACHE.get(twitch_user_id)
    if cached is not None:
        return cached
    try:
        is_moderator: Final = await _ask_twitch(app_state, twitch_user_id)
    except Exception:
        logger.exception(f"Checking whether the Twitch user {twitch_user_id} is a moderator failed.")
        return False
    _MODERATOR_CHECK_CACHE[twitch_user_id] = is_moderator
    return is_moderator


async def is_listed_moderator(twitch: Twitch, broadcaster_id: str, user_id: str) -> bool:
    """Asks Twitch's moderator list of the channel (needs the broadcaster's token with `moderation:read`)."""
    async for moderator in twitch.get_moderators(broadcaster_id, user_ids=[user_id], first=1):
        if moderator.user_id == user_id:
            return True
    return False


async def _ask_twitch(app_state: AppState, user_id: str) -> bool:
    connection: Final = app_state.channel_connection
    status: Final = connection.status()
    if status.state == ChannelConnectionState.CONNECTED and status.user_id == user_id:
        return True
    if connection.has_scope(AuthScope.MODERATION_READ) and status.user_id is not None:
        return await is_listed_moderator(await connection.get_twitch(), status.user_id, user_id)
    # The fallback: the user's own Twitch login (a Discord login linked to Twitch has no tokens).
    if app_state.database.get_twitch_token_set(user_id=user_id) is None:
        broadcaster: Final = await get_twitch_user_by_login(app_state.config.twitch_channel, app_state)
        return broadcaster is not None and broadcaster.id == user_id
    twitch: Final = await get_authenticated_twitch_client(app_state, user_id)
    try:
        broadcaster_id: Final = await get_broadcaster_id(twitch, app_state.config.twitch_channel)
        return await is_user_moderator(twitch, broadcaster_id, user_id)
    finally:
        await twitch.close()
