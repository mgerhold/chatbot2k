"""Admin page "Twitch Channel": connect the broadcaster's channel to the bot's Twitch app (see `channel_connection`).

Included in the admin router, so only the broadcaster can open it. Connecting is an OAuth flow with the bot's app:
`/connect` sends the broadcaster to Twitch, and Twitch sends them back to `/callback`.
"""

import secrets
from datetime import datetime
from enum import StrEnum
from http import HTTPStatus
from typing import Annotated
from typing import Final
from typing import Optional

from babel.dates import format_datetime
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from starlette.requests import Request
from starlette.responses import RedirectResponse
from starlette.responses import Response
from starlette.templating import Jinja2Templates

from chatbot2k.app_state import AppState
from chatbot2k.builtins import get_timezone_and_locale
from chatbot2k.channel_connection import OPTIONAL_SCOPE_PURPOSES
from chatbot2k.channel_connection import ChannelConnectionState
from chatbot2k.channel_connection import ConnectError
from chatbot2k.channel_connection import ConnectFailure
from chatbot2k.config import Environment
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_templates
from chatbot2k.types.template_contexts import AdminDashboardActivePage
from chatbot2k.types.template_contexts import AdminTwitchChannelContext
from chatbot2k.types.template_contexts import ChannelConnectionDetail
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.template_contexts import PageNotice

router: Final = APIRouter(prefix="/twitch-channel")

_PATH: Final = "/admin/twitch-channel"
_STATE_COOKIE: Final = "twitch_channel_oauth_state"
_STATE_TTL_SECONDS: Final = 600


class _Result(StrEnum):
    """What happened, shown on the page after a redirect (`?result=...`)."""

    CONNECTED = "connected"
    DISCONNECTED = "disconnected"
    DENIED = "denied"
    WRONG_ACCOUNT = "wrong_account"
    MISSING_SCOPES = "missing_scopes"
    FAILED = "failed"
    EXPIRED = "expired"


def _notice(result: _Result, channel: str) -> PageNotice:
    match result:
        case _Result.CONNECTED:
            return PageNotice(tone="success", title="Channel connected")
        case _Result.DISCONNECTED:
            return PageNotice(tone="success", title="Channel disconnected", message="The authorization was revoked.")
        case _Result.DENIED:
            return PageNotice(tone="warning", title="Not connected", message="The authorization was cancelled.")
        case _Result.WRONG_ACCOUNT:
            return PageNotice(
                tone="danger",
                title="Wrong Twitch account",
                message=f"Log in to Twitch as {channel}, then connect again.",
            )
        case _Result.MISSING_SCOPES:
            return PageNotice(
                tone="danger",
                title="Permission missing",
                message="The bot needs to manage channel point rewards and redemptions. Connect again and allow it.",
            )
        case _Result.FAILED:
            return PageNotice(
                tone="danger", title="Connecting failed", message="Twitch didn't accept the authorization. Try again."
            )
        case _Result.EXPIRED:
            return PageNotice(
                tone="danger", title="Connecting failed", message="The request expired or was invalid. Try again."
            )


def _redirect_to_page(result: Optional[_Result] = None) -> RedirectResponse:
    query: Final = "" if result is None else f"?result={result.value}"
    response: Final = RedirectResponse(f"{_PATH}{query}", status_code=HTTPStatus.SEE_OTHER)
    response.delete_cookie(key=_STATE_COOKIE, path=_PATH)
    return response


def _details(app_state: AppState) -> list[ChannelConnectionDetail]:
    status: Final = app_state.channel_connection.status()
    if status.login is None:
        return []
    timezone, locale = get_timezone_and_locale(app_state)

    def date(label: str, value: Optional[datetime]) -> ChannelConnectionDetail:
        if value is None:
            return ChannelConnectionDetail(label=label, value="Never")
        return ChannelConnectionDetail(
            label=label,
            value=format_datetime(value.astimezone(timezone), format="medium", locale=locale),
            iso=value.isoformat(),
        )

    return [
        ChannelConnectionDetail(label="Account", value=status.login),
        ChannelConnectionDetail(label="Permissions", value=", ".join(status.scopes) or "None"),
        date("Connected", status.connected_at),
        date("Last checked", status.last_validated_at),
        date("Last token refresh", status.last_refreshed_at),
    ]


@router.get("", name="admin_twitch_channel")
async def admin_twitch_channel(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    result: Optional[str] = None,
) -> Response:
    connection: Final = app_state.channel_connection
    status: Final = connection.status()
    known_result: Final = _Result(result) if result in _Result.__members__.values() else None
    context: Final = AdminTwitchChannelContext(
        **common_context.model_dump(),
        active_page=AdminDashboardActivePage.TWITCH_CHANNEL,
        state=status.state.value,
        channel=connection.channel,
        details=_details(app_state),
        error=status.error,
        notice=None if known_result is None else _notice(known_result, connection.channel),
        # Behind the reverse proxy, the request's own URL can have the wrong scheme or host.
        callback_url=f"https://<your domain>{request.app.url_path_for('twitch_channel_callback')}",
        missing_optional_scopes=list(connection.missing_optional_scopes()),
        missing_optional_scope_purposes=[
            f"{scope.value}, to {purpose}"
            for scope, purpose in OPTIONAL_SCOPE_PURPOSES.items()
            if scope.value in connection.missing_optional_scopes()
        ],
    )
    return templates.TemplateResponse(request=request, name="admin/twitch_channel.html", context=context.model_dump())


@router.get("/connect", name="connect_twitch_channel")
async def connect_twitch_channel(app_state: Annotated[AppState, Depends(get_app_state)]) -> Response:
    if app_state.channel_connection.status().state == ChannelConnectionState.NOT_SET_UP:
        raise HTTPException(status_code=HTTPStatus.NOT_FOUND, detail="Connecting the Twitch channel isn't set up.")
    state: Final = secrets.token_urlsafe(32)
    response: Final = RedirectResponse(app_state.channel_connection.authorize_url(state), status_code=HTTPStatus.FOUND)
    response.set_cookie(
        key=_STATE_COOKIE,
        value=state,
        max_age=_STATE_TTL_SECONDS,
        httponly=True,
        secure=app_state.config.environment == Environment.PRODUCTION,
        samesite="lax",
        path=_PATH,
    )
    return response


@router.get("/callback", name="twitch_channel_callback")
async def twitch_channel_callback(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None,
) -> Response:
    expected_state: Final = request.cookies.get(_STATE_COOKIE)
    if state is None or expected_state is None or not secrets.compare_digest(state, expected_state):
        return _redirect_to_page(_Result.EXPIRED)
    if error is not None:
        return _redirect_to_page(_Result.DENIED)
    if code is None:
        return _redirect_to_page(_Result.FAILED)
    try:
        await app_state.channel_connection.connect(code)
    except ConnectError as e:
        match e.failure:
            case ConnectFailure.WRONG_ACCOUNT:
                return _redirect_to_page(_Result.WRONG_ACCOUNT)
            case ConnectFailure.MISSING_SCOPES:
                return _redirect_to_page(_Result.MISSING_SCOPES)
            case ConnectFailure.FAILED:
                return _redirect_to_page(_Result.FAILED)
    # Listening for channel point redemptions needs the connection (see `MonitoredStreamsManager`).
    app_state.monitored_channels_changed.set()
    return _redirect_to_page(_Result.CONNECTED)


@router.post("/disconnect", name="disconnect_twitch_channel")
async def disconnect_twitch_channel(app_state: Annotated[AppState, Depends(get_app_state)]) -> Response:
    await app_state.channel_connection.disconnect()
    return _redirect_to_page(_Result.DISCONNECTED)
