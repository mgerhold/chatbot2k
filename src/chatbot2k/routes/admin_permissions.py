"""The admin's pages for who may do what (#505, R7; `chatbot2k.roles.settings`).

- **Chat Commands** (Chat & Viewers): who may use each built-in command, `!quote add` (the quote submitters, formerly
  a General Settings choice) and each command made with `!command`: no restriction, one role or the broadcaster only.
  The soundboard clips have the same field in their edit sheet on the Soundboard page.
- **Permissions** (Setup): one trusted role per named permission (not a role whose rule is the same for everyone, like
  Everyone), or nobody but the broadcaster, who holds every permission anyway.

Each page is one form; nothing is stored unless every value can be used (fail closed). After a change the audiences
and grants are read again (`RoleService.reload_settings`). Included in the admin router, so only the broadcaster can
use the pages (decision 16: the permission page stays broadcaster-only).
"""

from typing import Annotated
from typing import Final
from typing import Optional

from fastapi import APIRouter
from fastapi import Depends
from starlette.requests import Request
from starlette.responses import RedirectResponse
from starlette.responses import Response
from starlette.templating import Jinja2Templates

from chatbot2k.app_state import AppState
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_templates
from chatbot2k.roles.editing import load_roles
from chatbot2k.roles.settings import command_rows
from chatbot2k.roles.settings import grant_rows
from chatbot2k.roles.settings import read_audiences
from chatbot2k.roles.settings import read_grants
from chatbot2k.roles.settings import stored_audiences
from chatbot2k.script_versions import permission_choices_for
from chatbot2k.types.template_contexts import AdminDashboardActivePage
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.utils.htmx import Toast
from chatbot2k.utils.htmx import ToastKind
from chatbot2k.utils.htmx import is_htmx_request
from chatbot2k.utils.htmx import trigger_toast

router: Final = APIRouter()


async def _form(request: Request) -> dict[str, str]:
    form: Final = await request.form()
    return {key: value for key, value in form.items() if isinstance(value, str)}


def _refusal(what: str, refused: list[str]) -> str:
    return (
        f"Nothing was saved: the choice for {', '.join(refused)} can't be used ({what}). Choose again; the page "
        + "shows what is stored now."
    )


# Chat Commands.


def _chat_commands_response(
    request: Request,
    app_state: AppState,
    templates: Jinja2Templates,
    common_context: CommonContext,
    *,
    error: Optional[str] = None,
) -> Response:
    builtin, custom = command_rows(app_state.roles, app_state.database)
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/chat_commands_form.html" if is_htmx_request(request) else "admin/chat_commands.html",
        context={
            **common_context.model_dump(),
            "active_page": AdminDashboardActivePage.CHAT_COMMANDS,
            "builtin_commands": builtin,
            "custom_commands": custom,
            "choices_for": permission_choices_for(app_state),
            "error": error,
        },
        status_code=422 if error is not None else 200,
    )


@router.get("/chat-commands", name="admin_chat_commands")
async def admin_chat_commands(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    return _chat_commands_response(request, app_state, templates, common_context)


@router.post("/chat-commands", name="update_chat_commands")
async def update_chat_commands(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    """Stores who may use the commands. A value that isn't a choice (e.g. a role deleted meanwhile) stores nothing."""
    builtin, custom = command_rows(app_state.roles, app_state.database)
    audiences, refused = read_audiences(app_state.roles, [*builtin, *custom], await _form(request))
    if refused:
        return _chat_commands_response(
            request, app_state, templates, common_context, error=_refusal("the role doesn't exist", refused)
        )
    app_state.database.set_command_audiences(stored_audiences(audiences))
    app_state.roles.reload_settings()
    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("admin_chat_commands"), status_code=303)
    response: Final = _chat_commands_response(request, app_state, templates, common_context)
    return trigger_toast(response, Toast(kind=ToastKind.SUCCESS, message="Saved who may use the commands."))


# Permissions.


def _permissions_response(
    request: Request,
    app_state: AppState,
    templates: Jinja2Templates,
    common_context: CommonContext,
    *,
    error: Optional[str] = None,
) -> Response:
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/permissions_form.html" if is_htmx_request(request) else "admin/permissions.html",
        context={
            **common_context.model_dump(),
            "active_page": AdminDashboardActivePage.PERMISSIONS,
            "grants": grant_rows(app_state.database, load_roles(app_state.database)),
            "error": error,
        },
        status_code=422 if error is not None else 200,
    )


@router.get("/permissions", name="admin_permissions")
async def admin_permissions(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    return _permissions_response(request, app_state, templates, common_context)


@router.post("/permissions", name="update_permissions")
async def update_permissions(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    """Stores the grants. Only trusted roles that are a real group can hold permissions (decision 16; not Everyone);
    any other value stores nothing."""
    grants, refused = read_grants(load_roles(app_state.database), await _form(request))
    if refused:
        return _permissions_response(
            request,
            app_state,
            templates,
            common_context,
            error=_refusal("only trusted roles that are a real group can hold permissions", refused),
        )
    app_state.database.set_permission_grants(grants)
    app_state.roles.reload_settings()
    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("admin_permissions"), status_code=303)
    response: Final = _permissions_response(request, app_state, templates, common_context)
    return trigger_toast(response, Toast(kind=ToastKind.SUCCESS, message="Permissions saved."))
