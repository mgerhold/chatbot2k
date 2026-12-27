"""The LIVE badge in the app bar (#96, see `chatbot2k.live_badge`): public, like the badge itself."""

from typing import Annotated
from typing import Final

from fastapi import Depends
from fastapi import Request
from fastapi.routing import APIRouter
from starlette.responses import Response
from starlette.responses import StreamingResponse
from starlette.templating import Jinja2Templates

from chatbot2k.app_state import AppState
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_templates
from chatbot2k.live_badge import live_badge
from chatbot2k.utils.server_sent_events import change_events

router: Final = APIRouter()


@router.get("/stream/events", name="live_badge_events")
async def live_badge_events(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> StreamingResponse:
    """Server-sent events: "changed" whenever the broadcaster's stream starts or ends."""
    return change_events(request, app_state, [app_state.chat_activity.stream_changes])


@router.get("/stream/badge", name="live_badge")
async def live_badge_partial(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """The badge alone (empty while the stream is offline): reloaded whenever `live_badge_events` says so."""
    badge: Final = live_badge(app_state.database, channel=app_state.config.twitch_channel)
    response: Final = templates.TemplateResponse(
        request=request,
        name="partials/live_badge.html",
        context={"live_badge": None if badge is None else badge.model_dump()},
    )
    response.headers["Cache-Control"] = "no-store"
    return response
