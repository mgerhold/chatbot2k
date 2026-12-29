import logging
from collections.abc import Awaitable
from collections.abc import Callable
from datetime import datetime
from functools import cache
from http import HTTPStatus
from pathlib import Path
from typing import Annotated
from typing import Final
from typing import Optional

import jwt
from fastapi import Depends
from fastapi import HTTPException
from starlette.requests import Request
from starlette.templating import Jinja2Templates
from twitchAPI.type import InvalidRefreshTokenException
from twitchAPI.type import InvalidTokenException
from twitchAPI.type import UnauthorizedException

from chatbot2k.admin_navigation import ADMIN_NAV_GROUPS
from chatbot2k.admin_navigation import ADMIN_NAV_OVERVIEW
from chatbot2k.admin_navigation import admin_nav_group_of
from chatbot2k.app_state import AppState
from chatbot2k.config import is_alerts_enabled
from chatbot2k.globals import Globals
from chatbot2k.live_badge import live_badge
from chatbot2k.roles.permissions import Permission
from chatbot2k.roles.web import NOBODY
from chatbot2k.roles.web import BroadcasterLookup
from chatbot2k.roles.web import WebAccess
from chatbot2k.roles.web import web_access
from chatbot2k.routes.auth_constants import JWT_ALG
from chatbot2k.routes.auth_constants import SESSION_COOKIE
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import DiscordUserInfo
from chatbot2k.types.user_info import LoginPlatform
from chatbot2k.types.user_info import UserInfo
from chatbot2k.types.user_info import Viewer
from chatbot2k.utils.assets import asset_url
from chatbot2k.utils.auth import get_user_profile_image_url
from chatbot2k.utils.auth import is_user_broadcaster
from chatbot2k.utils.mime_types import CLIP_UPLOAD_ACCEPT_ATTRIBUTE
from chatbot2k.utils.mime_types import CLIP_UPLOAD_ACCEPTED_FORMATS
from chatbot2k.utils.mime_types import MAX_CLIP_UPLOAD_SIZE_MEGABYTES
from chatbot2k.utils.soundboard import MAX_CLIP_NOTE_LENGTH
from chatbot2k.utils.twitch import get_twitch_user_by_login
from chatbot2k.utils.twitch import get_twitch_user_info_by_ids
from chatbot2k.utils.volume_fader import volume_fader

logger: Final = logging.getLogger(__name__)


@cache
def get_app_state() -> AppState:
    # Returns a singleton instance of `Globals` which implements
    # the `AppState` interface.
    return Globals()


@cache
def get_templates() -> Jinja2Templates:
    templates_path: Final = Path(__file__).parent.parent.parent / "templates"
    if not templates_path.exists():
        raise FileNotFoundError(f"Templates directory not found: {templates_path}")
    templates: Final = Jinja2Templates(templates_path)
    # Used by the clip upload forms.
    templates.env.globals["clip_upload_accept_attribute"] = CLIP_UPLOAD_ACCEPT_ATTRIBUTE  # type: ignore[reportArgumentType]
    templates.env.globals["clip_upload_accepted_formats"] = CLIP_UPLOAD_ACCEPTED_FORMATS  # type: ignore[reportArgumentType]
    templates.env.globals["max_clip_upload_size_megabytes"] = MAX_CLIP_UPLOAD_SIZE_MEGABYTES  # type: ignore[reportArgumentType]
    templates.env.globals["max_clip_note_length"] = MAX_CLIP_NOTE_LENGTH  # type: ignore[reportArgumentType]
    # Used by base.html to load the stylesheet and the script bundle.
    templates.env.globals["asset_url"] = asset_url  # type: ignore[reportArgumentType]
    # Used by the volume controls (`volume_control` in components/media.html).
    templates.env.globals["volume_fader"] = volume_fader  # type: ignore[reportArgumentType]
    # Used by the admin menu (admin/base.html) and the overview tiles.
    templates.env.globals["admin_nav_overview"] = ADMIN_NAV_OVERVIEW  # type: ignore[reportArgumentType]
    templates.env.globals["admin_nav_groups"] = ADMIN_NAV_GROUPS  # type: ignore[reportArgumentType]
    templates.env.globals["admin_nav_group_of"] = admin_nav_group_of  # type: ignore[reportArgumentType]
    templates.env.globals["is_alerts_enabled"] = is_alerts_enabled  # type: ignore[reportArgumentType]
    return templates


def get_current_viewer(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> Optional[Viewer]:
    """Whoever is logged in (from the session cookie), with their linked account, or `None`."""
    session_token: Final = request.cookies.get(SESSION_COOKIE)
    if session_token is None:
        return None

    try:
        payload: Final = jwt.decode(  # type: ignore[reportUnknownMemberType]
            jwt=session_token,
            key=app_state.config.jwt_secret,
            algorithms=[JWT_ALG],
        )
        sub: Final = payload.get("sub")
        if not isinstance(sub, str):
            raise ValueError("Invalid 'sub' claim in JWT payload")
        login: Final = payload.get("login")
        if not isinstance(login, str):
            raise ValueError("Invalid 'login' claim in JWT payload")
        display_name: Final = payload.get("display_name")
        if not isinstance(display_name, str):
            raise ValueError("Invalid 'display_name' claim in JWT payload")
        # Sessions from before the Discord login have no platform claim: they are Twitch logins.
        platform: Final = LoginPlatform(payload.get("platform", LoginPlatform.TWITCH))
    except (jwt.InvalidTokenError, KeyError, ValueError):
        return None

    # The JWT may outlive the login (e.g. after a logout on another device). Treat such a session as expired.
    match platform:
        case LoginPlatform.TWITCH:
            if app_state.database.get_twitch_token_set(user_id=sub) is None:
                return None
            link = app_state.database.get_account_link(twitch_user_id=sub)
            return Viewer(
                logged_in_with=platform,
                twitch=UserInfo(id=sub, login=login, display_name=display_name),
                discord=(
                    None
                    if link is None
                    else DiscordUserInfo(
                        id=link.discord_user_id,
                        username=link.discord_username,
                        display_name=link.discord_display_name,
                    )
                ),
            )
        case LoginPlatform.DISCORD:
            if app_state.database.get_discord_login(discord_user_id=sub) is None:
                return None
            link = app_state.database.get_account_link(discord_user_id=sub)
            return Viewer(
                logged_in_with=platform,
                twitch=(
                    None
                    if link is None
                    else UserInfo(
                        id=link.twitch_user_id,
                        login=link.twitch_login,
                        display_name=link.twitch_display_name,
                    )
                ),
                discord=DiscordUserInfo(id=sub, username=login, display_name=display_name),
            )


def get_current_user(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> Optional[UserInfo]:
    """The Twitch account of whoever is logged in: the one they logged in with, or the one linked to their Discord
    account. The viewer area's Twitch features (notifications, clip suggestions, email) are keyed by it."""
    viewer: Final = get_current_viewer(request, app_state)
    return None if viewer is None else viewer.twitch


class NotAuthenticatedException(HTTPException):
    """Raised when a page requires a logged-in user, but nobody is logged in. Browsers opening such a
    page are redirected to the login page (see `main.py`)."""

    def __init__(self) -> None:
        super().__init__(status_code=HTTPStatus.UNAUTHORIZED, detail="Not authenticated")


def get_authenticated_user(
    current_user: Annotated[Optional[UserInfo], Depends(get_current_user)],
) -> UserInfo:
    """Dependency that ensures a user is logged in, otherwise raises 401."""
    if current_user is None:
        raise NotAuthenticatedException()
    return current_user


def get_authenticated_viewer(
    viewer: Annotated[Optional[Viewer], Depends(get_current_viewer)],
) -> Viewer:
    """Dependency that ensures someone is logged in (with Twitch or Discord), otherwise raises 401."""
    if viewer is None:
        raise NotAuthenticatedException()
    return viewer


def _require_twitch_login(viewer: Optional[Viewer]) -> None:
    """The admin area needs a Twitch login: a Discord login linked to the broadcaster's account isn't enough."""
    if viewer is not None and viewer.logged_in_with != LoginPlatform.TWITCH:
        raise HTTPException(
            status_code=HTTPStatus.FORBIDDEN,
            detail="Log in with Twitch to use this page.",
        )


async def get_broadcaster_user(
    current_user: Annotated[UserInfo, Depends(get_authenticated_user)],
    viewer: Annotated[Optional[Viewer], Depends(get_current_viewer)],
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> UserInfo:
    """Dependency that ensures the logged-in user is the broadcaster (logged in with Twitch)."""
    _require_twitch_login(viewer)
    if not await is_user_broadcaster(app_state, current_user.id):
        raise HTTPException(
            status_code=HTTPStatus.FORBIDDEN,
            detail="Broadcaster access required",
        )
    return current_user


def get_broadcaster_lookup(app_state: Annotated[AppState, Depends(get_app_state)]) -> BroadcasterLookup:
    """Asks Twitch (with the app's token, cached by login) for the user ID of the configured channel."""

    async def _lookup() -> Optional[str]:
        broadcaster: Final = await get_twitch_user_by_login(app_state.config.twitch_channel, app_state)
        return None if broadcaster is None else broadcaster.id

    return _lookup


async def get_web_access(
    viewer: Annotated[Optional[Viewer], Depends(get_current_viewer)],
    app_state: Annotated[AppState, Depends(get_app_state)],
    broadcaster_lookup: Annotated[BroadcasterLookup, Depends(get_broadcaster_lookup)],
) -> WebAccess:
    """Whoever is logged in (with Twitch or Discord) and the named permissions they hold (#505). Computed once per
    request; `require` and `get_common_context` use it."""
    if viewer is None:
        return NOBODY
    return await web_access(app_state.roles, viewer, broadcaster_lookup)


@cache
def require(permission: Permission) -> Callable[..., Awaitable[Viewer]]:
    """A dependency that ensures whoever is logged in holds the named permission (#505), and returns them. Nobody
    logged in: 401 (browsers are sent to the login page); without the permission: 403. It is the same dependency for
    the same permission, so a route that uses it twice (on its router and as a parameter) checks once."""

    async def _require(access: Annotated[WebAccess, Depends(get_web_access)]) -> Viewer:
        if access.viewer is None:
            raise NotAuthenticatedException()
        if not access.holds(permission):
            raise HTTPException(
                status_code=HTTPStatus.FORBIDDEN,
                detail=f"This needs the permission “{permission.value}”.",
            )
        return access.viewer

    _require.__name__ = f"require_{permission.name.lower()}"
    return _require


async def _is_the_broadcaster_without_tokens(app_state: AppState, twitch_user_id: str) -> bool:
    """Whether the Twitch account (linked to a Discord login, so without Twitch tokens of the user) is the
    broadcaster's. Uses the app's token. Only for hints: access to the admin area needs a Twitch login."""
    try:
        broadcaster: Final = await get_twitch_user_by_login(app_state.config.twitch_channel, app_state)
    except Exception:
        logger.exception("Failed to look up the broadcaster's Twitch account.")
        return False
    return broadcaster is not None and broadcaster.id == twitch_user_id


async def get_common_context(
    viewer: Annotated[Optional[Viewer], Depends(get_current_viewer)],
    app_state: Annotated[AppState, Depends(get_app_state)],
    access: Annotated[WebAccess, Depends(get_web_access)],
) -> CommonContext:
    current_user: Optional[UserInfo] = None if viewer is None else viewer.twitch
    profile_image_url: Optional[str] = None
    logged_in_with_twitch = viewer is not None and viewer.logged_in_with == LoginPlatform.TWITCH
    if current_user is not None and logged_in_with_twitch:
        try:
            profile_image_url = await get_user_profile_image_url(
                app_state,
                current_user.id,
            )
        except (InvalidRefreshTokenException, InvalidTokenException, UnauthorizedException):
            # Twitch rejected the stored tokens (revoked, password change, ...),
            # so the session is stale even though the JWT is still valid.
            current_user = None
            viewer = None
            logged_in_with_twitch = False
    elif current_user is not None:
        # Logged in with Discord, linked to this Twitch account: there are no Twitch tokens of the user.
        try:
            twitch_user: Final = (await get_twitch_user_info_by_ids([current_user.id], app_state)).get(current_user.id)
            profile_image_url = None if twitch_user is None else twitch_user.profile_image_url
        except Exception:
            logger.exception("Failed to look up the profile image of a linked Twitch account.")
    # The admin area needs a Twitch login (see `get_broadcaster_user`).
    is_broadcaster: Final = (
        current_user is not None and logged_in_with_twitch and await is_user_broadcaster(app_state, current_user.id)
    )
    admin_needs_twitch_login: Final = (
        current_user is not None
        and not logged_in_with_twitch
        and await _is_the_broadcaster_without_tokens(app_state, current_user.id)
    )
    connectable_platform: Optional[LoginPlatform] = None
    if viewer is not None and viewer.twitch is None:
        connectable_platform = LoginPlatform.TWITCH
    elif viewer is not None and viewer.discord is None and app_state.config.discord_oauth_settings is not None:
        connectable_platform = LoginPlatform.DISCORD
    pending_clips_count: Final = app_state.database.get_number_of_pending_soundboard_clips()

    # Get notification counts for the current user
    if current_user is not None:
        notifications: Final = app_state.database.get_notifications(twitch_user_id=current_user.id)
        unread_notifications_count = sum(1 for n in notifications if not n.has_been_read)
        total_notifications_count = len(notifications)
    else:
        unread_notifications_count = 0
        total_notifications_count = 0

    return CommonContext(
        bot_name=app_state.database.retrieve_configuration_setting_or_default(
            ConfigurationSettingKind.BOT_NAME,
            default="<bot name not set>",
        ),
        author_name=app_state.database.retrieve_configuration_setting_or_default(
            ConfigurationSettingKind.AUTHOR_NAME,
            default="<author name not set>",
        ),
        copyright_year=datetime.now().year,
        current_user=current_user,
        viewer=viewer,
        profile_image_url=profile_image_url,
        is_broadcaster=is_broadcaster,
        # Nothing if the session turned out to be stale (see above).
        permissions=access.permissions if viewer is not None else frozenset(),
        connectable_platform=connectable_platform,
        admin_needs_twitch_login=admin_needs_twitch_login,
        pending_clips_count=pending_clips_count,
        pending_quotes_count=app_state.database.get_number_of_pending_quotes(),
        unread_notifications_count=unread_notifications_count,
        total_notifications_count=total_notifications_count,
        live_badge=live_badge(app_state.database, channel=app_state.config.twitch_channel),
    )
