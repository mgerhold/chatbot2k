"""The TTS queue (#322): what is read out and what waits, live, with the controls, and deciding about redemptions whose
texts the checks weren't sure about (#303).

The page is in the moderator area (`router`, included in `chatbot2k.routes.moderation.router`) and in the broadcaster's
admin workspace (`admin_router`, included in `chatbot2k.routes.admin.router`, #495); its content and controls use the
moderator routes in both. The bot links to the moderators' page in the chat when a redemption starts waiting (see
`RedemptionHandler`). Moderators hear the stream with a delay, so the controls act on a particular text (by its ID),
never on "whatever is read out right now".
"""

from datetime import UTC
from datetime import datetime
from typing import Annotated
from typing import Final
from typing import Optional
from uuid import UUID

from babel.dates import format_time
from fastapi import APIRouter
from fastapi import Depends
from fastapi import Form
from starlette.requests import Request
from starlette.responses import RedirectResponse
from starlette.responses import Response
from starlette.responses import StreamingResponse
from starlette.templating import Jinja2Templates

from chatbot2k.app_state import AppState
from chatbot2k.builtins import get_timezone_and_locale
from chatbot2k.channel_rewards import TwitchRewardsApi
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_templates
from chatbot2k.dependencies import require
from chatbot2k.moderation.reviews import REVIEWS_PATH
from chatbot2k.moderator_activity import Moderator
from chatbot2k.moderator_activity import record_moderator_activity
from chatbot2k.redemptions import RedemptionStatus
from chatbot2k.roles.permissions import Permission
from chatbot2k.routes.admin_reward_scripts import get_rewards_api
from chatbot2k.routes.admin_reward_scripts import held_texts_count
from chatbot2k.routes.workspace_pages import ADMIN_LAYOUT
from chatbot2k.routes.workspace_pages import MODERATION_LAYOUT
from chatbot2k.routes.workspace_pages import redirect_back
from chatbot2k.tts.player import TtsRequest
from chatbot2k.tts_switch import TtsSwitch
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.template_contexts import ModerationActivePage
from chatbot2k.types.template_contexts import ModerationTtsContext
from chatbot2k.types.template_contexts import ReviewCard
from chatbot2k.types.template_contexts import TtsQueueCard
from chatbot2k.types.template_contexts import TtsQueueView
from chatbot2k.types.user_info import Viewer
from chatbot2k.utils.htmx import Toast
from chatbot2k.utils.htmx import ToastKind
from chatbot2k.utils.htmx import is_htmx_request
from chatbot2k.utils.htmx import trigger_toast
from chatbot2k.utils.server_sent_events import change_events

router: Final = APIRouter(dependencies=[Depends(require(Permission.TTS_CONTROL))])
# The broadcaster's page (#495): its router checks the permission.
admin_router: Final = APIRouter()


def _review_cards(app_state: AppState) -> list[ReviewCard]:
    now: Final = datetime.now(UTC)
    cards: Final[list[ReviewCard]] = []
    for record in app_state.database.get_reward_redemptions_by_status(RedemptionStatus.HELD):
        deadline = record.review_deadline
        minutes_left = (
            None
            if deadline is None
            else max(0, int((deadline.replace(tzinfo=deadline.tzinfo or UTC) - now).total_seconds() // 60))
        )
        cards.append(
            ReviewCard(
                id=record.id,
                reward_title=record.reward_title,
                user_display_name=record.user_display_name,
                text=record.review_text or record.user_input,
                reason=record.review_reason or "",
                minutes_left=minutes_left,
                is_waiting=app_state.review_board.is_waiting(record.id),
            )
        )
    return cards


def _list_response(request: Request, templates: Jinja2Templates, app_state: AppState) -> Response:
    return templates.TemplateResponse(
        request=request,
        name="moderation/partials/review_list.html",
        context={"reviews": [card.model_dump() for card in _review_cards(app_state)]},
    )


def _queue_card(request: TtsRequest, app_state: AppState) -> TtsQueueCard:
    timezone, locale = get_timezone_and_locale(app_state)
    at: Final = request.finished_at or request.queued_at
    # Only for longer texts, read out in several sentences.
    progress: Final = (
        f"Sentence {request.chunks_started} of {request.chunk_count}"
        if request.outcome is None and request.chunks_started > 0 and (request.chunk_count or 0) > 1
        else None
    )
    return TtsQueueCard(
        id=str(request.id),
        text=request.text,
        user_display_name=None if request.info is None else request.info.user_display_name,
        reward_title=None if request.info is None else request.info.reward_title,
        progress=progress,
        outcome=None if request.outcome is None else request.outcome.value,
        skipped_by=request.skipped_by,
        time=format_time(at.astimezone(timezone), format="medium", locale=locale),
    )


def _queue_view(app_state: AppState) -> TtsQueueView:
    state: Final = app_state.tts_player.queue_state()
    return TtsQueueView(
        is_enabled=state.is_enabled,
        playing=None if state.playing is None else _queue_card(state.playing, app_state),
        waiting=[_queue_card(request, app_state) for request in state.waiting],
        recent=[_queue_card(request, app_state) for request in state.recent],
        reviews=_review_cards(app_state),
    )


def _queue_response(request: Request, templates: Jinja2Templates, app_state: AppState) -> Response:
    return templates.TemplateResponse(
        request=request,
        name="moderation/partials/tts_queue.html",
        context={"queue": _queue_view(app_state).model_dump()},
    )


def _page(
    request: Request,
    app_state: AppState,
    templates: Jinja2Templates,
    common_context: CommonContext,
    *,
    for_moderators: bool,
) -> Response:
    context: Final = ModerationTtsContext(
        **common_context.model_dump(),
        active_page=ModerationActivePage.TTS_QUEUE,
        held_texts_count=held_texts_count(app_state),
        queue=_queue_view(app_state),
        layout=MODERATION_LAYOUT if for_moderators else ADMIN_LAYOUT,
        eyebrow="Moderators / Text-to-speech" if for_moderators else "Broadcaster / Live",
    )
    return templates.TemplateResponse(request=request, name="moderation/tts.html", context=context.model_dump())


def _back_to_the_page(request: Request) -> Response:
    return redirect_back(request, admin_route="admin_tts_queue", moderation_route="moderation_tts")


@router.get("/tts", name="moderation_tts")
async def moderation_tts(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    return _page(request, app_state, templates, common_context, for_moderators=True)


@admin_router.get("/tts", name="admin_tts_queue")
async def admin_tts_queue(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    """The same page in the broadcaster's admin workspace."""
    return _page(request, app_state, templates, common_context, for_moderators=False)


@router.get("/tts/queue", name="moderation_tts_queue")
async def moderation_tts_queue(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """The page's content alone: reloaded whenever `moderation_tts_events` says that something changed."""
    return _queue_response(request, templates, app_state)


@router.get("/tts/events", name="moderation_tts_events")
async def moderation_tts_events(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> StreamingResponse:
    """Server-sent events: "changed" whenever the TTS queue or the redemptions waiting for a moderator change."""
    return change_events(request, app_state, [app_state.tts_player.changes, app_state.review_board.changes])


@router.post("/tts/{request_id}/skip", name="skip_tts_request")
async def skip_tts_request(
    request: Request,
    request_id: UUID,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    moderator: Annotated[Viewer, Depends(require(Permission.TTS_CONTROL))],
) -> Response:
    """Skips this text, whether it is read out or waits. If it has ended meanwhile, nothing is skipped."""
    state: Final = app_state.tts_player.queue_state()
    target: Final = next(
        (
            tts_request
            for tts_request in [*([] if state.playing is None else [state.playing]), *state.waiting]
            if tts_request.id == request_id
        ),
        None,
    )
    skipped: Final = await app_state.tts_player.skip(request_id, by=Moderator.of_viewer(moderator).name)
    if skipped and target is not None:
        record_moderator_activity(
            app_state.database,
            Moderator.of_viewer(moderator),
            "skipped a TTS text" + ("" if target.info is None else f" of “{target.info.reward_title}”"),
        )
        whose = "the" if target.info is None else f"{target.info.user_display_name}'s"
        toast = Toast(kind=ToastKind.SUCCESS, message=f"Skipped {whose} text.")
    else:
        toast = Toast(kind=ToastKind.INFO, message="This text isn't waiting or being read out anymore.")
    if not is_htmx_request(request):
        return _back_to_the_page(request)
    return trigger_toast(_queue_response(request, templates, app_state), toast)


@router.post("/tts/switch", name="set_tts_enabled_by_moderator")
async def set_tts_enabled_by_moderator(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    rewards_api: Annotated[TwitchRewardsApi, Depends(get_rewards_api)],
    moderator: Annotated[Viewer, Depends(require(Permission.TTS_CONTROL))],
    is_enabled: Annotated[Optional[str], Form()] = None,
    view: Optional[str] = None,
) -> Response:
    """Turns TTS on or off, like `!tts on` / `!tts off`. Answers with the TTS queue, or with the switch for the
    dashboard (`view=dashboard`)."""
    enabled: Final = is_enabled is not None
    result: Final = await TtsSwitch.of(app_state, rewards_api).set_enabled(enabled, by=Moderator.of_viewer(moderator))
    if not is_htmx_request(request):
        if view == "dashboard":
            return RedirectResponse(request.url_for("moderation_dashboard"), status_code=303)
        return _back_to_the_page(request)
    if result.not_updated:
        toast = Toast(
            kind=ToastKind.WARNING,
            title=f"TTS is {'on' if enabled else 'off'}, but Twitch didn't update every reward",
            message=", ".join(f"“{title}”" for title in result.not_updated) + f": {result.error}",
        )
    else:
        toast = Toast(
            kind=ToastKind.SUCCESS,
            message="TTS is on." if enabled else "TTS is off. The rewards that read texts out are paused.",
        )
    if view == "dashboard":
        return trigger_toast(
            templates.TemplateResponse(
                request=request,
                name="moderation/partials/tts_switch.html",
                context={"is_tts_enabled": enabled},
            ),
            toast,
        )
    return trigger_toast(_queue_response(request, templates, app_state), toast)


@router.get("/reviews", name="moderation_reviews")
async def moderation_reviews() -> Response:
    """The former review page: its section is part of the TTS queue page now (older chat messages link here)."""
    return RedirectResponse(REVIEWS_PATH, status_code=303)


async def _decide(
    request: Request,
    redemption_id: str,
    *,
    allow: bool,
    app_state: AppState,
    templates: Jinja2Templates,
    moderator: Viewer,
) -> Response:
    record: Final = app_state.database.get_reward_redemption(redemption_id)
    decided: Final = app_state.review_board.decide(redemption_id, allow=allow, by=Moderator.of_viewer(moderator).name)
    if decided:
        record_moderator_activity(
            app_state.database,
            Moderator.of_viewer(moderator),
            f"{'allowed' if allow else 'refused'} a held text"
            + ("" if record is None else f" of “{record.reward_title}”"),
        )
        toast = Toast(
            kind=ToastKind.SUCCESS,
            message="Allowed: the reward script runs now." if allow else "Refused: the redemption is refunded.",
        )
    else:
        toast = Toast(kind=ToastKind.ERROR, message="This redemption isn't waiting anymore.")
    if not is_htmx_request(request):
        return _back_to_the_page(request)
    return trigger_toast(_list_response(request, templates, app_state), toast)


@router.post("/reviews/{redemption_id}/allow", name="allow_review")
async def allow_review(
    request: Request,
    redemption_id: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    moderator: Annotated[Viewer, Depends(require(Permission.TTS_CONTROL))],
) -> Response:
    return await _decide(
        request, redemption_id, allow=True, app_state=app_state, templates=templates, moderator=moderator
    )


@router.post("/reviews/{redemption_id}/refuse", name="refuse_review")
async def refuse_review(
    request: Request,
    redemption_id: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    moderator: Annotated[Viewer, Depends(require(Permission.TTS_CONTROL))],
) -> Response:
    return await _decide(
        request, redemption_id, allow=False, app_state=app_state, templates=templates, moderator=moderator
    )
