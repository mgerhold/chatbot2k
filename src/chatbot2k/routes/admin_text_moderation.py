"""Admin page "Text Moderation": the terms that texts from viewers are checked against before they are read out (#303).

Included in the admin router, so only the broadcaster can open it. Moderators decide about uncertain texts on their own
page (`chatbot2k.routes.moderation`).
"""

from collections import Counter
from typing import Annotated
from typing import Final
from typing import Optional

from fastapi import APIRouter
from fastapi import Depends
from fastapi import Form
from fastapi import HTTPException
from starlette.requests import Request
from starlette.responses import RedirectResponse
from starlette.responses import Response
from starlette.templating import Jinja2Templates
from twitchAPI.type import AuthScope

from chatbot2k.app_state import AppState
from chatbot2k.channel_connection import ChannelConnectionState
from chatbot2k.database.tables import ModerationTerm
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_templates
from chatbot2k.moderation.checks import TermAction
from chatbot2k.moderation.checks import TermMatch
from chatbot2k.moderation.cleaning import clean_text
from chatbot2k.moderation.normalization import normalize_words
from chatbot2k.moderation.term_lists import LANGUAGES
from chatbot2k.moderation.term_lists import bundled_terms
from chatbot2k.moderation.text_moderation import MAX_TERM_LENGTH
from chatbot2k.moderation.text_moderation import add_term
from chatbot2k.moderation.text_moderation import check_texts
from chatbot2k.moderation.text_moderation import import_bundled_lists
from chatbot2k.moderation.text_moderation import import_twitch_terms
from chatbot2k.moderation.twitch_moderation import LiveTwitchModerationApi
from chatbot2k.moderation.twitch_moderation import TwitchModerationApi
from chatbot2k.moderation.twitch_moderation import TwitchModerationError
from chatbot2k.types.template_contexts import AdminDashboardActivePage
from chatbot2k.types.template_contexts import AdminTextModerationContext
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.template_contexts import ModerationLanguageCard
from chatbot2k.types.template_contexts import ModerationTermCard
from chatbot2k.types.template_contexts import TwitchModerationCard
from chatbot2k.utils.htmx import HX_RESWAP_HEADER
from chatbot2k.utils.htmx import Toast
from chatbot2k.utils.htmx import ToastKind
from chatbot2k.utils.htmx import htmx_error_response
from chatbot2k.utils.htmx import is_htmx_request
from chatbot2k.utils.htmx import trigger_toast

router: Final = APIRouter(prefix="/text-moderation")

# How many terms the list shows at once: the bundled lists have about 1,600.
_MAX_SHOWN_TERMS: Final = 200
# The longest text that can be tried.
_MAX_TRY_LENGTH: Final = 1000

MATCH_LABELS: Final = {TermMatch.WORD: "Whole word", TermMatch.ANYWHERE: "Anywhere in a word"}
ACTION_LABELS: Final = {
    TermAction.BLOCK: "Block",
    TermAction.REVIEW: "Ask a moderator",
    TermAction.ALLOW: "Always allow",
}


def _term_card(term: ModerationTerm) -> ModerationTermCard:
    return ModerationTermCard(
        id=term.id or 0,
        term=term.term,
        match=term.match,
        action=term.action,
        language=None if term.language is None else LANGUAGES.get(term.language, term.language),
        is_from_twitch=term.is_from_twitch,
    )


def _filtered(terms: list[ModerationTerm], query: str, action: str) -> list[ModerationTerm]:
    needle: Final = query.strip().casefold()
    return [
        term
        for term in terms
        if (not needle or needle in term.term.casefold()) and (not action or term.action == action)
    ]


def _list_context(app_state: AppState, query: str, action: str) -> dict[str, object]:
    terms: Final = app_state.database.get_moderation_terms()
    matching: Final = _filtered(terms, query, action)
    return {
        "terms": [_term_card(term).model_dump() for term in matching[:_MAX_SHOWN_TERMS]],
        "matching_count": len(matching),
        "total_count": len(terms),
        "match_labels": {match.value: label for match, label in MATCH_LABELS.items()},
        "action_labels": {action.value: label for action, label in ACTION_LABELS.items()},
    }


def _list_response(
    request: Request,
    templates: Jinja2Templates,
    app_state: AppState,
    *,
    query: str,
    action: str,
    toast: Optional[Toast] = None,
    oob: bool = False,
) -> Response:
    response: Final = templates.TemplateResponse(
        request=request,
        name="admin/partials/moderation_term_list.html",
        context={**_list_context(app_state, query, action), "oob": oob},
    )
    if oob:
        response.headers[HX_RESWAP_HEADER] = "none"
    if toast is not None:
        trigger_toast(response, toast)
    return response


def _languages(app_state: AppState) -> list[ModerationLanguageCard]:
    imported: Final = Counter(
        term.language for term in app_state.database.get_moderation_terms() if term.language is not None
    )
    return [
        ModerationLanguageCard(
            code=code, name=name, term_count=len(bundled_terms(code)), imported_count=imported.get(code, 0)
        )
        for code, name in LANGUAGES.items()
    ]


def get_twitch_moderation_api(app_state: Annotated[AppState, Depends(get_app_state)]) -> TwitchModerationApi:
    """Replaced by a fake in tests."""
    return LiveTwitchModerationApi(app_state.channel_connection)


def _twitch_card(app_state: AppState) -> TwitchModerationCard:
    connection: Final = app_state.channel_connection
    return TwitchModerationCard(
        is_connected=connection.status().state == ChannelConnectionState.CONNECTED,
        can_import=connection.has_scope(AuthScope.MODERATOR_READ_BLOCKED_TERMS),
        uses_automod=connection.has_scope(AuthScope.MODERATION_READ),
        imported_count=sum(1 for term in app_state.database.get_moderation_terms() if term.is_from_twitch),
    )


@router.get("", name="admin_text_moderation")
async def admin_text_moderation(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    context: Final = AdminTextModerationContext(
        **common_context.model_dump(),
        active_page=AdminDashboardActivePage.TEXT_MODERATION,
        languages=_languages(app_state),
        twitch=_twitch_card(app_state),
        max_term_length=MAX_TERM_LENGTH,
        max_try_length=_MAX_TRY_LENGTH,
    )
    return templates.TemplateResponse(
        request=request,
        name="admin/text_moderation.html",
        context={**context.model_dump(), **_list_context(app_state, "", ""), "oob": False},
    )


@router.get("/terms", name="moderation_terms")
async def moderation_terms(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    q: str = "",
    filter_action: str = "",
) -> Response:
    """The list, filtered (for the search field)."""
    return _list_response(request, templates, app_state, query=q, action=filter_action)


def _redirect_or(request: Request, response: Response) -> Response:
    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("admin_text_moderation"), status_code=303)
    return response


@router.post("/terms/add", name="add_moderation_term")
async def add_moderation_term(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    term: Annotated[str, Form()] = "",
    match: Annotated[TermMatch, Form()] = TermMatch.WORD,
    action: Annotated[TermAction, Form()] = TermAction.BLOCK,
    q: Annotated[str, Form()] = "",
    filter_action: Annotated[str, Form()] = "",
) -> Response:
    error: Final = add_term(app_state.database, term, match=match, action=action)
    if error is not None:
        if not is_htmx_request(request):
            raise HTTPException(status_code=400, detail=error)
        return htmx_error_response(error, status_code=422)
    return _redirect_or(
        request,
        _list_response(
            request,
            templates,
            app_state,
            query=q,
            action=filter_action,
            toast=Toast(kind=ToastKind.SUCCESS, message=f"“{' '.join(term.split())}” added."),
        ),
    )


@router.post("/terms/{term_id}/update", name="update_moderation_term")
async def update_moderation_term(
    request: Request,
    term_id: int,
    app_state: Annotated[AppState, Depends(get_app_state)],
    match: Annotated[TermMatch, Form()],
    action: Annotated[TermAction, Form()],
) -> Response:
    updated: Final = app_state.database.update_moderation_term(term_id, match=match, action=action)
    if updated is None:
        raise HTTPException(status_code=404, detail="The term doesn't exist anymore.")
    response: Final = Response(status_code=204)
    return _redirect_or(
        request, trigger_toast(response, Toast(kind=ToastKind.SUCCESS, message=f"“{updated.term}” saved."))
    )


@router.post("/terms/{term_id}/delete", name="delete_moderation_term")
async def delete_moderation_term(
    request: Request,
    term_id: int,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    q: Annotated[str, Form()] = "",
    filter_action: Annotated[str, Form()] = "",
) -> Response:
    term: Final = app_state.database.get_moderation_term(term_id)
    if term is None or not app_state.database.delete_moderation_term(term_id):
        raise HTTPException(status_code=404, detail="The term doesn't exist anymore.")
    return _redirect_or(
        request,
        _list_response(
            request,
            templates,
            app_state,
            query=q,
            action=filter_action,
            toast=Toast(kind=ToastKind.SUCCESS, message=f"“{term.term}” removed."),
        ),
    )


@router.post("/import", name="import_moderation_terms")
async def import_moderation_terms(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    languages: Annotated[Optional[list[str]], Form()] = None,
) -> Response:
    chosen: Final = [language for language in languages or [] if language in LANGUAGES]
    if not chosen:
        if not is_htmx_request(request):
            raise HTTPException(status_code=400, detail="Choose at least one list.")
        return htmx_error_response("Choose at least one list.", status_code=422)
    added: Final = import_bundled_lists(app_state.database, chosen)
    # The import form with the new counts, and the term list out of band.
    response: Final = templates.TemplateResponse(
        request=request,
        name="admin/partials/moderation_import.html",
        context={
            "languages": [language.model_dump() for language in _languages(app_state)],
            **_list_context(app_state, "", ""),
            "oob": True,
            "with_term_list": True,
        },
    )
    message: Final = (
        f"{added:,} term{'' if added == 1 else 's'} added." if added else "All terms were on the list already."
    )
    return _redirect_or(request, trigger_toast(response, Toast(kind=ToastKind.SUCCESS, message=message)))


@router.post("/import-twitch", name="import_twitch_blocked_terms")
async def import_twitch_blocked_terms(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    api: Annotated[TwitchModerationApi, Depends(get_twitch_moderation_api)],
) -> Response:
    """Brings the terms imported from the channel's blocked terms on Twitch up to date (#314)."""
    try:
        twitch_terms: Final = await api.blocked_terms()
    except TwitchModerationError as e:
        if not is_htmx_request(request):
            raise HTTPException(status_code=502, detail=str(e)) from e
        return htmx_error_response(str(e), status_code=502)
    result: Final = import_twitch_terms(app_state.database, twitch_terms)
    # The section with the new count, and the term list out of band.
    response: Final = templates.TemplateResponse(
        request=request,
        name="admin/partials/moderation_twitch.html",
        context={
            "twitch": _twitch_card(app_state).model_dump(),
            **_list_context(app_state, "", ""),
            "oob": True,
            "with_term_list": True,
        },
    )
    parts: Final = [
        f"{result.added:,} term{'' if result.added == 1 else 's'} added" if result.added else "No new terms",
        *([f"{result.removed:,} removed (gone on Twitch)"] if result.removed else []),
        *(
            [f"{len(result.skipped):,} skipped ({', '.join(f'“{term}”' for term in result.skipped[:3])})"]
            if result.skipped
            else []
        ),
    ]
    toast: Final = Toast(
        kind=ToastKind.SUCCESS,
        title=f"Imported {len(twitch_terms):,} blocked term{'' if len(twitch_terms) == 1 else 's'} from Twitch",
        message=". ".join(parts) + ".",
    )
    return _redirect_or(request, trigger_toast(response, toast))


@router.post("/try", name="try_moderation_text")
async def try_moderation_text(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    text: Annotated[str, Form()] = "",
) -> Response:
    """Checks a text like a viewer's text, and shows what the check sees."""
    text_to_check: Final = text[:_MAX_TRY_LENGTH]
    cleaned: Final = clean_text(text_to_check)
    result: Final = check_texts(app_state.database, [text_to_check, cleaned])
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/moderation_try_result.html",
        context={
            "text": text_to_check,
            "verdict": result.verdict.value,
            "hits": [hit.describe() for hit in result.hits],
            "words": normalize_words(text_to_check),
            "cleaned": cleaned,
        },
    )
