"""The public reference page: commands, dictionary, constants, scripts and the soundboard.

Which commands it lists (#505, decision 15): commands without a restriction to everyone, also without a login;
role-limited ones (built-in, script and soundboard commands alike) only to logged-in visitors who have the role, and
broadcaster-only ones only to the broadcaster (`chatbot2k.roles.web.permits_visitor`).
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import Annotated
from typing import Final
from typing import Optional
from typing import final
from uuid import uuid4

import httpx
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from fastapi.routing import APIRouter
from pydantic import BaseModel
from starlette.responses import RedirectResponse
from starlette.responses import Response
from starlette.responses import StreamingResponse
from starlette.templating import Jinja2Templates

from chatbot2k.app_state import AppState
from chatbot2k.builtins import get_timezone_and_locale
from chatbot2k.command_handlers.clip_handler import ClipHandler
from chatbot2k.command_handlers.command_handler import CommandHandler
from chatbot2k.command_handlers.script_command_handler import ScriptCommandHandler
from chatbot2k.command_handlers.v3_script_command_handler import V3ScriptCommandHandler
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_templates
from chatbot2k.dependencies import get_web_access
from chatbot2k.roles.audiences import Audience
from chatbot2k.roles.audiences import AudienceKind
from chatbot2k.roles.audiences import BuiltinRole
from chatbot2k.roles.web import WebAccess
from chatbot2k.roles.web import permits_visitor
from chatbot2k.types.template_contexts import Command
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.template_contexts import Constant
from chatbot2k.types.template_contexts import DictionaryEntry
from chatbot2k.types.template_contexts import MainPageContext
from chatbot2k.types.template_contexts import MainPageSection
from chatbot2k.types.template_contexts import ScriptCommandData
from chatbot2k.types.template_contexts import SortOrder
from chatbot2k.types.template_contexts import SoundboardCommand
from chatbot2k.types.template_contexts import SoundboardSortBy
from chatbot2k.types.user_info import UserInfo
from chatbot2k.utils.htmx import Toast
from chatbot2k.utils.htmx import ToastKind
from chatbot2k.utils.htmx import is_htmx_request
from chatbot2k.utils.htmx import trigger_toast
from chatbot2k.utils.markdown import markdown_to_sanitized_html
from chatbot2k.utils.soundboard import format_upload_date
from chatbot2k.utils.soundboard import get_clip_media
from chatbot2k.utils.soundboard import get_soundboard_clip_uploaded_at
from chatbot2k.utils.soundboard import sort_order_to_reverse
from chatbot2k.utils.sse import sse_encode

router: Final = APIRouter()

logger: Final = logging.getLogger(__name__)


def _is_moderators(app_state: AppState, audience: Audience) -> bool:
    return audience.kind is AudienceKind.ROLE and audience.role_id == app_state.roles.role_id(BuiltinRole.MODERATORS)


def _permission_label(app_state: AppState, audience: Audience) -> str:
    """The permission badge of a command: "User" (no restriction), "Moderator" (the Moderators role),
    "Administrator" (the broadcaster) or the name of another role."""
    match audience.kind:
        case AudienceKind.NONE:
            return "User"
        case AudienceKind.BROADCASTER:
            return "Administrator"
        case AudienceKind.ROLE:
            if _is_moderators(app_state, audience) or audience.role_id is None:
                return "Moderator"
            return app_state.roles.role_name(audience.role_id) or "Moderator"


async def _is_listed(app_state: AppState, access: WebAccess, audience: Audience) -> bool:
    """Whether the visitor sees a command (decision 15); commands without a restriction need no role check."""
    return audience.is_unrestricted or await permits_visitor(app_state.roles, access, audience)


def _looks_like_url(text: str) -> bool:
    return text.startswith(("http://", "https://"))


async def _fetch_script_source(
    url: str,
    app_state: AppState,
    *,
    force_refresh: bool = False,
) -> Optional[str]:
    """
    Returns the source code from the given URL from the database. If the database
    does not contain the source code, fetches it via HTTP.
    """
    if not force_refresh:
        cached_source_code: Final = app_state.database.get_cached_source_code(url=url)
        if cached_source_code is not None:
            return cached_source_code
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response: Final = await client.get(url)
            response.raise_for_status()
            app_state.database.add_or_update_cached_source_code(url=url, source_code=response.text)
            return response.text
    except Exception as e:
        logger.error(f"Failed to fetch script source from URL '{url}': {e}")
        return None


async def _commands(app_state: AppState, access: WebAccess) -> list[Command]:
    """The commands besides scripts and soundboard clips that the visitor may use."""
    commands: Final[list[Command]] = []
    for handler in app_state.command_handlers:
        if isinstance(handler, ClipHandler) or _script_audience(handler) is not None:
            continue
        if not await _is_listed(app_state, access, handler.audience):
            continue
        commands.append(
            Command(
                aliases=handler.usages,
                description=markdown_to_sanitized_html(handler.description),
                required_permission_level=_permission_label(app_state, handler.audience),
            )
        )
    return sorted(commands, key=lambda x: x.aliases[0])


def _permission_badge(app_state: AppState, audience: Audience) -> Optional[str]:
    """The badge of a script command that not everyone may run."""
    match audience.kind:
        case AudienceKind.NONE:
            return None
        case AudienceKind.BROADCASTER:
            return "Broadcaster"
        case AudienceKind.ROLE:
            if _is_moderators(app_state, audience) or audience.role_id is None:
                return "Mods"
            return app_state.roles.role_name(audience.role_id) or "Mods"


def _script_audience(handler: CommandHandler) -> Optional[Audience]:
    """Who may run a script command (its script's permission); `None` for other commands."""
    if isinstance(handler, ScriptCommandHandler):
        return handler.audience
    if isinstance(handler, V3ScriptCommandHandler):
        return handler.listed_audience  # The run checks it, so the handler admits everyone.
    return None


async def _script_command_data(
    app_state: AppState,
    handler: ScriptCommandHandler | V3ScriptCommandHandler,
    audience: Audience,
) -> Optional[ScriptCommandData]:
    """The script behind a script command, with its source code (fetched from its URL unless cached) if its code is
    public."""
    script: Final = app_state.database.get_script(handler.script_name)
    if script is None:
        logger.error(f"Script command handler '{handler.name}' has no associated script in the database.")
        return None
    is_url: Final = _looks_like_url(script.source_code)
    source_code: Optional[str] = None
    if script.is_code_public:
        source_code = await _fetch_script_source(script.source_code, app_state) if is_url else script.source_code
    return ScriptCommandData(
        command=handler.name,
        aliases=handler.usages,
        source_code=source_code,
        source_code_url=script.source_code if is_url and script.is_code_public else None,
        is_code_public=script.is_code_public,
        permission_badge=_permission_badge(app_state, audience),
    )


async def _script_commands(app_state: AppState, access: WebAccess) -> list[ScriptCommandData]:
    """The script commands the visitor may run."""
    script_commands: Final[list[ScriptCommandData]] = []
    for handler in app_state.command_handlers:
        audience = _script_audience(handler)
        if (
            isinstance(handler, ScriptCommandHandler | V3ScriptCommandHandler)
            and audience is not None
            and await _is_listed(app_state, access, audience)
        ):
            data = await _script_command_data(app_state, handler, audience)
            if data is not None:
                script_commands.append(data)
    return sorted(script_commands, key=lambda x: x.aliases[0])


def _constants(app_state: AppState) -> list[Constant]:
    return sorted(
        (Constant(name=constant.name, text=constant.text) for constant in app_state.database.get_constants()),
        key=lambda x: x.name,
    )


def _dictionary_entries(app_state: AppState) -> list[DictionaryEntry]:
    return sorted(
        (
            DictionaryEntry(word=word, explanation=markdown_to_sanitized_html(explanation))
            for word, explanation in app_state.dictionary.as_dict().items()
        ),
        key=lambda x: x.word.lower(),
    )


async def _soundboard_commands(
    app_state: AppState, access: WebAccess, sort_by: SoundboardSortBy, order: SortOrder
) -> list[SoundboardCommand]:
    timezone, locale = get_timezone_and_locale(app_state)
    unsorted_soundboard_commands: Final[list[SoundboardCommand]] = []
    for handler in app_state.command_handlers:
        if not isinstance(handler, ClipHandler) or not await _is_listed(app_state, access, handler.audience):
            continue
        filename = Path(handler.clip_url).name
        uploaded_at = get_soundboard_clip_uploaded_at(filename)
        clip_media = get_clip_media(filename)
        unsorted_soundboard_commands.append(
            SoundboardCommand(
                command=handler.name,
                aliases=handler.usages,
                clip_url=handler.clip_url,
                uploader_twitch_login=handler.uploader_twitch_login,
                uploader_twitch_display_name=handler.uploader_twitch_display_name,
                volume=handler.volume,
                uploaded_at=uploaded_at,
                uploaded_at_display=format_upload_date(uploaded_at, timezone, locale),
                media=clip_media.media,
                format=clip_media.format,
                playable=clip_media.playable,
            )
        )

    reverse: Final = sort_order_to_reverse(order)
    match sort_by:
        case SoundboardSortBy.NAME:
            return sorted(unsorted_soundboard_commands, key=lambda cmd: cmd.aliases[0].lower(), reverse=reverse)
        case SoundboardSortBy.DATE:
            return sorted(
                unsorted_soundboard_commands,
                key=lambda cmd: cmd.uploaded_at or datetime.min.replace(tzinfo=UTC),
                reverse=reverse,
            )


@router.get("/", name="main_page")
async def show_main_page(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    access: Annotated[WebAccess, Depends(get_web_access)],
    section: MainPageSection = MainPageSection.COMMANDS,
    sort_by: SoundboardSortBy = SoundboardSortBy.NAME,
    order: SortOrder = SortOrder.ASC,
) -> Response:
    """The public reference page. Each section is its own page (`?section=`); only the shown one is loaded."""
    context: Final = MainPageContext(
        **common_context.model_dump(),
        commands=await _commands(app_state, access) if section == MainPageSection.COMMANDS else [],
        dictionary_entries=_dictionary_entries(app_state) if section == MainPageSection.DICTIONARY else [],
        constants=_constants(app_state) if section == MainPageSection.CONSTANTS else [],
        script_commands=(await _script_commands(app_state, access) if section == MainPageSection.SCRIPTS else []),
        soundboard_commands=(
            await _soundboard_commands(app_state, access, sort_by, order)
            if section == MainPageSection.SOUNDBOARD
            else []
        ),
        active_section=section,
        sort_by=sort_by,
        order=order,
        is_soundboard_enabled=app_state.is_soundboard_enabled,
    )

    return templates.TemplateResponse(
        request=request,
        name="commands.html",
        context=context.model_dump(),
    )


@final
class _SoundboardCommandsResponseItem(BaseModel):
    command: str
    clip_url: str
    uploader_twitch_display_name: Optional[str]


@final
class _SoundboardCommandResponse(BaseModel):
    commands: list[_SoundboardCommandsResponseItem]


@router.get("/soundboard")
async def fetch_soundboard_commands_as_json(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> _SoundboardCommandResponse:
    root_url = str(request.url_for("main_page"))
    while root_url.endswith("/"):
        root_url = root_url[:-1]

    return _SoundboardCommandResponse(
        commands=[
            _SoundboardCommandsResponseItem(
                command=handler.usages[0],
                clip_url=f"{root_url}/{handler.clip_url.removeprefix('/')}",
                uploader_twitch_display_name=handler.uploader_twitch_display_name,
            )
            for handler in app_state.command_handlers
            if isinstance(handler, ClipHandler)
        ]
    )


_SOUNDBOARD_STATE_SSE_KEEP_ALIVE_INTERVAL = 1.0


@router.get("/soundboard/events", name="soundboard_events")
async def soundboard_events(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> StreamingResponse:
    """
    Public server-sent events stream notifying connected clients whenever the soundboard is
    enabled or disabled, whether that happened via the admin web interface or a chat command.
    Whether the soundboard is enabled isn't sensitive information, so this stream is public;
    only actually changing it (the admin POST route) requires broadcaster permissions.
    """

    async def _generate() -> AsyncIterator[bytes]:
        uuid: Final = uuid4()
        logger.info(f"Client connected to `/soundboard/events` with UUID {uuid}")
        app_state.soundboard_state_event_queues[uuid] = asyncio.Queue()
        try:
            while True:
                if app_state.is_shutting_down.is_set() or await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(
                        app_state.soundboard_state_event_queues[uuid].get(),
                        timeout=_SOUNDBOARD_STATE_SSE_KEEP_ALIVE_INTERVAL,
                    )
                except TimeoutError:
                    # No state change--we send a comment message as keep-alive and continue waiting.
                    yield b": keep-alive\r\n\r\n"
                    continue
                yield sse_encode(event).encode("utf-8")
        except asyncio.CancelledError:
            # Client went away, stop sending events.
            pass
        finally:
            logger.info(f"Client disconnected from `/soundboard/events` with UUID {uuid}")
            del app_state.soundboard_state_event_queues[uuid]

    headers: Final = {
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",  # If behind nginx, prevents buffering.
    }
    return StreamingResponse(_generate(), media_type="text/event-stream", headers=headers)


@router.post("/api/refresh-source-code/{script_name:path}", name="refresh_source_code")
async def refresh_script_source_code(
    request: Request,
    script_name: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    _: Annotated[UserInfo, Depends(get_broadcaster_user)],  # Require broadcaster permissions.
) -> Response:
    """Fetches a script's source code from its URL again. With htmx, the answer is the script's card: with the new
    source, or with the saved source and an error. Without htmx, redirects to the Scripts section."""
    normalized_name: Final = script_name.removeprefix("!").lower()
    handler: Final = next(
        (command for command in app_state.command_handlers if command.name.lower() == normalized_name),
        None,
    )
    if not isinstance(handler, ScriptCommandHandler):
        raise HTTPException(status_code=404, detail=f"Script command '{script_name}' not found.")
    script: Final = app_state.database.get_script(handler.script_name)
    if script is None:
        raise HTTPException(
            status_code=404,
            detail=f"Script command '{script_name}' has no associated script in the database.",
        )
    if not _looks_like_url(script.source_code):
        raise HTTPException(
            status_code=400,
            detail=f"Script command '{script_name}' does not have a URL source code.",
        )
    fetched_source: Final = await _fetch_script_source(
        url=script.source_code,
        app_state=app_state,
        force_refresh=True,
    )

    if not is_htmx_request(request):
        if fetched_source is None:
            raise HTTPException(
                status_code=500,
                detail=f"Failed to fetch source code for script command '{script_name}'.",
            )
        return RedirectResponse(f"{request.url_for('main_page')}?section=scripts", status_code=303)

    script_data: Final = await _script_command_data(app_state, handler, handler.audience)
    response: Final = templates.TemplateResponse(
        request=request,
        name="partials/script_card.html",
        context={
            **common_context.model_dump(),
            "script": script_data.model_dump() if script_data is not None else None,
            "refresh_failed": fetched_source is None,
        },
    )
    if fetched_source is not None:
        trigger_toast(response, Toast(kind=ToastKind.SUCCESS, message=f"!{handler.name} refreshed."))
    return response
