"""The viewer's connected accounts (/viewer/accounts): connecting (linking) their Twitch and Discord accounts, so that
logging in with either shows the same viewer area and data, and disconnecting them again."""

import logging
from datetime import UTC
from datetime import datetime
from enum import StrEnum
from typing import Annotated
from typing import Final
from typing import Optional
from typing import final

from fastapi import APIRouter
from fastapi import Depends
from fastapi import Query
from starlette.requests import Request
from starlette.responses import RedirectResponse
from starlette.responses import Response
from starlette.templating import Jinja2Templates

from chatbot2k.app_state import AppState
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_authenticated_viewer
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_templates
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.template_contexts import ProfileNotice
from chatbot2k.types.template_contexts import ViewerAccountsContext
from chatbot2k.types.template_contexts import ViewerDashboardActivePage
from chatbot2k.types.user_info import DiscordUserInfo
from chatbot2k.types.user_info import UserInfo
from chatbot2k.types.user_info import Viewer

# Included by the viewer router (/viewer). For Twitch and Discord logins: either can connect the other account.
router: Final = APIRouter(prefix="/accounts", dependencies=[Depends(get_authenticated_viewer)])

logger: Final = logging.getLogger(__name__)


@final
class AccountsMessage(StrEnum):
    """Messages to display on the connected accounts page (after a redirect)."""

    CONNECTED = "accounts_connected"
    CONFLICT = "accounts_conflict"
    DISCONNECTED = "accounts_disconnected"
    ALREADY_DISCONNECTED = "already_disconnected"


def _notice(message: AccountsMessage) -> ProfileNotice:
    match message:
        case AccountsMessage.CONNECTED:
            return ProfileNotice(
                tone="success",
                title="Accounts connected",
                text="You can log in with either account now. Both show the same data.",
            )
        case AccountsMessage.CONFLICT:
            return ProfileNotice(
                tone="warning",
                title="Couldn't connect the accounts",
                text="One of them is connected to another account already. Log in with it and disconnect it first.",
            )
        case AccountsMessage.DISCONNECTED:
            return ProfileNotice(tone="success", title="Accounts disconnected")
        case AccountsMessage.ALREADY_DISCONNECTED:
            return ProfileNotice(tone="info", title="The accounts were already disconnected")


def _back(request: Request, message: AccountsMessage) -> Response:
    return RedirectResponse(
        str(request.url_for("viewer_accounts").include_query_params(message=message)), status_code=303
    )


@router.get("", name="viewer_accounts")
async def viewer_accounts(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    viewer: Annotated[Viewer, Depends(get_authenticated_viewer)],
    message: Annotated[Optional[AccountsMessage], Query()] = None,
) -> Response:
    context: Final = ViewerAccountsContext(
        **common_context.model_dump(),
        active_page=ViewerDashboardActivePage.ACCOUNTS,
        logged_in_viewer=viewer,
        discord_login_available=app_state.config.discord_oauth_settings is not None,
        notice=None if message is None else _notice(message),
    )
    return templates.TemplateResponse(request=request, name="viewer/accounts.html", context=context.model_dump())


@router.post("/disconnect", name="accounts_disconnect")
async def accounts_disconnect(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    viewer: Annotated[Viewer, Depends(get_authenticated_viewer)],
) -> Response:
    """Disconnect (unlink) the viewer's Twitch and Discord accounts. Each keeps its own data."""
    disconnected: Final = (
        app_state.database.delete_account_link(twitch_user_id=viewer.twitch.id)
        if viewer.twitch is not None
        else viewer.discord is not None and app_state.database.delete_account_link(discord_user_id=viewer.discord.id)
    )
    return _back(request, AccountsMessage.DISCONNECTED if disconnected else AccountsMessage.ALREADY_DISCONNECTED)


def link_accounts(request: Request, app_state: AppState, *, twitch: UserInfo, discord: DiscordUserInfo) -> Response:
    """Link the two accounts (after logging in with the second one), and go back to the connected accounts page."""
    try:
        app_state.database.add_account_link(
            twitch_user_id=twitch.id,
            twitch_login=twitch.login,
            twitch_display_name=twitch.display_name,
            discord_user_id=discord.id,
            discord_username=discord.username,
            discord_display_name=discord.display_name,
            linked_at=datetime.now(UTC),
        )
    except ValueError:
        return _back(request, AccountsMessage.CONFLICT)
    logger.info(f"Linked Twitch user {twitch.id} and Discord user {discord.id}.")
    return _back(request, AccountsMessage.CONNECTED)
