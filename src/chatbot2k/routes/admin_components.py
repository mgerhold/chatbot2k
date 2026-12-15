"""Component review page of the redesign (#245): shows every shared template component in all its states, so the
components can be checked on a phone and on a desktop without clicking through the whole admin area. Only the
broadcaster can open it. Nothing here changes data: the forms and the volume control post to demo endpoints."""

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

from chatbot2k.app_state import AppState
from chatbot2k.constants import RELATIVE_SOUNDBOARD_FILES_DIRECTORY
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_templates
from chatbot2k.types.template_contexts import AdminContext
from chatbot2k.types.template_contexts import AdminDashboardActivePage
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.utils.htmx import Toast
from chatbot2k.utils.htmx import ToastKind
from chatbot2k.utils.htmx import close_dialogs
from chatbot2k.utils.htmx import is_htmx_request
from chatbot2k.utils.htmx import trigger_toast

# Included by the admin router (prefix "/admin", only accessible to the broadcaster).
router: Final = APIRouter(prefix="/components")

_VIDEO_EXTENSIONS: Final = frozenset({".mp4", ".webm"})
_DEMO_COMMAND_MAX_LENGTH: Final = 30


def _example_clip_urls(app_state: AppState) -> tuple[Optional[str], Optional[str]]:
    """URLs of one audio clip and one video clip from the soundboard, to try the clip player with real files."""
    audio_url: Optional[str] = None
    video_url: Optional[str] = None
    for command in app_state.database.get_soundboard_commands():
        url = f"/{RELATIVE_SOUNDBOARD_FILES_DIRECTORY.as_posix()}/{command.filename}"
        is_video = any(command.filename.lower().endswith(extension) for extension in _VIDEO_EXTENSIONS)
        if is_video and video_url is None:
            video_url = url
        elif not is_video and audio_url is None:
            audio_url = url
        if audio_url is not None and video_url is not None:
            break
    return audio_url, video_url


@router.get("", name="admin_components")
async def admin_components(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    audio_url, video_url = _example_clip_urls(app_state)
    context: Final = AdminContext(**common_context.model_dump(), active_page=AdminDashboardActivePage.COMPONENTS)
    return templates.TemplateResponse(
        request=request,
        name="admin/components.html",
        context={
            **context.model_dump(),
            "example_audio_url": audio_url,
            "example_video_url": video_url,
            "demo_form": {"values": {}, "errors": {}},
        },
    )


@router.post("/demo-form", name="admin_components_demo_form")
async def admin_components_demo_form(
    request: Request,
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    command: Annotated[str, Form()] = "",
    response_text: Annotated[str, Form()] = "",
) -> Response:
    """Shows the form conventions: with htmx, invalid input comes back as the form with inline errors (status 422),
    valid input closes the dialog and shows a toast. Without htmx, the browser is redirected back."""
    command = command.strip()
    errors: Final[dict[str, str]] = {}
    if not command:
        errors["command"] = "Enter a command name."
    elif not command.startswith("!"):
        errors["command"] = "Commands start with “!”, e.g. !hello."
    elif len(command) > _DEMO_COMMAND_MAX_LENGTH:
        errors["command"] = f"Use at most {_DEMO_COMMAND_MAX_LENGTH} characters."
    if not response_text.strip():
        errors["response_text"] = "Enter the response the bot should send."

    if not is_htmx_request(request):
        # Without JavaScript there is nothing to show the result in; real routes redirect the same way.
        return RedirectResponse(request.url_for("admin_components"), status_code=303)

    if errors:
        return templates.TemplateResponse(
            request=request,
            name="admin/partials/components_demo_form.html",
            context={"demo_form": {"values": {"command": command, "response_text": response_text}, "errors": errors}},
            status_code=422,
        )

    response: Final = templates.TemplateResponse(
        request=request,
        name="admin/partials/components_demo_form.html",
        context={"demo_form": {"values": {}, "errors": {}}},
    )
    close_dialogs(response)
    return trigger_toast(response, Toast(kind=ToastKind.SUCCESS, message=f"{command} saved (demo, nothing changed)."))


@router.post("/demo-volume", name="admin_components_demo_volume")
async def admin_components_demo_volume() -> Response:
    """Accepts a volume change without saving it."""
    return Response(status_code=200)


@router.post("/demo-volume-failing", name="admin_components_demo_volume_failing")
async def admin_components_demo_volume_failing() -> Response:
    """Always fails, to show the "Volume not saved" state."""
    raise HTTPException(status_code=503, detail="Demo: saving failed")


@router.post("/demo-error", name="admin_components_demo_error")
async def admin_components_demo_error() -> Response:
    """Always fails, to show the error toast of a failed htmx request."""
    raise HTTPException(status_code=409, detail="This clip was already reviewed by someone else.")
