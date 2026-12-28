"""The script editors' endpoints for new-language scripts (#491, spec §7.1, §2.2): the live check of the code while it
is typed, and the Format action. Like the block editor's endpoints of the new language
(`chatbot2k.routes.admin_visual_scripts.v3_router`), they are only included with the developer flag
`CHATBOT2K_SCRIPTING_V3`, through `include_scripting_v3_routes()`, for the broadcaster.

The live check runs what saving runs (`chatbot2k.script_versions.check_v3_script`: parse, check with the names that
exist, compute the constants and store initial values), with the editor's unsaved settings, and answers with the
problems as the editor shows them after saving (admin/partials/script_diagnostics.html).
"""

from typing import Annotated
from typing import Final
from typing import Optional

from fastapi import APIRouter
from fastapi import Depends
from fastapi import Form
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.responses import Response
from starlette.templating import Jinja2Templates

from chatbot2k.app_state import AppState
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_templates
from chatbot2k.script_versions import V3SaveError
from chatbot2k.script_versions import check_v3_script
from chatbot2k.scripting.catalogue.triggers import TriggerKind as V3TriggerKind
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.parser import parse
from chatbot2k.scripting.printer import print_script

v3_editor_router: Final = APIRouter()

# The name a script is checked with before it has one (adding).
_UNNAMED: Final = "new"

type _Text = Annotated[str, Form()]
type _Checkbox = Annotated[Optional[str], Form()]
type _Choices = Annotated[list[str], Form()]


def _source(source_code: str) -> str:
    # Browsers send line breaks as CRLF.
    return source_code.replace("\r\n", "\n")


def live_check(
    app_state: AppState,
    *,
    script_name: str,
    source_code: str,
    triggers: list[str],
    permission: str,
    may_control_obs: bool,
) -> tuple[tuple[Diagnostic, ...], Optional[str]]:
    """The problems saving would find: the diagnostics with their positions, or a problem without a position (e.g. no
    trigger, an unknown permission). Trigger kinds that aren't the new language's are left out."""
    kinds: Final = [V3TriggerKind(trigger) for trigger in dict.fromkeys(triggers) if trigger in V3TriggerKind]
    try:
        check_v3_script(
            app_state,
            script_name or _UNNAMED,
            _source(source_code),
            kinds,
            permission=permission,
            may_control_obs=may_control_obs,
        )
    except V3SaveError as e:
        return e.diagnostics, None if e.diagnostics else str(e)
    return (), None


@v3_editor_router.post("/scripts/v3/check", name="v3_script_check")
async def v3_script_check(  # noqa: PLR0913
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    source_code: _Text = "",
    script_name: _Text = "",
    triggers: _Choices = [],  # noqa: B006 (FastAPI copies the default)
    permission: _Text = "viewer",
    may_control_obs: _Checkbox = None,
) -> Response:
    """The live check of the editor's code (`source_code`) with its settings: `triggers` (trigger kinds of the new
    language), `permission`, `may_control_obs`; `script_name`: the saved script's name, if it is saved. Answers with
    the problems (HTML)."""
    diagnostics, message = live_check(
        app_state,
        script_name=script_name,
        source_code=source_code,
        triggers=triggers,
        permission=permission,
        may_control_obs=may_control_obs is not None,
    )
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/script_diagnostics.html",
        context={"diagnostics": list(diagnostics), "message": message, "checked": True},
    )


@v3_editor_router.post("/scripts/v3/format", name="v3_script_format")
async def v3_script_format(source_code: _Text = "") -> JSONResponse:
    """The Format action (spec §2.2): the code (`source_code`) as the canonical printer writes it. Saving never
    reformats; this only changes the code in the editor. Code with syntax errors can't be formatted (422)."""
    parsed: Final = parse(_source(source_code))
    if parsed.diagnostics:
        return JSONResponse(
            {"error": "The code can't be formatted while it has syntax errors: fix the problems below first."},
            status_code=422,
        )
    return JSONResponse({"code": print_script(parsed.script)})
