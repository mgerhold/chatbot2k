"""The page of the script editors (#436, template admin/script_editor.html): the event, chat command and reward
script editors each provide their form (`editor_template`), the page puts it into the admin layout, with the whole
window for the editor."""

from typing import Final

from starlette.requests import Request
from starlette.responses import Response
from starlette.templating import Jinja2Templates

from chatbot2k.app_state import AppState
from chatbot2k.routes.admin_visual_scripts import script_editor_view
from chatbot2k.types.template_contexts import AdminContext
from chatbot2k.types.template_contexts import AdminDashboardActivePage
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.utils.htmx import CHANGES_SAVED_EVENT
from chatbot2k.utils.htmx import Toast
from chatbot2k.utils.htmx import ToastKind
from chatbot2k.utils.htmx import redirect_with_toast
from chatbot2k.utils.htmx import trigger_event
from chatbot2k.utils.htmx import trigger_toast


def script_editor_page(
    request: Request,
    templates: Jinja2Templates,
    common_context: CommonContext,
    app_state: AppState,
    *,
    page_title: str,
    editor_template: str,
    editor_context: dict[str, object],
    active_page: AdminDashboardActivePage = AdminDashboardActivePage.SCRIPTS,
) -> Response:
    """The page with the editor's form; the menu shows `active_page` as the current page."""
    admin_context: Final = AdminContext.model_validate({**common_context.model_dump(), "active_page": active_page})
    return templates.TemplateResponse(
        request=request,
        name="admin/script_editor.html",
        context={
            **admin_context.model_dump(),
            "page_title": page_title,
            "editor_template": editor_template,
            "script_editor_view": script_editor_view(app_state, common_context.current_user),
            **editor_context,
        },
    )


def saved(toast: str) -> Response:
    """Saved: the page stays as it is (no swap, so the block editor keeps its view)."""
    response: Final = Response(status_code=204)
    trigger_event(response, CHANGES_SAVED_EVENT)
    return trigger_toast(response, Toast(kind=ToastKind.SUCCESS, message=toast))


def saved_and_redirected(url: str, toast: str) -> Response:
    """Saved, and on to another page (the new script's, or the list after deleting), with the toast there."""
    response: Final = Response(status_code=204)
    trigger_event(response, CHANGES_SAVED_EVENT)
    return redirect_with_toast(response, url, Toast(kind=ToastKind.SUCCESS, message=toast))
