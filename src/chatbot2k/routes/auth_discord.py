"""Logging in to the web interface with Discord, and linking a Discord account to the logged-in Twitch account.

Only offered if the Discord OAuth2 settings are set (see `Config.discord_oauth_settings`)."""

import logging
import secrets
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from http import HTTPStatus
from typing import Annotated
from typing import Final
from typing import Optional

import httpx
import jwt
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi.requests import Request
from fastapi.responses import RedirectResponse
from fastapi.responses import Response

from chatbot2k.app_state import AppState
from chatbot2k.config import DiscordOAuthSettings
from chatbot2k.config import Environment
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_current_viewer
from chatbot2k.routes.accounts import link_accounts
from chatbot2k.routes.auth_constants import ACCOUNT_LINK_COOKIE
from chatbot2k.routes.auth_constants import JWT_ALG
from chatbot2k.routes.auth_constants import JWT_EXPIRY_DAYS
from chatbot2k.routes.auth_constants import POST_LOGIN_REDIRECT_COOKIE
from chatbot2k.routes.auth_constants import SESSION_COOKIE
from chatbot2k.types.user_info import LoginPlatform
from chatbot2k.utils import discord_oauth
from chatbot2k.utils.redirects import get_safe_redirect_target

logger: Final = logging.getLogger(__name__)

router: Final = APIRouter(prefix="/auth/discord")

_COOKIE_PATH: Final = "/auth/discord"
_STATE_COOKIE: Final = "discord_oauth_state"
_COOKIE_MAX_AGE_SECONDS: Final = 600


def _settings(app_state: AppState) -> DiscordOAuthSettings:
    settings: Final = app_state.config.discord_oauth_settings
    if settings is None:
        raise HTTPException(status_code=HTTPStatus.NOT_FOUND, detail="Logging in with Discord isn't set up.")
    return settings


def _set_cookie(response: Response, app_state: AppState, key: str, value: str) -> None:
    response.set_cookie(
        key=key,
        value=value,
        max_age=_COOKIE_MAX_AGE_SECONDS,
        httponly=True,
        secure=app_state.config.environment == Environment.PRODUCTION,
        samesite="lax",
        path=_COOKIE_PATH,
    )


def _delete_login_cookies(response: Response) -> None:
    for key in (_STATE_COOKIE, ACCOUNT_LINK_COOKIE, POST_LOGIN_REDIRECT_COOKIE):
        response.delete_cookie(key=key, path=_COOKIE_PATH)


@router.get("/login", name="discord_login")
async def discord_login(
    app_state: Annotated[AppState, Depends(get_app_state)],
    next: Optional[str] = None,  # The page to redirect to after logging in.
    link: bool = False,  # Link the Discord account to the logged-in Twitch account instead of logging in.
) -> Response:
    settings: Final = _settings(app_state)
    state: Final = secrets.token_urlsafe(32)
    response: Final = RedirectResponse(discord_oauth.build_authorize_url(settings, state), status_code=HTTPStatus.FOUND)
    _delete_login_cookies(response)
    _set_cookie(response, app_state, _STATE_COOKIE, state)
    if link:
        _set_cookie(response, app_state, ACCOUNT_LINK_COOKIE, "1")
    redirect_target: Final = get_safe_redirect_target(next)
    if redirect_target is not None:
        _set_cookie(response, app_state, POST_LOGIN_REDIRECT_COOKIE, redirect_target)
    return response


@router.get("/callback", name="discord_callback")
async def discord_callback(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None,
) -> Response:
    settings: Final = _settings(app_state)
    expected_state: Final = request.cookies.get(_STATE_COOKIE)
    if state is None or expected_state is None or not secrets.compare_digest(state, expected_state):
        raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail="OAuth state mismatch")
    is_linking: Final = request.cookies.get(ACCOUNT_LINK_COOKIE) == "1"
    if error is not None or code is None:
        # E.g. "Cancel" on Discord's page.
        cancelled: Final = RedirectResponse(
            request.url_for("viewer_accounts") if is_linking else request.url_for("login"),
            status_code=HTTPStatus.SEE_OTHER,
        )
        _delete_login_cookies(cancelled)
        return cancelled

    try:
        discord_user: Final = await discord_oauth.fetch_discord_user(settings, code)
    except (httpx.HTTPError, KeyError, ValueError) as e:
        logger.exception("Logging in with Discord failed.")
        raise HTTPException(status_code=HTTPStatus.BAD_GATEWAY, detail="Discord couldn't confirm the login.") from e

    viewer: Final = get_current_viewer(request, app_state) if is_linking else None
    if viewer is not None and viewer.logged_in_with == LoginPlatform.TWITCH and viewer.twitch is not None:
        # Linking: the Discord account joins the logged-in Twitch account (whose session stays).
        linked: Final = link_accounts(request, app_state, twitch=viewer.twitch, discord=discord_user)
        _delete_login_cookies(linked)
        return linked

    now: Final = datetime.now(UTC)
    app_state.database.add_or_update_discord_login(
        discord_user_id=discord_user.id,
        username=discord_user.username,
        display_name=discord_user.display_name,
        logged_in_at=now,
    )
    app_state.database.update_account_link_names(
        discord_user_id=discord_user.id,
        discord_username=discord_user.username,
        discord_display_name=discord_user.display_name,
    )
    expires_at: Final = int((now + timedelta(days=JWT_EXPIRY_DAYS)).timestamp())
    session_jwt: Final = jwt.encode(  # type: ignore[reportUnknownMemberType]
        {
            "platform": LoginPlatform.DISCORD.value,
            "sub": discord_user.id,
            "login": discord_user.username,
            "display_name": discord_user.display_name,
            "exp": expires_at,
            "iat": int(now.timestamp()),
        },
        app_state.config.jwt_secret,
        algorithm=JWT_ALG,
    )
    logger.info(f"Discord user {discord_user.id} logged in.")

    # The redirect target is validated (again), since the cookie could have been tampered with.
    redirect_target: Final = get_safe_redirect_target(request.cookies.get(POST_LOGIN_REDIRECT_COOKIE))
    response: Final = RedirectResponse(
        request.url_for("viewer_privacy") if redirect_target is None else redirect_target,
        status_code=HTTPStatus.SEE_OTHER,
    )
    _delete_login_cookies(response)
    response.set_cookie(
        key=SESSION_COOKIE,
        value=session_jwt,
        max_age=JWT_EXPIRY_DAYS * 24 * 60 * 60,
        httponly=True,
        secure=app_state.config.environment == Environment.PRODUCTION,
        samesite="lax",
        path="/",
    )
    return response
