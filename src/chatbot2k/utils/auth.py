import logging
from datetime import UTC
from datetime import datetime
from typing import Final
from typing import Optional

from cachetools import TTLCache
from twitchAPI.oauth import revoke_token
from twitchAPI.twitch import Twitch

from chatbot2k.app_state import AppState
from chatbot2k.routes.auth_constants import JWT_EXPIRY_DAYS
from chatbot2k.routes.auth_constants import SCOPES
from chatbot2k.types.user_info import LoginPlatform
from chatbot2k.types.user_info import Viewer
from chatbot2k.utils.twitch import get_twitch_user_by_login

logger: Final = logging.getLogger(__name__)

_PROFILE_IMAGE_CACHE = TTLCache[str, str](maxsize=1000, ttl=5.0 * 60.0)
_BROADCASTER_CHECK_CACHE = TTLCache[str, bool](maxsize=100, ttl=5.0 * 60.0)


async def get_authenticated_twitch_client(app_state: AppState, user_id: str) -> Twitch:
    token_set: Final = app_state.database.get_twitch_token_set(user_id=user_id)
    if token_set is None:
        msg: Final = f"No token set found for user_id: {user_id}"
        raise ValueError(msg)

    twitch: Final = Twitch(
        app_state.config.twitch_chatbot_web_interface_client_id,
        app_state.config.twitch_chatbot_web_interface_client_secret,
        authenticate_app=False,
    )

    async def _on_refresh(new_access_token: str, new_refresh_token: str) -> None:
        now_timestamp: Final = int(datetime.now(UTC).timestamp())
        app_state.database.add_or_update_twitch_token_set(
            user_id=user_id,
            access_token=new_access_token,
            refresh_token=new_refresh_token,
            expires_at=now_timestamp + (JWT_EXPIRY_DAYS * 24 * 60 * 60),
        )
        logger.info(f"Refreshed Twitch tokens for user_id: {user_id}")

    twitch.user_auth_refresh_callback = _on_refresh

    await twitch.set_user_authentication(
        token_set.access_token,
        SCOPES,
        token_set.refresh_token,
        validate=True,
    )
    return twitch


async def revoke_and_delete_twitch_tokens(app_state: AppState, user_id: str) -> None:
    """Revoke the user's Twitch access token (as far as Twitch can be reached) and delete their stored tokens. This
    ends their sessions on every device (see `get_current_user`)."""
    token_set: Final = app_state.database.get_twitch_token_set(user_id=user_id)
    if token_set is not None:
        try:
            await revoke_token(app_state.config.twitch_chatbot_web_interface_client_id, token_set.access_token)
            logger.info(f"Revoked access token for user {user_id}")
        except Exception as e:
            logger.warning(f"Failed to revoke token for user {user_id}: {e}")
    app_state.database.delete_twitch_token_set(user_id=user_id)


async def end_login(app_state: AppState, viewer: Viewer) -> None:
    """Log the viewer out on every device: of the account they logged in with (a linked account stays logged in
    where it is)."""
    match viewer.logged_in_with:
        case LoginPlatform.TWITCH:
            if viewer.twitch is not None:
                await revoke_and_delete_twitch_tokens(app_state, viewer.twitch.id)
        case LoginPlatform.DISCORD:
            if viewer.discord is not None:
                app_state.database.delete_discord_login(discord_user_id=viewer.discord.id)


async def get_broadcaster_id(twitch: Twitch, channel_name: str) -> str:
    """Get the broadcaster's user ID from their channel name."""
    users: Final = [user async for user in twitch.get_users(logins=[channel_name])]
    if not users:
        raise ValueError(f"Channel '{channel_name}' not found")
    return users[0].id


async def resolve_broadcaster_id(app_state: AppState, user_id: str) -> Optional[str]:
    """Get the broadcaster's user ID, using the Twitch tokens of the given (logged-in) user, or the app's own token
    if there are none (e.g. for a Discord login that is linked to this Twitch account).

    Returns `None` if the broadcaster's user ID could not be determined.
    """
    try:
        if app_state.database.get_twitch_token_set(user_id=user_id) is None:
            broadcaster: Final = await get_twitch_user_by_login(app_state.config.twitch_channel, app_state)
            return None if broadcaster is None else broadcaster.id
        twitch: Final = await get_authenticated_twitch_client(app_state, user_id)
        try:
            return await get_broadcaster_id(twitch, app_state.config.twitch_channel)
        finally:
            await twitch.close()
    except Exception:
        logger.exception("Failed to resolve the broadcaster's user ID.")
        return None


async def is_user_moderator(twitch: Twitch, broadcaster_id: str, user_id: str) -> bool:
    """Check if a user is a moderator in the broadcaster's channel using moderated channels API."""
    if user_id == broadcaster_id:
        # Broadcasters are implicitly mods.
        return True

    moderated_channels: Final = [channel async for channel in twitch.get_moderated_channels(user_id=user_id)]
    return any(channel.broadcaster_id == broadcaster_id for channel in moderated_channels)


async def is_user_broadcaster(app_state: AppState, user_id: str) -> bool:
    """Check if the user is the broadcaster of the configured channel.

    Results are cached for 5 minutes to improve performance.
    """
    if user_id in _BROADCASTER_CHECK_CACHE:
        return _BROADCASTER_CHECK_CACHE[user_id]

    try:
        twitch: Final = await get_authenticated_twitch_client(app_state, user_id)
        try:
            broadcaster_id: Final = await get_broadcaster_id(twitch, app_state.config.twitch_channel)
            is_broadcaster: Final = user_id == broadcaster_id
            _BROADCASTER_CHECK_CACHE[user_id] = is_broadcaster
            return is_broadcaster
        finally:
            await twitch.close()
    except Exception:
        _BROADCASTER_CHECK_CACHE[user_id] = False
        return False


async def get_user_profile_image_url(app_state: AppState, user_id: str) -> Optional[str]:
    """Fetch the current profile image URL for a user from Twitch.

    Results are cached for 5 minutes to improve performance.
    """
    if user_id in _PROFILE_IMAGE_CACHE:
        return _PROFILE_IMAGE_CACHE[user_id]

    twitch: Final = await get_authenticated_twitch_client(app_state, user_id)
    try:
        users: Final = [user async for user in twitch.get_users(user_ids=[user_id])]
        if not users:
            return None
        profile_image_url: Final = users[0].profile_image_url

        _PROFILE_IMAGE_CACHE[user_id] = profile_image_url
        return profile_image_url
    finally:
        await twitch.close()
