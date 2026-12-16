import asyncio
import logging
import secrets
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from http import HTTPStatus
from time import monotonic
from typing import Annotated
from typing import Final
from typing import Optional
from typing import cast
from typing import final
from urllib.parse import quote

import jwt
from attr import dataclass
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi.requests import Request
from fastapi.responses import RedirectResponse
from fastapi.responses import Response
from twitchAPI.helper import first
from twitchAPI.oauth import UserAuthenticator
from twitchAPI.oauth import revoke_token
from twitchAPI.twitch import Twitch

from chatbot2k.app_state import AppState
from chatbot2k.config import Environment
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_current_viewer
from chatbot2k.routes.accounts import link_accounts
from chatbot2k.routes.auth_constants import ACCOUNT_LINK_COOKIE
from chatbot2k.routes.auth_constants import JWT_ALG
from chatbot2k.routes.auth_constants import JWT_EXPIRY_DAYS
from chatbot2k.routes.auth_constants import OAUTH_STATE_COOKIE
from chatbot2k.routes.auth_constants import POST_LOGIN_REDIRECT_COOKIE
from chatbot2k.routes.auth_constants import SCOPES
from chatbot2k.routes.auth_constants import SESSION_COOKIE
from chatbot2k.types.user_info import LoginPlatform
from chatbot2k.types.user_info import UserInfo
from chatbot2k.types.user_info import Viewer
from chatbot2k.utils.auth import end_login
from chatbot2k.utils.redirects import get_safe_redirect_target

logger: Final = logging.getLogger(__name__)

router: Final = APIRouter(prefix="/auth/twitch")


def _build_authorize_url(app_state: AppState, state: str) -> str:
    return (
        "https://id.twitch.tv/oauth2/authorize"
        + "?response_type=code"
        + f"&client_id={quote(app_state.config.twitch_chatbot_web_interface_client_id)}"
        + f"&redirect_uri={quote(app_state.config.twitch_redirect_uri)}"
        + f"&scope={quote(' '.join(scope.value for scope in SCOPES))}"
        + f"&state={quote(state)}"
    )


_STATE_TTL_SECONDS = 600


@final
@dataclass
class _LoginState:
    done: asyncio.Event
    expires_at: float
    session_jwt: Optional[str] = None
    error: Optional[str] = None


_LOGIN: dict[str, _LoginState] = {}
_LOGIN_LOCK = asyncio.Lock()


def _prune_login_states(now: float) -> None:
    expired: Final = [state for state, login_state in _LOGIN.items() if login_state.expires_at <= now]
    for state in expired:
        _LOGIN.pop(state, None)


async def _get_or_create_login_state(state: str) -> tuple[_LoginState, bool]:
    now: Final = monotonic()
    async with _LOGIN_LOCK:
        _prune_login_states(now)
        login_state = _LOGIN.get(state)
        if login_state is not None:
            return login_state, False  # follower
        login_state = _LoginState(done=asyncio.Event(), expires_at=now + _STATE_TTL_SECONDS)
        _LOGIN[state] = login_state
        return login_state, True  # owner


@router.get("/login")
async def twitch_login(
    app_state: Annotated[AppState, Depends(get_app_state)],
    next: Optional[str] = None,  # The page to redirect to after logging in.
    link: bool = False,  # Link the Twitch account to the logged-in Discord account instead of logging in.
) -> Response:
    state: Final = secrets.token_urlsafe(32)
    url: Final = _build_authorize_url(app_state, state)

    response: Final = RedirectResponse(url, status_code=HTTPStatus.FOUND)
    response.set_cookie(
        key=OAUTH_STATE_COOKIE,
        value=state,
        max_age=600,
        httponly=True,
        secure=app_state.config.environment == Environment.PRODUCTION,
        samesite="lax",
        path="/auth/twitch",
    )
    if link:
        response.set_cookie(
            key=ACCOUNT_LINK_COOKIE,
            value="1",
            max_age=600,
            httponly=True,
            secure=app_state.config.environment == Environment.PRODUCTION,
            samesite="lax",
            path="/auth/twitch",
        )
    else:
        response.delete_cookie(key=ACCOUNT_LINK_COOKIE, path="/auth/twitch")
    redirect_target: Final = get_safe_redirect_target(next)
    if redirect_target is None:
        # Don't use a redirect target left over from a previous, unfinished login.
        response.delete_cookie(key=POST_LOGIN_REDIRECT_COOKIE, path="/auth/twitch")
    else:
        response.set_cookie(
            key=POST_LOGIN_REDIRECT_COOKIE,
            value=redirect_target,
            max_age=600,
            httponly=True,
            secure=app_state.config.environment == Environment.PRODUCTION,
            samesite="lax",
            path="/auth/twitch",
        )
    return response


def _build_logged_in_response(request: Request, app_state: AppState, session_jwt: str) -> Response:
    # The redirect target is validated (again), since the cookie could have been tampered with.
    redirect_target: Final = get_safe_redirect_target(request.cookies.get(POST_LOGIN_REDIRECT_COOKIE))
    response: Final = RedirectResponse(
        "/" if redirect_target is None else redirect_target,
        status_code=HTTPStatus.SEE_OTHER,
    )
    response.delete_cookie(key=OAUTH_STATE_COOKIE, path="/auth/twitch")
    response.delete_cookie(key=POST_LOGIN_REDIRECT_COOKIE, path="/auth/twitch")
    response.delete_cookie(key=ACCOUNT_LINK_COOKIE, path="/auth/twitch")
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


def _cancelled_login_response(request: Request, state: str) -> Response:
    expected_state: Final = request.cookies.get(OAUTH_STATE_COOKIE)
    if expected_state is None or not secrets.compare_digest(state, expected_state):
        raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail="OAuth state mismatch")
    is_linking: Final = request.cookies.get(ACCOUNT_LINK_COOKIE) == "1"
    response: Final = RedirectResponse(
        request.url_for("viewer_accounts") if is_linking else request.url_for("login"),
        status_code=HTTPStatus.SEE_OTHER,
    )
    response.delete_cookie(key=OAUTH_STATE_COOKIE, path="/auth/twitch")
    response.delete_cookie(key=POST_LOGIN_REDIRECT_COOKIE, path="/auth/twitch")
    response.delete_cookie(key=ACCOUNT_LINK_COOKIE, path="/auth/twitch")
    return response


@router.get("/callback")
async def twitch_callback(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None,
) -> Response:
    if error is not None and state is not None:
        # E.g. "Cancel" on Twitch's page: back to where the login (or connecting the account) started.
        return _cancelled_login_response(request, state)
    if state is None or code is None:
        raise HTTPException(
            status_code=HTTPStatus.BAD_REQUEST,
            detail="Missing code or state parameter",
        )

    login_state, is_owner = await _get_or_create_login_state(state)

    if not is_owner:
        # Another request is/was handling this state. Wait for it and re-issue cookie.
        await login_state.done.wait()
        if login_state.session_jwt is not None:
            return _build_logged_in_response(request, app_state, login_state.session_jwt)
        raise HTTPException(
            status_code=HTTPStatus.UNAUTHORIZED,
            detail=login_state.error or "Failed to authenticate with Twitch",
        )

    # Only the owner (first request) validated the cookie.
    expected_state: Final = request.cookies.get(OAUTH_STATE_COOKIE)
    if expected_state is None or state != expected_state:
        login_state.error = "OAuth state mismatch"
        raise HTTPException(
            status_code=HTTPStatus.BAD_REQUEST,
            detail="OAuth state mismatch or missing code",
        )

    # Linking: the Twitch account joins the logged-in Discord account (whose session stays).
    viewer: Final = get_current_viewer(request, app_state) if request.cookies.get(ACCOUNT_LINK_COOKIE) else None
    discord_to_link: Final = (
        viewer.discord if viewer is not None and viewer.logged_in_with == LoginPlatform.DISCORD else None
    )

    try:

        async def _do_login() -> str | Response:
            twitch: Final = await Twitch(
                app_state.config.twitch_chatbot_web_interface_client_id,
                app_state.config.twitch_chatbot_web_interface_client_secret,
                authenticate_app=False,
            )
            try:
                auth: Final = UserAuthenticator(twitch, SCOPES, url=app_state.config.twitch_redirect_uri)
                auth_result: Final = await auth.authenticate(user_token=code)  # type: ignore[reportUnknownVariableType]
                if auth_result is None:
                    raise HTTPException(
                        status_code=HTTPStatus.UNAUTHORIZED,
                        detail="Failed to authenticate with Twitch",
                    )
                access_token, refresh_token = cast(tuple[str, str], auth_result)
                await twitch.set_user_authentication(access_token, SCOPES, refresh_token)
                user: Final = await first(twitch.get_users())
                if user is None:
                    raise HTTPException(
                        status_code=HTTPStatus.UNAUTHORIZED,
                        detail="Failed to retrieve user information from Twitch",
                    )

                if discord_to_link is not None:
                    # The Twitch tokens aren't needed: the session stays a Discord login.
                    try:
                        await revoke_token(app_state.config.twitch_chatbot_web_interface_client_id, access_token)
                    except Exception:
                        logger.exception("Failed to revoke the Twitch token after linking accounts.")
                    response: Final = link_accounts(
                        request,
                        app_state,
                        twitch=UserInfo(id=user.id, login=user.login, display_name=user.display_name),
                        discord=discord_to_link,
                    )
                    response.delete_cookie(key=OAUTH_STATE_COOKIE, path="/auth/twitch")
                    response.delete_cookie(key=ACCOUNT_LINK_COOKIE, path="/auth/twitch")
                    return response

                now: Final = datetime.now(UTC)
                expires_at: Final = now + timedelta(days=JWT_EXPIRY_DAYS)
                expires_at_timestamp: Final = int(expires_at.timestamp())

                app_state.database.add_or_update_twitch_token_set(
                    user_id=user.id,
                    access_token=access_token,
                    refresh_token=refresh_token,
                    expires_at=expires_at_timestamp,
                )

                app_state.database.update_account_link_names(
                    twitch_user_id=user.id, twitch_login=user.login, twitch_display_name=user.display_name
                )
                payload: Final = {
                    "platform": LoginPlatform.TWITCH.value,
                    "sub": user.id,
                    "login": user.login,
                    "display_name": user.display_name,
                    "exp": expires_at_timestamp,
                    "iat": int(now.timestamp()),  # Issued at.
                }
                logger.info(f"User {user.id} logged in.")
                session_jwt: Final = jwt.encode(  # type: ignore[reportUnknownMemberType]
                    payload,
                    app_state.config.jwt_secret,
                    algorithm=JWT_ALG,
                )
                return session_jwt
            finally:
                await twitch.close()

        result: Final = await _do_login()
        if isinstance(result, Response):
            login_state.error = "The accounts were linked by another request."
            return result
        login_state.session_jwt = result
        return _build_logged_in_response(request, app_state, result)
    except Exception as e:
        logger.exception("Error during Twitch OAuth callback")
        login_state.error = str(e)
        raise
    finally:
        login_state.done.set()


@router.get("/logout")
async def twitch_logout(
    viewer: Annotated[Optional[Viewer], Depends(get_current_viewer)],
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> Response:
    """Logs out (Twitch or Discord logins): ends the sessions on every device and clears the session cookie."""
    if viewer is not None:
        await end_login(app_state, viewer)

    response: Final = RedirectResponse("/", status_code=HTTPStatus.FOUND)
    response.delete_cookie(
        key=SESSION_COOKIE,
        path="/",
    )
    return response
