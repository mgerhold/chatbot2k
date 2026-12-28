"""The Quotes page (#282): the quotes waiting for approval, and all quotes (search, correct the text, delete).

The page is in the moderator area (`router`, included in `chatbot2k.routes.moderation.router`, open to the channel's
moderators and the broadcaster) and in the broadcaster's admin workspace (`admin_router`, included in
`chatbot2k.routes.admin.router`); its forms use the moderator routes in both, and lead back to the page they were sent
from, with a notice. Everything a moderator does here is recorded in the moderators' activity.
"""

from datetime import timedelta
from enum import StrEnum
from typing import Annotated
from typing import Final
from typing import Optional
from typing import final
from urllib.parse import parse_qsl
from urllib.parse import urlencode
from urllib.parse import urlparse

from babel.dates import format_datetime
from fastapi import APIRouter
from fastapi import Depends
from fastapi import Form
from fastapi import Query
from starlette.requests import Request
from starlette.responses import RedirectResponse
from starlette.responses import Response
from starlette.templating import Jinja2Templates

from chatbot2k.app_state import AppState
from chatbot2k.builtins import get_timezone_and_locale
from chatbot2k.database.tables import Quote
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_templates
from chatbot2k.dependencies import require
from chatbot2k.moderator_activity import Moderator
from chatbot2k.quote_bans import show_quote_again
from chatbot2k.quotes import DecisionOutcome
from chatbot2k.quotes import QuoteStatus
from chatbot2k.quotes import as_utc
from chatbot2k.quotes import correct_quote
from chatbot2k.quotes import decide_quote
from chatbot2k.quotes import delete_quote
from chatbot2k.quotes import shown_text
from chatbot2k.roles.permissions import Permission
from chatbot2k.routes.admin_reward_scripts import held_texts_count
from chatbot2k.routes.workspace_pages import ADMIN_LAYOUT
from chatbot2k.routes.workspace_pages import MODERATION_LAYOUT
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.template_contexts import ModerationActivePage
from chatbot2k.types.template_contexts import QuoteCard
from chatbot2k.types.template_contexts import QuotesNotice
from chatbot2k.types.template_contexts import QuotesPageContext
from chatbot2k.types.user_info import Viewer

router: Final = APIRouter(dependencies=[Depends(require(Permission.QUOTES_REVIEW))])
# The broadcaster's page: its router checks the permission.
admin_router: Final = APIRouter()

# How many quotes the list shows at most (the newest that match the search).
MAX_LISTED_QUOTES: Final = 100
# The longest corrected text.
_MAX_TEXT_LENGTH: Final = 500


@final
class QuotesMessage(StrEnum):
    """What happened, shown after the redirect back to the page."""

    APPROVED = "approved"
    REJECTED = "rejected"
    CORRECTED = "corrected"
    DELETED = "deleted"
    SHOWN_AGAIN = "shown_again"
    UNCHANGED = "unchanged"
    TOO_LONG = "too_long"
    ALREADY_GONE = "already_gone"


def _notice(message: QuotesMessage, quote_id: Optional[int]) -> QuotesNotice:
    which: Final = "The quote" if quote_id is None else f"Quote #{quote_id}"
    match message:
        case QuotesMessage.APPROVED:
            return QuotesNotice(tone="success", title=f"{which} was approved.")
        case QuotesMessage.REJECTED:
            return QuotesNotice(tone="success", title=f"{which} was rejected.")
        case QuotesMessage.CORRECTED:
            return QuotesNotice(tone="success", title=f"{which} was saved.")
        case QuotesMessage.DELETED:
            return QuotesNotice(tone="success", title=f"{which} was deleted. Its number isn't used again.")
        case QuotesMessage.SHOWN_AGAIN:
            return QuotesNotice(tone="success", title=f"{which} is shown again.")
        case QuotesMessage.UNCHANGED:
            return QuotesNotice(tone="info", title=f"{which} was already like that.")
        case QuotesMessage.TOO_LONG:
            return QuotesNotice(tone="danger", title=f"A quote can have at most {_MAX_TEXT_LENGTH} characters.")
        case QuotesMessage.ALREADY_GONE:
            return QuotesNotice(tone="info", title=f"{which} doesn't exist anymore.")


def _platform_label(platform: Optional[str]) -> str:
    return "Discord" if platform == "discord" else "Twitch"


def _stream(quote: Quote) -> Optional[str]:
    """E.g. "1:23:45 into “Coding” (Software)"."""
    if quote.stream_offset_seconds is None:
        return None
    offset: Final = str(timedelta(seconds=quote.stream_offset_seconds))
    title: Final = f" “{quote.stream_title}”" if quote.stream_title else " the stream"
    game: Final = f" ({quote.stream_game})" if quote.stream_game else ""
    return f"{offset} into{title}{game}"


def quote_card(app_state: AppState, quote: Quote) -> QuoteCard:
    timezone, locale = get_timezone_and_locale(app_state)
    return QuoteCard(
        id=quote.id or 0,
        status=quote.status,
        text=shown_text(quote),
        original_text=None if quote.edited_text is None else quote.original_text,
        quoted_name=quote.quoted_display_name,
        quoted_platform=_platform_label(quote.quoted_platform),
        creator_name=quote.creator_display_name,
        created_at=format_datetime(as_utc(quote.created_at).astimezone(timezone), format="short", locale=locale),
        chat=_platform_label(quote.chat_platform),
        stream=_stream(quote),
        decided_by=quote.decided_by,
        is_hidden_while_banned=quote.is_hidden_while_banned,
    )


def _status_filter(status: str) -> Optional[str]:
    return status if status in {member.value for member in QuoteStatus} else None


def _page(
    request: Request,
    app_state: AppState,
    templates: Jinja2Templates,
    common_context: CommonContext,
    *,
    for_moderators: bool,
    search: str,
    status: str,
    message: Optional[QuotesMessage],
    quote_id: Optional[int],
) -> Response:
    database: Final = app_state.database
    pending, _ = database.find_quotes(status=QuoteStatus.PENDING.value, search="", limit=MAX_LISTED_QUOTES)
    status_filter: Final = _status_filter(status)
    quotes, total = database.find_quotes(status=status_filter, search=search, limit=MAX_LISTED_QUOTES)
    context: Final = QuotesPageContext(
        **common_context.model_dump(),
        active_page=ModerationActivePage.QUOTES,
        held_texts_count=held_texts_count(app_state),
        layout=MODERATION_LAYOUT if for_moderators else ADMIN_LAYOUT,
        eyebrow="Moderators / Chat" if for_moderators else "Broadcaster / Chat & Viewers",
        # The oldest first: they are reviewed in the order they were created.
        pending=[quote_card(app_state, quote) for quote in reversed(pending)],
        quotes=[quote_card(app_state, quote) for quote in quotes],
        total=total,
        search=search,
        status=status_filter or "",
        notice=None if message is None else _notice(message, quote_id),
    )
    return templates.TemplateResponse(request=request, name="moderation/quotes.html", context=context.model_dump())


type _Search = Annotated[str, Query(alias="q", max_length=200)]
type _StatusQuery = Annotated[str, Query(max_length=20)]
type _MessageQuery = Annotated[Optional[QuotesMessage], Query()]
type _QuoteIdQuery = Annotated[Optional[int], Query(alias="quote")]


@router.get("/quotes", name="moderation_quotes")
async def moderation_quotes(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    search: _Search = "",
    status: _StatusQuery = "",
    message: _MessageQuery = None,
    quote_id: _QuoteIdQuery = None,
) -> Response:
    return _page(
        request,
        app_state,
        templates,
        common_context,
        for_moderators=True,
        search=search,
        status=status,
        message=message,
        quote_id=quote_id,
    )


@admin_router.get("/quotes", name="admin_quotes")
async def admin_quotes(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    search: _Search = "",
    status: _StatusQuery = "",
    message: _MessageQuery = None,
    quote_id: _QuoteIdQuery = None,
) -> Response:
    """The same page in the broadcaster's admin workspace."""
    return _page(
        request,
        app_state,
        templates,
        common_context,
        for_moderators=False,
        search=search,
        status=status,
        message=message,
        quote_id=quote_id,
    )


def _back(request: Request, message: QuotesMessage, quote_id: int) -> Response:
    """Back to the page the form was sent from (the broadcaster's or the moderators', with its search), with a
    notice."""
    referer: Final = urlparse(request.headers.get("referer", ""))
    admin_path: Final = request.app.url_path_for("admin_quotes")
    target: Final = admin_path if referer.path == admin_path else request.app.url_path_for("moderation_quotes")
    kept: Final = [(key, value) for key, value in parse_qsl(referer.query) if key in {"q", "status"}]
    query: Final = urlencode([*kept, ("message", message.value), ("quote", str(quote_id))])
    return RedirectResponse(f"{target}?{query}", status_code=303)


def _decide(request: Request, app_state: AppState, moderator: Viewer, quote_id: int, *, approve: bool) -> Response:
    outcome: Final = decide_quote(
        app_state.database, quote_id, approve=approve, moderator=Moderator.of_viewer(moderator)
    )
    match outcome:
        case DecisionOutcome.NOT_FOUND:
            return _back(request, QuotesMessage.ALREADY_GONE, quote_id)
        case DecisionOutcome.UNCHANGED:
            return _back(request, QuotesMessage.UNCHANGED, quote_id)
        case DecisionOutcome.DONE:
            return _back(request, QuotesMessage.APPROVED if approve else QuotesMessage.REJECTED, quote_id)


@router.post("/quotes/{quote_id}/approve", name="approve_quote")
async def approve_quote(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    moderator: Annotated[Viewer, Depends(require(Permission.QUOTES_REVIEW))],
    quote_id: int,
) -> Response:
    return _decide(request, app_state, moderator, quote_id, approve=True)


@router.post("/quotes/{quote_id}/reject", name="reject_quote")
async def reject_quote(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    moderator: Annotated[Viewer, Depends(require(Permission.QUOTES_REVIEW))],
    quote_id: int,
) -> Response:
    return _decide(request, app_state, moderator, quote_id, approve=False)


@router.post("/quotes/{quote_id}/edit", name="edit_quote")
async def edit_quote(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    moderator: Annotated[Viewer, Depends(require(Permission.QUOTES_REVIEW))],
    quote_id: int,
    text: Annotated[str, Form()] = "",
) -> Response:
    """Corrects the text that is shown (the original stays); an empty text shows the original again."""
    if len(text.strip()) > _MAX_TEXT_LENGTH:
        return _back(request, QuotesMessage.TOO_LONG, quote_id)
    if not correct_quote(app_state.database, quote_id, text, moderator=Moderator.of_viewer(moderator)):
        return _back(request, QuotesMessage.ALREADY_GONE, quote_id)
    return _back(request, QuotesMessage.CORRECTED, quote_id)


@router.post("/quotes/{quote_id}/delete", name="delete_quote")
async def delete_quote_route(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    moderator: Annotated[Viewer, Depends(require(Permission.QUOTES_REVIEW))],
    quote_id: int,
) -> Response:
    if not delete_quote(app_state.database, quote_id, moderator=Moderator.of_viewer(moderator)):
        return _back(request, QuotesMessage.ALREADY_GONE, quote_id)
    return _back(request, QuotesMessage.DELETED, quote_id)


@router.post("/quotes/{quote_id}/show", name="show_quote_again")
async def show_quote_again_route(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    moderator: Annotated[Viewer, Depends(require(Permission.QUOTES_REVIEW))],
    quote_id: int,
) -> Response:
    """Shows a quote that was hidden because its author was banned (e.g. after an unban the bot can't see)."""
    if not show_quote_again(app_state.database, quote_id, moderator=Moderator.of_viewer(moderator)):
        return _back(request, QuotesMessage.ALREADY_GONE, quote_id)
    return _back(request, QuotesMessage.SHOWN_AGAIN, quote_id)
