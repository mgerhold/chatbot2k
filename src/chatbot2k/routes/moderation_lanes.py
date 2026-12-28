"""The Lanes page (#342): what runs and what waits in the lanes of the scripts, live, and clearing a lane. The
broadcaster also changes the limits of the lanes here; moderators see them.

The page is in the moderator area (`router`, included in `chatbot2k.routes.moderation.router`, open to the channel's
moderators and the broadcaster) and in the broadcaster's admin workspace (`admin_router`, included in
`chatbot2k.routes.admin.router`, #495); its content and forms use the moderator routes in both. The page has
two parts: the live part (the lanes with their runs and the recently dropped runs), reloaded whenever the lanes change,
and the limits, which only change when they are saved (so a reload doesn't throw away what the broadcaster types).
"""

from collections import defaultdict
from datetime import datetime
from typing import Annotated
from typing import Final

from babel.dates import format_time
from fastapi import APIRouter
from fastapi import Depends
from fastapi import Form
from fastapi import HTTPException
from starlette.requests import Request
from starlette.responses import Response
from starlette.responses import StreamingResponse
from starlette.templating import Jinja2Templates

from chatbot2k.app_state import AppState
from chatbot2k.builtins import get_timezone_and_locale
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_templates
from chatbot2k.dependencies import require
from chatbot2k.lanes import DEFAULT_LANE_LIMITS
from chatbot2k.lanes import LaneLimits
from chatbot2k.lanes import LaneRunView
from chatbot2k.lanes import RunSettings
from chatbot2k.lanes import is_lane_name
from chatbot2k.lanes import known_lanes
from chatbot2k.lanes import lane_limits_of
from chatbot2k.lanes import validate_lane_limits
from chatbot2k.moderator_activity import Moderator
from chatbot2k.moderator_activity import record_moderator_activity
from chatbot2k.roles.permissions import Permission
from chatbot2k.routes.admin_reward_scripts import held_texts_count
from chatbot2k.routes.workspace_pages import ADMIN_LAYOUT
from chatbot2k.routes.workspace_pages import MODERATION_LAYOUT
from chatbot2k.routes.workspace_pages import redirect_back
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.template_contexts import DroppedRunCard
from chatbot2k.types.template_contexts import LaneCard
from chatbot2k.types.template_contexts import LaneLimitsForm
from chatbot2k.types.template_contexts import LaneRunCard
from chatbot2k.types.template_contexts import LanesView
from chatbot2k.types.template_contexts import ModerationActivePage
from chatbot2k.types.template_contexts import ModerationLanesContext
from chatbot2k.types.user_info import Viewer
from chatbot2k.utils.htmx import Toast
from chatbot2k.utils.htmx import ToastKind
from chatbot2k.utils.htmx import is_htmx_request
from chatbot2k.utils.htmx import trigger_toast
from chatbot2k.utils.server_sent_events import change_events

router: Final = APIRouter(dependencies=[Depends(require(Permission.LANES_CONTROL))])
# The broadcaster's page (#495): its router checks the permission.
admin_router: Final = APIRouter()

type _Text = Annotated[str, Form()]


def _lane_names(app_state: AppState) -> list[str]:
    """The lanes the scripts use, and those in which something runs or waits (e.g. after a script left its lane)."""
    return sorted({*known_lanes(app_state.database), *app_state.lanes.active_lanes()})


def _time(app_state: AppState, at: datetime) -> str:
    timezone, locale = get_timezone_and_locale(app_state)
    return format_time(at.astimezone(timezone), format="medium", locale=locale)


def _run_card(app_state: AppState, run: LaneRunView) -> LaneRunCard:
    return LaneRunCard(
        id=str(run.id),
        script_name=run.origin.script_name,
        trigger=run.origin.trigger,
        user=run.origin.user,
        time=_time(app_state, run.started_at or run.queued_at),
    )


def _lanes_view(app_state: AppState) -> LanesView:
    scripts_by_lane: Final[defaultdict[str, list[tuple[str, str]]]] = defaultdict(list)
    for script in app_state.database.get_scripts():
        settings = RunSettings.of(script.run_mode, script.lane)
        if settings.lane is not None:
            scripts_by_lane[settings.lane].append((script.name, settings.mode.label))
    cards: Final[list[LaneCard]] = []
    for name in _lane_names(app_state):
        view = app_state.lanes.view(name)
        limits = lane_limits_of(app_state.database, name)
        cards.append(
            LaneCard(
                name=name,
                running=None if view.running is None else _run_card(app_state, view.running),
                waiting=[_run_card(app_state, run) for run in view.waiting],
                max_waiting_runs=limits.max_waiting_runs,
                max_age_seconds=int(limits.max_age_seconds),
                scripts=scripts_by_lane.get(name, []),
            )
        )
    return LanesView(
        lanes=cards,
        recent_drops=[
            DroppedRunCard(
                script_name=dropped.origin.script_name,
                trigger=dropped.origin.trigger,
                user=dropped.origin.user,
                message=dropped.message,
                time=_time(app_state, dropped.at),
            )
            for dropped in app_state.lanes.recent_drops()
        ],
    )


def _limits_form(name: str, limits: LaneLimits, *, is_default: bool) -> LaneLimitsForm:
    return LaneLimitsForm(
        name=name,
        max_waiting_runs=str(limits.max_waiting_runs),
        max_age_seconds=str(int(limits.max_age_seconds)),
        is_default=is_default,
    )


def _limits_forms(app_state: AppState) -> list[LaneLimitsForm]:
    changed: Final = {limits.name for limits in app_state.database.get_all_lane_limits()}
    return [
        _limits_form(name, lane_limits_of(app_state.database, name), is_default=name not in changed)
        for name in _lane_names(app_state)
    ]


def _content_response(request: Request, templates: Jinja2Templates, app_state: AppState) -> Response:
    return templates.TemplateResponse(
        request=request,
        name="moderation/partials/lanes.html",
        context={"lanes": _lanes_view(app_state).model_dump()},
    )


def _page(
    request: Request,
    app_state: AppState,
    templates: Jinja2Templates,
    common_context: CommonContext,
    *,
    for_moderators: bool,
) -> Response:
    context: Final = ModerationLanesContext(
        **common_context.model_dump(),
        active_page=ModerationActivePage.LANES,
        held_texts_count=held_texts_count(app_state),
        lanes=_lanes_view(app_state),
        limits=_limits_forms(app_state),
        default_max_waiting_runs=DEFAULT_LANE_LIMITS.max_waiting_runs,
        default_max_age_seconds=int(DEFAULT_LANE_LIMITS.max_age_seconds),
        layout=MODERATION_LAYOUT if for_moderators else ADMIN_LAYOUT,
        eyebrow="Moderators / Scripts" if for_moderators else "Broadcaster / Live",
    )
    return templates.TemplateResponse(request=request, name="moderation/lanes.html", context=context.model_dump())


def _back_to_the_page(request: Request) -> Response:
    return redirect_back(request, admin_route="admin_lanes", moderation_route="moderation_lanes")


@router.get("/lanes", name="moderation_lanes")
async def moderation_lanes(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    return _page(request, app_state, templates, common_context, for_moderators=True)


@admin_router.get("/lanes", name="admin_lanes")
async def admin_lanes(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    """The same page in the broadcaster's admin workspace."""
    return _page(request, app_state, templates, common_context, for_moderators=False)


@router.get("/lanes/content", name="moderation_lanes_content")
async def moderation_lanes_content(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """The page's live part alone: reloaded whenever `moderation_lanes_events` says that something changed."""
    return _content_response(request, templates, app_state)


@router.get("/lanes/events", name="moderation_lanes_events")
async def moderation_lanes_events(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> StreamingResponse:
    """Server-sent events: "changed" whenever a run starts waiting, starts, ends or is dropped."""
    return change_events(request, app_state, [app_state.lanes.changes])


@router.post("/lanes/clear", name="clear_lane")
async def clear_lane(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    moderator: Annotated[Viewer, Depends(require(Permission.LANES_CONTROL))],
    lane: _Text = "",
) -> Response:
    """Drops the waiting runs of the lane and cancels its running run."""
    dropped, cancelled = app_state.lanes.clear(lane)
    if dropped or cancelled:
        record_moderator_activity(app_state.database, Moderator.of_viewer(moderator), f"cleared the lane “{lane}”")
        parts: Final = [
            *([f"{dropped} waiting run{'' if dropped == 1 else 's'} dropped"] if dropped else []),
            *(["the running run cancelled"] if cancelled else []),
        ]
        toast = Toast(kind=ToastKind.SUCCESS, message=f"Lane “{lane}” cleared: {' and '.join(parts)}.")
    else:
        toast = Toast(kind=ToastKind.INFO, message=f"Nothing runs or waits in the lane “{lane}”.")
    if not is_htmx_request(request):
        return _back_to_the_page(request)
    return trigger_toast(_content_response(request, templates, app_state), toast)


@router.post("/lanes/limits", name="set_lane_limits", dependencies=[Depends(get_broadcaster_user)])
async def set_lane_limits(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    lane: _Text = "",
    max_waiting_runs: _Text = "",
    max_age_seconds: _Text = "",
) -> Response:
    """Saves the limits of a lane (broadcaster only). They apply to runs that start waiting from now on."""
    if not is_lane_name(lane):
        raise HTTPException(status_code=400, detail="This isn't the name of a lane.")
    limits: Final = validate_lane_limits(max_waiting_runs, max_age_seconds)
    is_default: Final = app_state.database.get_lane_limits(lane) is None
    if isinstance(limits, dict):
        form = LaneLimitsForm(
            name=lane,
            max_waiting_runs=max_waiting_runs,
            max_age_seconds=max_age_seconds,
            is_default=is_default,
            errors=limits,
        )
        return templates.TemplateResponse(
            request=request,
            name="moderation/partials/lane_limits.html",
            context={"form": form.model_dump(), "can_edit": True},
            status_code=422,
        )
    app_state.database.set_lane_limits(
        lane, max_waiting_runs=limits.max_waiting_runs, max_age_seconds=int(limits.max_age_seconds)
    )
    app_state.lanes.changes.notify()
    if not is_htmx_request(request):
        return _back_to_the_page(request)
    response: Final = templates.TemplateResponse(
        request=request,
        name="moderation/partials/lane_limits.html",
        context={"form": _limits_form(lane, limits, is_default=False).model_dump(), "can_edit": True},
    )
    return trigger_toast(response, Toast(kind=ToastKind.SUCCESS, message=f"Limits of the lane “{lane}” saved."))
