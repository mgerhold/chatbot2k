"""The admin's Discord Channels page (#367): the names that scripts post to with 'discord_send', each standing for a
Discord channel. Scripts never contain Discord channel IDs, so a channel can be changed here without changing scripts.

The channel is chosen from the text channels the bot can post in; while Discord isn't reachable, its ID is entered
instead. Included in the admin router, so only the broadcaster can use it.
"""

import logging
from typing import Annotated
from typing import Final
from typing import Optional

from fastapi import APIRouter
from fastapi import Depends
from fastapi import Form
from fastapi import HTTPException
from starlette.requests import Request
from starlette.responses import RedirectResponse
from starlette.responses import Response
from starlette.templating import Jinja2Templates

from chatbot2k.app_state import AppState
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_templates
from chatbot2k.discord_messages import DiscordTextChannelOption
from chatbot2k.discord_messages import channel_name_error
from chatbot2k.discord_messages import get_discord_text_channel_options
from chatbot2k.discord_messages import normalize_channel_name
from chatbot2k.discord_messages import parse_channel_id
from chatbot2k.types.template_contexts import AdminDashboardActivePage
from chatbot2k.types.template_contexts import AdminDiscordChannelsContext
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.template_contexts import DiscordScriptChannelEntry
from chatbot2k.utils.htmx import HX_RESWAP_HEADER
from chatbot2k.utils.htmx import Toast
from chatbot2k.utils.htmx import ToastKind
from chatbot2k.utils.htmx import close_dialogs
from chatbot2k.utils.htmx import is_htmx_request
from chatbot2k.utils.htmx import trigger_toast

router: Final = APIRouter(prefix="/discord-channels")

logger: Final = logging.getLogger(__name__)


def _channels(app_state: AppState) -> list[DiscordScriptChannelEntry]:
    return [
        DiscordScriptChannelEntry(
            name=channel.name,
            discord_channel_id=str(channel.discord_channel_id),
            discord_channel_name=channel.discord_channel_name,
            allow_pings=channel.allow_pings,
        )
        for channel in app_state.database.get_discord_script_channels()
    ]


def _find_channel(app_state: AppState, name: str) -> DiscordScriptChannelEntry:
    channel: Final = next((channel for channel in _channels(app_state) if channel.name == name), None)
    if channel is None:
        raise HTTPException(status_code=404, detail=f"The Discord channel '{name}' doesn't exist anymore.")
    return channel


def _validate(
    app_state: AppState,
    *,
    name: str,
    discord_channel_id: str,
    options: Optional[list[DiscordTextChannelOption]],
    current: Optional[DiscordScriptChannelEntry],
) -> tuple[dict[str, str], Optional[tuple[int, str]]]:
    """The inline errors of the form ({"name" | "discord_channel_id": message}), and the chosen Discord channel (ID
    and name) if there are none."""
    errors: Final[dict[str, str]] = {}
    name_error: Final = channel_name_error(name)
    if name_error is not None:
        errors["name"] = name_error
    elif (current is None or name != current.name) and app_state.database.get_discord_script_channel(name) is not None:
        errors["name"] = f"'{name}' already exists. Choose another name."

    chosen: Optional[tuple[int, str]] = None
    channel_id: Final = parse_channel_id(discord_channel_id)
    keeps_current: Final = (
        current is not None and channel_id is not None and str(channel_id) == current.discord_channel_id
    )
    if channel_id is None:
        errors["discord_channel_id"] = (
            "Choose a channel." if options else "Enter the channel's ID: 17 to 20 digits, e.g. 123456789012345678."
        )
    elif options is not None:
        option = next((option for option in options if option.id == channel_id), None)
        if option is not None:
            chosen = (option.id, option.name)
        elif keeps_current and current is not None:
            # The channel can't be reached right now (e.g. the bot lost its permissions), but it may stay.
            chosen = (channel_id, current.discord_channel_name)
        else:
            errors["discord_channel_id"] = "Choose a channel from the list."
    else:
        # Without Discord, the name of the channel is only known if it stays the same.
        chosen = (channel_id, current.discord_channel_name if keeps_current and current is not None else "")
    return errors, (chosen if not errors else None)


async def _editor_response(
    request: Request,
    app_state: AppState,
    templates: Jinja2Templates,
    *,
    channel: Optional[DiscordScriptChannelEntry],
    values: Optional[dict[str, str]] = None,
    errors: Optional[dict[str, str]] = None,
    options: Optional[list[DiscordTextChannelOption]] = None,
    options_loaded: bool = False,
) -> Response:
    """The sheet: adding (`channel=None`) or editing a channel, with inline errors (422)."""
    if values is None:
        values = {
            "name": "" if channel is None else channel.name,
            "discord_channel_id": "" if channel is None else channel.discord_channel_id,
            "allow_pings": "on" if channel is not None and channel.allow_pings else "",
        }
    if not options_loaded:
        options = await get_discord_text_channel_options(app_state)
    guilds: Final = {option.guild_name for option in options or []}
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/discord_channel_editor.html",
        context={
            "channel": None if channel is None else channel.model_dump(),
            "values": values,
            "errors": errors or {},
            "options": None
            if options is None
            else [
                {
                    "id": str(option.id),
                    "label": f"#{option.name}" + (f" ({option.guild_name})" if len(guilds) > 1 else ""),
                }
                for option in options
            ],
        },
        status_code=422 if errors else 200,
    )


def _list_response(request: Request, app_state: AppState, templates: Jinja2Templates, message: str) -> Response:
    """After a change: the list (out of band), closing the sheet, and a toast."""
    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("admin_discord_channels"), status_code=303)
    response: Final = templates.TemplateResponse(
        request=request,
        name="admin/partials/discord_channel_list.html",
        context={"channels": [channel.model_dump() for channel in _channels(app_state)], "oob": True},
    )
    response.headers[HX_RESWAP_HEADER] = "none"
    close_dialogs(response)
    return trigger_toast(response, Toast(kind=ToastKind.SUCCESS, message=message))


@router.get("", name="admin_discord_channels")
async def admin_discord_channels(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    context: Final = AdminDiscordChannelsContext(
        **common_context.model_dump(),
        active_page=AdminDashboardActivePage.DISCORD_CHANNELS,
        channels=_channels(app_state),
    )
    return templates.TemplateResponse(request=request, name="admin/discord_channels.html", context=context.model_dump())


@router.get("/new", name="new_discord_channel_editor")
async def new_discord_channel_editor(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """The content of the sheet for adding a channel (loaded with htmx)."""
    return await _editor_response(request, app_state, templates, channel=None)


@router.get("/{name}/edit", name="discord_channel_editor")
async def discord_channel_editor(
    request: Request,
    name: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """The content of the edit sheet of a channel (loaded with htmx)."""
    return await _editor_response(request, app_state, templates, channel=_find_channel(app_state, name))


@router.post("/add", name="add_discord_channel")
async def add_discord_channel(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    channel_name: Annotated[str, Form()] = "",
    discord_channel_id: Annotated[str, Form()] = "",
    allow_pings: Annotated[str, Form()] = "",
) -> Response:
    """Add a channel. With htmx, problems come back in the sheet (422); without, as an error page."""
    name: Final = normalize_channel_name(channel_name)
    options: Final = await get_discord_text_channel_options(app_state)
    errors, chosen = _validate(
        app_state, name=name, discord_channel_id=discord_channel_id, options=options, current=None
    )
    if chosen is None:
        if not is_htmx_request(request):
            raise HTTPException(status_code=400, detail=" ".join(errors.values()))
        return await _editor_response(
            request,
            app_state,
            templates,
            channel=None,
            values={"name": channel_name, "discord_channel_id": discord_channel_id, "allow_pings": allow_pings},
            errors=errors,
            options=options,
            options_loaded=True,
        )
    app_state.database.add_discord_script_channel(
        name=name, discord_channel_id=chosen[0], discord_channel_name=chosen[1], allow_pings=bool(allow_pings)
    )
    logger.info(f"Added the Discord channel '{name}' for scripts ({chosen[0]}).")
    return _list_response(request, app_state, templates, f"'{name}' added.")


@router.post("/{old_name}/update", name="update_discord_channel")
async def update_discord_channel(
    request: Request,
    old_name: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    channel_name: Annotated[str, Form()] = "",
    discord_channel_id: Annotated[str, Form()] = "",
    allow_pings: Annotated[str, Form()] = "",
) -> Response:
    """Rename a channel and change the Discord channel it stands for."""
    current: Final = _find_channel(app_state, old_name)
    name: Final = normalize_channel_name(channel_name)
    options: Final = await get_discord_text_channel_options(app_state)
    errors, chosen = _validate(
        app_state, name=name, discord_channel_id=discord_channel_id, options=options, current=current
    )
    if chosen is None:
        if not is_htmx_request(request):
            raise HTTPException(status_code=400, detail=" ".join(errors.values()))
        return await _editor_response(
            request,
            app_state,
            templates,
            channel=current,
            values={"name": channel_name, "discord_channel_id": discord_channel_id, "allow_pings": allow_pings},
            errors=errors,
            options=options,
            options_loaded=True,
        )
    app_state.database.update_discord_script_channel(
        old_name=current.name,
        name=name,
        discord_channel_id=chosen[0],
        discord_channel_name=chosen[1],
        allow_pings=bool(allow_pings),
    )
    logger.info(f"Updated the Discord channel '{current.name}' for scripts: '{name}' ({chosen[0]}).")
    return _list_response(
        request, app_state, templates, f"Renamed to '{name}'." if name != current.name else f"'{name}' saved."
    )


@router.post("/{name}/delete", name="delete_discord_channel")
async def delete_discord_channel(
    request: Request,
    name: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """Delete a channel. Scripts that post to it get 'unknown_channel'."""
    try:
        app_state.database.remove_discord_script_channel(name)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=f"The Discord channel '{name}' doesn't exist anymore.") from e
    logger.info(f"Deleted the Discord channel '{name}' for scripts.")
    return _list_response(request, app_state, templates, f"'{name}' deleted.")
