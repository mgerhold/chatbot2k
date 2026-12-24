"""The page of the script editors (#436, template admin/script_editor.html): the event, chat command and reward
script editors each provide their form (`editor_template`), the page puts it into the admin layout, with the whole
window for the editor."""

from typing import Final
from typing import Optional

from starlette.requests import Request
from starlette.responses import Response
from starlette.templating import Jinja2Templates

from chatbot2k.app_state import AppState
from chatbot2k.fake_events import FakeEventMode
from chatbot2k.lanes import RUN_MODE_CHOICES
from chatbot2k.lanes import known_lanes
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
from chatbot2k.visual_scripts.layout import layout_from_form

# The choices of where a test runs, in the Test section of every script editor (#343, #467).
TEST_MODES: Final = [
    (FakeEventMode.PREVIEW.value, "Preview: nothing happens on stream or in the chat"),
    (FakeEventMode.ON_STREAM.value, "On stream: for real"),
]
# Why a test can't run on stream: the bot's chat connection and TTS queue run in its main loop.
ON_STREAM_NEEDS_THE_BOT: Final = "The bot isn't running, so nothing can happen on stream. Try again in a moment."


def run_settings_context(app_state: AppState) -> dict[str, object]:
    """What the editors' lane fields need (#342, `run_settings` in components/script_editor.html)."""
    return {"run_mode_choices": RUN_MODE_CHOICES, "known_lanes": known_lanes(app_state.database)}


def script_editor_page(
    request: Request,
    templates: Jinja2Templates,
    common_context: CommonContext,
    app_state: AppState,
    *,
    page_title: str,
    editor_template: str,
    editor_context: dict[str, object],
    blocks_layout: Optional[str] = None,
    active_page: AdminDashboardActivePage = AdminDashboardActivePage.SCRIPTS,
) -> Response:
    """The page with the editor's form; the menu shows `active_page` as the current page. `blocks_layout`: the
    script's `Script.blocks_layout`."""
    admin_context: Final = AdminContext.model_validate({**common_context.model_dump(), "active_page": active_page})
    return templates.TemplateResponse(
        request=request,
        name="admin/script_editor.html",
        context={
            **admin_context.model_dump(),
            "page_title": page_title,
            "editor_template": editor_template,
            "script_editor_view": script_editor_view(app_state, common_context.current_user),
            "blocks_layout": blocks_layout,
            **run_settings_context(app_state),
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


def save_blocks_layout(app_state: AppState, script_name: str, source_code: str, blocks_layout: str) -> None:
    """After the script was saved: stores the layout of its blocks. `blocks_layout`: the block editor's workspace
    (JSON) that the editor sends if it was opened, else empty (the stored layout stays)."""
    if blocks_layout:
        app_state.database.set_script_blocks_layout(script_name, layout_from_form(blocks_layout, source_code))


def form_blocks_layout(
    app_state: AppState, script_name: Optional[str], source_code: str, blocks_layout: str
) -> Optional[str]:
    """The layout for an editor form that comes back with errors: the one of the blocks the editor sent, else the
    stored one."""
    if blocks_layout:
        return layout_from_form(blocks_layout, source_code)
    script: Final = None if script_name is None else app_state.database.get_script(script_name)
    return None if script is None else script.blocks_layout
