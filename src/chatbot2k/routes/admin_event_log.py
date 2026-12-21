"""Admin page "Event Log" (#339): the latest Twitch events of the channel (follows, subs, cheers, raids, ...), filtered
by kind, updated live, with what the event scripts did with them (#340).

Included in the admin router, so only the broadcaster can open it. The events are recorded by `chatbot2k.event_log`.
"""

from datetime import UTC
from typing import Annotated
from typing import Final
from typing import Optional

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
from chatbot2k.event_log import EVENT_RETENTION_DAYS
from chatbot2k.event_log import KIND_LABELS
from chatbot2k.event_log import describe
from chatbot2k.event_log import kind_label
from chatbot2k.types.template_contexts import AdminDashboardActivePage
from chatbot2k.types.template_contexts import AdminEventLogContext
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.template_contexts import EventScriptRunCard
from chatbot2k.types.template_contexts import TwitchEventCard
from chatbot2k.utils.server_sent_events import change_events

router: Final = APIRouter(prefix="/event-log")

# How many of the latest events the page shows.
RECENT_EVENTS: Final = 50


def _kind_filter(kind: str) -> Optional[str]:
    """The kind to show: `None` (all) unless it is a known kind."""
    return kind if kind in KIND_LABELS else None


def event_cards(app_state: AppState, *, kind: Optional[str], limit: int = RECENT_EVENTS) -> list[TwitchEventCard]:
    """The latest events (of the kind, if given), the newest first."""
    timezone, locale = get_timezone_and_locale(app_state)
    records: Final = app_state.database.get_recent_twitch_events(limit=limit, kind=kind)
    runs: Final[dict[str, list[EventScriptRunCard]]] = {}
    for run in app_state.database.get_event_script_runs(record.message_id for record in records):
        runs.setdefault(run.message_id, []).append(
            EventScriptRunCard(
                script_name=run.script_name,
                is_running=run.finished_at is None,
                output=run.output,
                error=run.error,
                error_line=run.error_line,
            )
        )
    cards: Final[list[TwitchEventCard]] = []
    for record in records:
        occurred_at = record.occurred_at.replace(tzinfo=record.occurred_at.tzinfo or UTC)
        cards.append(
            TwitchEventCard(
                message_id=record.message_id,
                kind=record.kind,
                kind_label=kind_label(record.kind),
                description=describe(record),
                message=record.user_message or None,
                occurred_at=format_datetime(occurred_at.astimezone(timezone), format="medium", locale=locale),
                occurred_at_iso=occurred_at.isoformat(),
                outcome=record.outcome,
                runs=runs.get(record.message_id, []),
            )
        )
    return cards


@router.get("", name="admin_event_log")
async def admin_event_log(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    kind: str = "",
) -> Response:
    kind_filter: Final = _kind_filter(kind)
    context: Final = AdminEventLogContext(
        **common_context.model_dump(),
        active_page=AdminDashboardActivePage.EVENT_LOG,
        kind_filter=kind_filter,
        kinds=[(value.value, label) for value, label in KIND_LABELS.items()],
        events=event_cards(app_state, kind=kind_filter),
        retention_days=EVENT_RETENTION_DAYS,
    )
    return templates.TemplateResponse(request=request, name="admin/event_log.html", context=context.model_dump())


@router.get("/events", name="admin_event_log_events")
async def admin_event_log_events(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    kind: str = "",
) -> Response:
    """The list alone (for the filter, and reloaded whenever `admin_event_log_changes` says so)."""
    kind_filter: Final = _kind_filter(kind)
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/event_list.html",
        context={
            "events": [card.model_dump() for card in event_cards(app_state, kind=kind_filter)],
            "kind_filter": kind_filter,
        },
    )


@router.get("/changes", name="admin_event_log_changes")
async def admin_event_log_changes(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> StreamingResponse:
    """Server-sent events: "changed" whenever an event is recorded or deleted."""
    return change_events(request, app_state, [app_state.twitch_event_changes])
