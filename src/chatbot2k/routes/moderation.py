"""The moderator area (#320): the dashboard with the live controls, the redemptions and who did what; the pending clips
(see `chatbot2k.routes.admin.moderator_router`); the TTS queue (see `chatbot2k.routes.moderation_tts`); the lanes
(see `chatbot2k.routes.moderation_lanes`); and the quotes (see `chatbot2k.routes.moderation_quotes`).

Each page and action needs its named permission (#505, `chatbot2k.roles.permissions`): the dashboard
`moderation.dashboard`, the redemptions `redemptions.view`, the clips `clips.review`, the TTS queue `tts.control`, the
lanes `lanes.control`, the quotes `quotes.review`, the soundboard switch `soundboard.toggle_web` and the session resets
`sessions.reset`. By default the Moderators role holds them; the broadcaster always does. Discord-only logins can hold
them through the roles' rules (decision 16).
"""

import logging
from datetime import UTC
from typing import Annotated
from typing import Final

from babel.dates import format_datetime
from fastapi import APIRouter
from fastapi import Depends
from starlette.requests import Request
from starlette.responses import Response
from starlette.responses import StreamingResponse
from starlette.templating import Jinja2Templates

from chatbot2k.app_state import AppState
from chatbot2k.builtins import get_timezone_and_locale
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_templates
from chatbot2k.dependencies import require
from chatbot2k.moderator_activity import MODERATOR_ACTIVITY_RETENTION_DAYS
from chatbot2k.roles.permissions import Permission
from chatbot2k.routes import admin
from chatbot2k.routes import moderation_lanes
from chatbot2k.routes import moderation_quotes
from chatbot2k.routes import moderation_tts
from chatbot2k.routes.admin_reward_scripts import held_texts_count
from chatbot2k.routes.admin_reward_scripts import redemption_cards
from chatbot2k.tts.state import is_tts_enabled
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.template_contexts import ModerationActivePage
from chatbot2k.types.template_contexts import ModerationDashboardContext
from chatbot2k.types.template_contexts import ModeratorActivityEntry
from chatbot2k.utils.server_sent_events import change_events

logger: Final = logging.getLogger(__name__)

router: Final = APIRouter(prefix="/moderation")

# How many of the latest redemptions and activities the dashboard shows.
_RECENT_REDEMPTIONS: Final = 10
_RECENT_ACTIVITIES: Final = 20


def _activity_entries(app_state: AppState) -> list[ModeratorActivityEntry]:
    timezone, locale = get_timezone_and_locale(app_state)
    entries: Final[list[ModeratorActivityEntry]] = []
    for activity in app_state.database.get_recent_moderator_activities(limit=_RECENT_ACTIVITIES):
        happened_at = activity.happened_at.replace(tzinfo=activity.happened_at.tzinfo or UTC)
        entries.append(
            ModeratorActivityEntry(
                moderator_name=activity.moderator_name,
                source=activity.source,
                description=activity.description,
                happened_at=format_datetime(happened_at.astimezone(timezone), format="short", locale=locale),
                happened_at_iso=happened_at.isoformat(),
            )
        )
    return entries


@router.get("/", name="moderation_dashboard", dependencies=[Depends(require(Permission.MODERATION_DASHBOARD))])
async def moderation_dashboard(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    """The moderators' landing page: live controls, clips to review, held texts, recent redemptions, who did what."""
    context: Final = ModerationDashboardContext(
        **common_context.model_dump(),
        active_page=ModerationActivePage.DASHBOARD,
        held_texts_count=held_texts_count(app_state),
        is_soundboard_enabled=app_state.is_soundboard_enabled,
        is_tts_enabled=is_tts_enabled(app_state.database),
        redemptions=redemption_cards(app_state, limit=_RECENT_REDEMPTIONS),
        activities=_activity_entries(app_state),
        activity_retention_days=MODERATOR_ACTIVITY_RETENTION_DAYS,
    )
    return templates.TemplateResponse(request=request, name="moderation/dashboard.html", context=context.model_dump())


@router.get(
    "/redemptions/events", name="redemption_events", dependencies=[Depends(require(Permission.REDEMPTIONS_VIEW))]
)
async def redemption_events(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> StreamingResponse:
    """Server-sent events: "changed" whenever a redemption is recorded or changes (#319). Also for the broadcaster's
    Scripts page (rewards)."""
    return change_events(request, app_state, [app_state.redemption_changes])


@router.get("/redemptions", name="moderation_redemptions", dependencies=[Depends(require(Permission.REDEMPTIONS_VIEW))])
async def moderation_redemptions(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """The dashboard's list of recent redemptions alone: reloaded whenever `redemption_events` says so."""
    return templates.TemplateResponse(
        request=request,
        name="partials/redemption_list.html",
        context={
            "redemptions": [card.model_dump() for card in redemption_cards(app_state, limit=_RECENT_REDEMPTIONS)],
            "show_errors": False,
            "reviews_path": request.app.url_path_for("moderation_tts"),
        },
    )


router.include_router(admin.moderator_router)

# The TTS queue (#322), with the decisions about held texts (#303).
router.include_router(moderation_tts.router)


# The Lanes page (#342), in the moderator area like the TTS queue.
router.include_router(moderation_lanes.router)


# The Quotes page (#282).
router.include_router(moderation_quotes.router)
