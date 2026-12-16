"""Logging in to the web interface with Discord (OAuth2, scope `identify`).

Discord's tokens are only used to find out who logged in, and revoked right away."""

import logging
from typing import Final
from urllib.parse import urlencode

import httpx

from chatbot2k.config import DiscordOAuthSettings
from chatbot2k.types.user_info import DiscordUserInfo

logger: Final = logging.getLogger(__name__)

_AUTHORIZE_URL: Final = "https://discord.com/oauth2/authorize"
_TOKEN_URL: Final = "https://discord.com/api/oauth2/token"  # noqa: S105 (a URL, not a password)
_REVOKE_URL: Final = "https://discord.com/api/oauth2/token/revoke"
_CURRENT_USER_URL: Final = "https://discord.com/api/users/@me"
_TIMEOUT_SECONDS: Final = 10.0


def build_authorize_url(settings: DiscordOAuthSettings, state: str) -> str:
    return (
        _AUTHORIZE_URL
        + "?"
        + urlencode(
            {
                "response_type": "code",
                "client_id": settings.client_id,
                "redirect_uri": settings.redirect_uri,
                "scope": "identify",
                "state": state,
            }
        )
    )


async def fetch_discord_user(settings: DiscordOAuthSettings, code: str) -> DiscordUserInfo:
    """Exchange the authorization code, ask Discord who the user is, and revoke the token again. Raises
    `httpx.HTTPError` if Discord refuses or can't be reached."""
    auth: Final = (settings.client_id, settings.client_secret)
    async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS) as client:
        token_response: Final = await client.post(
            _TOKEN_URL,
            data={"grant_type": "authorization_code", "code": code, "redirect_uri": settings.redirect_uri},
            auth=auth,
        )
        token_response.raise_for_status()
        access_token: Final = str(token_response.json()["access_token"])
        try:
            user_response: Final = await client.get(
                _CURRENT_USER_URL, headers={"Authorization": f"Bearer {access_token}"}
            )
            user_response.raise_for_status()
            user: Final = user_response.json()
        finally:
            try:
                revoke_response: Final = await client.post(
                    _REVOKE_URL, data={"token": access_token, "token_type_hint": "access_token"}, auth=auth
                )
                revoke_response.raise_for_status()
            except httpx.HTTPError:
                logger.exception("Failed to revoke the Discord access token.")
    username: Final = str(user["username"])
    return DiscordUserInfo(
        id=str(user["id"]),
        username=username,
        # The name shown in Discord; accounts without one show their username.
        display_name=str(user.get("global_name") or username),
    )
