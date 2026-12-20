"""Moderator page: deciding about redemptions whose texts the checks weren't sure about (#303).

Open to the channel's moderators (and the broadcaster), logged in with Twitch. The bot links here in the chat when a
redemption starts waiting (see `RedemptionHandler`).
"""

import logging
from datetime import UTC
from datetime import datetime
from typing import Annotated
from typing import Final

from fastapi import APIRouter
from fastapi import Depends
from starlette.requests import Request
from starlette.responses import RedirectResponse
from starlette.responses import Response
from starlette.templating import Jinja2Templates

from chatbot2k.app_state import AppState
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_moderator_user
from chatbot2k.dependencies import get_templates
from chatbot2k.moderation.reviews import REVIEWS_PATH
from chatbot2k.redemptions import RedemptionStatus
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.template_contexts import ModerationReviewsContext
from chatbot2k.types.template_contexts import ReviewCard
from chatbot2k.types.user_info import UserInfo
from chatbot2k.utils.htmx import Toast
from chatbot2k.utils.htmx import ToastKind
from chatbot2k.utils.htmx import is_htmx_request
from chatbot2k.utils.htmx import trigger_toast

logger: Final = logging.getLogger(__name__)

router: Final = APIRouter(prefix="/moderation", dependencies=[Depends(get_moderator_user)])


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


@router.get("/reviews", name="moderation_reviews")
async def moderation_reviews(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    context: Final = ModerationReviewsContext(**common_context.model_dump(), reviews=_review_cards(app_state))
    return templates.TemplateResponse(request=request, name="moderation/reviews.html", context=context.model_dump())


@router.get("/reviews/list", name="moderation_review_list")
async def moderation_review_list(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """The list alone: the page reloads it regularly, so new redemptions show up."""
    return _list_response(request, templates, app_state)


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
    decided: Final = app_state.review_board.decide(redemption_id, allow=allow)
    if decided:
        logger.info(
            f"{moderator.login} {'allowed' if allow else 'refused'} the text of the redemption {redemption_id}"
            + ("" if record is None else f" of “{record.reward_title}” by {record.user_login}")
            + "."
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
