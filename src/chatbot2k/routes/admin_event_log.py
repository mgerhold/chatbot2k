"""Admin page "Event Log" (#339): the latest Twitch events of the channel (follows, subs, cheers, raids, ...), filtered
by kind, updated live, with what the event scripts did with them (#340). Each event can be replayed (#343): its scripts
run again, with real effects, after the broadcaster confirmed it. The runs of a replay are listed after the first ones,
marked with the time of the replay (#418).

Included in the admin router, so only the broadcaster can open it. The events are recorded by `chatbot2k.event_log`.
"""

from datetime import UTC
from datetime import datetime
from typing import Annotated
from typing import Final
from typing import Optional

from babel.dates import format_datetime
from fastapi import APIRouter
from fastapi import Depends
from fastapi import Form
from fastapi import HTTPException
from starlette.requests import Request
from starlette.responses import RedirectResponse
from starlette.responses import Response
from starlette.responses import StreamingResponse
from starlette.templating import Jinja2Templates

from chatbot2k.app_state import AppState
from chatbot2k.builtins import get_timezone_and_locale
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_templates
from chatbot2k.event_log import EVENT_RETENTION_DAYS
from chatbot2k.event_log import LOG_KIND_LABELS
from chatbot2k.event_log import describe
from chatbot2k.event_log import is_replayable
from chatbot2k.event_log import kind_label
from chatbot2k.event_scripts import EventScriptHandler
from chatbot2k.event_scripts import ReplayError
from chatbot2k.event_scripts import active_event_scripts
from chatbot2k.types.template_contexts import AdminDashboardActivePage
from chatbot2k.types.template_contexts import AdminEventLogContext
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.template_contexts import EventReplayCard
from chatbot2k.types.template_contexts import EventScriptRunCard
from chatbot2k.types.template_contexts import TwitchEventCard
from chatbot2k.utils.htmx import HX_RESWAP_HEADER
from chatbot2k.utils.htmx import Toast
from chatbot2k.utils.htmx import ToastKind
from chatbot2k.utils.htmx import close_dialogs
from chatbot2k.utils.htmx import htmx_error_response
from chatbot2k.utils.htmx import is_htmx_request
from chatbot2k.utils.htmx import trigger_toast
from chatbot2k.utils.server_sent_events import change_events

router: Final = APIRouter(prefix="/event-log")

# How many of the latest events the page shows.
RECENT_EVENTS: Final = 50
# Why replays (and test runs on stream) aren't possible without the bot's main loop.
BOT_NOT_RUNNING: Final = "The bot isn't running, so the event scripts can't run. Try again in a moment."


def get_event_script_handler(app_state: Annotated[AppState, Depends(get_app_state)]) -> Optional[EventScriptHandler]:
    """The handler that runs the event scripts (`None` until the bot's main loop has started)."""
    return app_state.event_script_handler


def _kind_filter(kind: str) -> Optional[str]:
    """The kind to show: `None` (all) unless it is a known kind."""
    return kind if kind in LOG_KIND_LABELS else None


def event_cards(app_state: AppState, *, kind: Optional[str], limit: int = RECENT_EVENTS) -> list[TwitchEventCard]:
    """The latest events (of the kind, if given), the newest first."""
    timezone, locale = get_timezone_and_locale(app_state)

    def local(moment: datetime) -> tuple[str, str]:
        """The moment formatted for the broadcaster's locale and time zone, and as ISO 8601."""
        moment = moment.replace(tzinfo=moment.tzinfo or UTC)
        return format_datetime(moment.astimezone(timezone), format="medium", locale=locale), moment.isoformat()

    records: Final = app_state.database.get_recent_twitch_events(limit=limit, kind=kind)
    # Per event: the runs when it came in, and the runs of each replay (by the time of the replay).
    runs: Final[dict[str, list[EventScriptRunCard]]] = {}
    replays: Final[dict[str, dict[datetime, list[EventScriptRunCard]]]] = {}
    for run in app_state.database.get_event_script_runs(record.message_id for record in records):
        card = EventScriptRunCard(
            script_name=run.script_name,
            is_running=run.finished_at is None,
            output=run.output,
            error=run.error,
            error_line=run.error_line,
            warnings=run.warnings.splitlines() if run.warnings else [],
        )
        if run.replayed_at is None:
            runs.setdefault(run.message_id, []).append(card)
        else:
            replays.setdefault(run.message_id, {}).setdefault(run.replayed_at, []).append(card)
    cards: Final[list[TwitchEventCard]] = []
    for record in records:
        occurred_at, occurred_at_iso = local(record.occurred_at)
        replay_cards: list[EventReplayCard] = []
        for replayed_at, replay_runs in sorted(replays.get(record.message_id, {}).items()):
            formatted, iso = local(replayed_at)
            replay_cards.append(EventReplayCard(replayed_at=formatted, replayed_at_iso=iso, runs=replay_runs))
        cards.append(
            TwitchEventCard(
                message_id=record.message_id,
                kind=record.kind,
                kind_label=kind_label(record.kind),
                description=describe(record),
                message=record.user_message or None,
                occurred_at=occurred_at,
                occurred_at_iso=occurred_at_iso,
                outcome=record.outcome,
                runs=runs.get(record.message_id, []),
                replays=replay_cards,
                is_replayable=is_replayable(record.kind),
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
        kinds=[(str(value), label) for value, label in LOG_KIND_LABELS.items()],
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


@router.get("/replay", name="admin_event_log_replay_dialog")
async def admin_event_log_replay_dialog(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    message_id: str,
) -> Response:
    """The content of the confirmation dialog for replaying an event: what happened, and which scripts would run."""
    record: Final = app_state.database.get_twitch_event(message_id)
    if record is None:
        raise HTTPException(status_code=404, detail="The event isn't in the Event Log anymore.")
    if not is_replayable(record.kind):
        raise HTTPException(status_code=409, detail="This kind of event can't be replayed.")
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/event_replay_dialog.html",
        context={
            "message_id": record.message_id,
            "description": describe(record),
            "kind_label": kind_label(record.kind),
            "script_names": [
                event_script.script.name for event_script in active_event_scripts(app_state.database, record.kind)
            ],
        },
    )


@router.post("/replay", name="admin_event_log_replay")
async def admin_event_log_replay(
    request: Request,
    handler: Annotated[Optional[EventScriptHandler], Depends(get_event_script_handler)],
    message_id: Annotated[str, Form()] = "",
) -> Response:
    """Runs the event's scripts again, with real effects (#343). The runs show up in the list like the first ones."""
    if handler is None:
        return _replay_failed(request, BOT_NOT_RUNNING, status_code=503)
    try:
        started: Final = handler.replay(message_id)
    except ReplayError as e:
        return _replay_failed(request, str(e), status_code=409)
    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("admin_event_log"), status_code=303)
    response: Final = Response(status_code=200, headers={HX_RESWAP_HEADER: "none"})
    close_dialogs(response)
    return trigger_toast(
        response,
        Toast(kind=ToastKind.SUCCESS, message="Replaying the event: its scripts are running.")
        if started
        else Toast(kind=ToastKind.INFO, message="No event script reacts to this kind of event."),
    )


def _replay_failed(request: Request, message: str, *, status_code: int) -> Response:
    if not is_htmx_request(request):
        raise HTTPException(status_code=status_code, detail=message)
    return htmx_error_response(message, status_code=status_code)
