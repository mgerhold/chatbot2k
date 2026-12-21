"""The moderator area (#320): the dashboard with the live controls, the redemptions and who did what; the pending clips
(see `chatbot2k.routes.admin.moderator_router`); and the TTS queue (#322): what is read out and what waits, live, with
the controls, and deciding about redemptions whose texts the checks weren't sure about (#303).

Open to the channel's moderators and the broadcaster, logged in with Twitch or with a Discord account linked to their
Twitch account (see `chatbot2k.moderators`). The bot links to the TTS queue in the chat when a redemption starts
waiting (see `RedemptionHandler`). Moderators hear the stream with a delay, so the controls act on a particular text
(by its ID), never on "whatever is read out right now".
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from datetime import UTC
from datetime import datetime
from typing import Annotated
from typing import Final
from typing import Optional
from uuid import UUID

from babel.dates import format_datetime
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
from chatbot2k.dependencies import get_moderator_user
from chatbot2k.dependencies import get_templates
from chatbot2k.moderation.reviews import REVIEWS_PATH
from chatbot2k.moderator_activity import MODERATOR_ACTIVITY_RETENTION_DAYS
from chatbot2k.moderator_activity import Moderator
from chatbot2k.moderator_activity import record_moderator_activity
from chatbot2k.redemptions import RedemptionStatus
from chatbot2k.routes import admin
from chatbot2k.routes.admin_reward_scripts import get_rewards_api
from chatbot2k.routes.admin_reward_scripts import redemption_cards
from chatbot2k.tts.player import TtsRequest
from chatbot2k.tts.state import is_tts_enabled
from chatbot2k.tts_switch import TtsSwitch
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.template_contexts import ModerationActivePage
from chatbot2k.types.template_contexts import ModerationDashboardContext
from chatbot2k.types.template_contexts import ModerationTtsContext
from chatbot2k.types.template_contexts import ModeratorActivityEntry
from chatbot2k.types.template_contexts import ReviewCard
from chatbot2k.types.template_contexts import TtsQueueCard
from chatbot2k.types.template_contexts import TtsQueueView
from chatbot2k.types.user_info import UserInfo
from chatbot2k.utils.changes import ChangeSignal
from chatbot2k.utils.changes import wait_for_any
from chatbot2k.utils.htmx import Toast
from chatbot2k.utils.htmx import ToastKind
from chatbot2k.utils.htmx import is_htmx_request
from chatbot2k.utils.htmx import trigger_toast

logger: Final = logging.getLogger(__name__)

router: Final = APIRouter(prefix="/moderation", dependencies=[Depends(get_moderator_user)])

# How many of the latest redemptions and activities the dashboard shows.
_RECENT_REDEMPTIONS: Final = 10
_RECENT_ACTIVITIES: Final = 20


def held_texts_count(app_state: AppState) -> int:
    """How many redemptions wait for a moderator right now."""
    return sum(
        1
        for record in app_state.database.get_reward_redemptions_by_status(RedemptionStatus.HELD)
        if app_state.review_board.is_waiting(record.id)
    )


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


@router.get("/", name="moderation_dashboard")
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


# How often the live view sends a keep-alive (and notices that the browser went away).
_EVENTS_KEEP_ALIVE_SECONDS: Final = 5.0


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


@router.get("/tts", name="moderation_tts")
async def moderation_tts(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    context: Final = ModerationTtsContext(
        **common_context.model_dump(),
        active_page=ModerationActivePage.TTS_QUEUE,
        held_texts_count=held_texts_count(app_state),
        queue=_queue_view(app_state),
    )
    return templates.TemplateResponse(request=request, name="moderation/tts.html", context=context.model_dump())


@router.get("/tts/queue", name="moderation_tts_queue")
async def moderation_tts_queue(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """The page's content alone: reloaded whenever `moderation_tts_events` says that something changed."""
    return _queue_response(request, templates, app_state)


def _change_events(request: Request, app_state: AppState, signals: list[ChangeSignal]) -> StreamingResponse:
    """Server-sent events: "changed" whenever one of the signals is notified, and keep-alives meanwhile. The page
    loads the new state itself (see frontend/components/live-reload.js)."""

    async def _generate() -> AsyncIterator[bytes]:
        versions = [signal.version for signal in signals]
        try:
            while not app_state.is_shutting_down.is_set() and not await request.is_disconnected():
                changed = await wait_for_any(
                    list(zip(signals, versions, strict=True)), timeout_seconds=_EVENTS_KEEP_ALIVE_SECONDS
                )
                if not changed:
                    yield b": keep-alive\r\n\r\n"
                    continue
                versions = [signal.version for signal in signals]
                yield b"event: message\r\ndata: changed\r\n\r\n"
        except asyncio.CancelledError:
            # The browser went away.
            pass

    return StreamingResponse(
        _generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/tts/events", name="moderation_tts_events")
async def moderation_tts_events(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> StreamingResponse:
    """Server-sent events: "changed" whenever the TTS queue or the redemptions waiting for a moderator change."""
    return _change_events(request, app_state, [app_state.tts_player.changes, app_state.review_board.changes])


@router.get("/redemptions/events", name="redemption_events")
async def redemption_events(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> StreamingResponse:
    """Server-sent events: "changed" whenever a redemption is recorded or changes (#319). Also for the broadcaster's
    Scripts page (rewards)."""
    return _change_events(request, app_state, [app_state.redemption_changes])


@router.get("/redemptions", name="moderation_redemptions")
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


@router.post("/tts/{request_id}/skip", name="skip_tts_request")
async def skip_tts_request(
    request: Request,
    request_id: UUID,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    moderator: Annotated[UserInfo, Depends(get_moderator_user)],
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
    skipped: Final = await app_state.tts_player.skip(request_id, by=moderator.display_name)
    if skipped and target is not None:
        record_moderator_activity(
            app_state.database,
            Moderator.on_the_web(moderator),
            "skipped a TTS text" + ("" if target.info is None else f" of “{target.info.reward_title}”"),
        )
        whose = "the" if target.info is None else f"{target.info.user_display_name}'s"
        toast = Toast(kind=ToastKind.SUCCESS, message=f"Skipped {whose} text.")
    else:
        toast = Toast(kind=ToastKind.INFO, message="This text isn't waiting or being read out anymore.")
    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("moderation_tts"), status_code=303)
    return trigger_toast(_queue_response(request, templates, app_state), toast)


@router.post("/tts/switch", name="set_tts_enabled_by_moderator")
async def set_tts_enabled_by_moderator(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    rewards_api: Annotated[TwitchRewardsApi, Depends(get_rewards_api)],
    moderator: Annotated[UserInfo, Depends(get_moderator_user)],
    is_enabled: Annotated[Optional[str], Form()] = None,
    view: Optional[str] = None,
) -> Response:
    """Turns TTS on or off, like `!tts on` / `!tts off`. Answers with the TTS queue, or with the switch for the
    dashboard (`view=dashboard`)."""
    enabled: Final = is_enabled is not None
    result: Final = await TtsSwitch.of(app_state, rewards_api).set_enabled(enabled, by=Moderator.on_the_web(moderator))
    if not is_htmx_request(request):
        return RedirectResponse(
            request.url_for("moderation_dashboard" if view == "dashboard" else "moderation_tts"), status_code=303
        )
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
    moderator: UserInfo,
) -> Response:
    record: Final = app_state.database.get_reward_redemption(redemption_id)
    decided: Final = app_state.review_board.decide(redemption_id, allow=allow, by=moderator.display_name)
    if decided:
        record_moderator_activity(
            app_state.database,
            Moderator.on_the_web(moderator),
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
        return RedirectResponse(REVIEWS_PATH, status_code=303)
    return trigger_toast(_list_response(request, templates, app_state), toast)


@router.post("/reviews/{redemption_id}/allow", name="allow_review")
async def allow_review(
    request: Request,
    redemption_id: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    moderator: Annotated[UserInfo, Depends(get_moderator_user)],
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
    moderator: Annotated[UserInfo, Depends(get_moderator_user)],
) -> Response:
    return await _decide(
        request, redemption_id, allow=False, app_state=app_state, templates=templates, moderator=moderator
    )


router.include_router(admin.moderator_router)
