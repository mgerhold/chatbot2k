"""The editor for visual scripting (#436): the block palette and the conversions between code and blocks, for the
"Blocks" tab of the script editors (`frontend/blocks_editor.js`).

The code stays the truth: the editor sends the code to get blocks, and the blocks to get code, which it puts into the
code field. Saving and testing use that code as before.

Included in the admin router, so only the broadcaster can use it.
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

from chatbot2k.app_state import AppState
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.scripting_engine.libraries import database_library_resolver
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.types.user_info import UserInfo
from chatbot2k.visual_scripts.blocks_to_code import blocks_to_code
from chatbot2k.visual_scripts.code_to_blocks import NotConvertibleError
from chatbot2k.visual_scripts.code_to_blocks import code_to_blocks
from chatbot2k.visual_scripts.layout import apply_layout
from chatbot2k.visual_scripts.palette import palette

router: Final = APIRouter()


# The tabs of the script editors.
SCRIPT_EDITOR_VIEWS: Final = frozenset({"blocks", "code"})


def script_editor_view(app_state: AppState, user: Optional[UserInfo]) -> str:
    """The tab the script editors open with for the user: the one used last ("code" at first)."""
    profile: Final = None if user is None else app_state.database.get_user_profile(twitch_user_id=user.id)
    view: Final = None if profile is None else profile.script_editor_view
    return view if view in SCRIPT_EDITOR_VIEWS else "code"


@router.get("/scripts/blocks/palette", name="visual_script_palette")
async def visual_script_palette(trigger: Optional[TriggerKind] = None) -> JSONResponse:
    """The block definitions and the toolbox, which only offers the functions that scripts with `trigger` may call."""
    return JSONResponse(palette(trigger), headers={"Cache-Control": "private, max-age=300"})


@router.post("/scripts/blocks/view", name="visual_script_view")
async def visual_script_view(
    app_state: Annotated[AppState, Depends(get_app_state)],
    user: Annotated[UserInfo, Depends(get_broadcaster_user)],
    view: Annotated[str, Form()] = "",
) -> Response:
    """Remembers the tab of the script editors the user switched to."""
    if view not in SCRIPT_EDITOR_VIEWS:
        return Response(status_code=422)
    app_state.database.set_script_editor_view(twitch_user_id=user.id, view=view)
    return Response(status_code=204)


@router.post("/scripts/blocks/from-code", name="visual_script_from_code")
async def visual_script_from_code(
    app_state: Annotated[AppState, Depends(get_app_state)],
    source_code: Annotated[str, Form()] = "",
    layout: Annotated[str, Form()] = "",
    library: bool = False,
) -> JSONResponse:
    """The code as blocks, laid out as the script's stored `layout` says (if it belongs to this code); or (422) why
    the code can't be opened as blocks. `library`: the code of a library script (#331)."""
    try:
        workspace: Final = code_to_blocks(
            source_code.replace("\r\n", "\n"),
            libraries=database_library_resolver(app_state.database),
            is_library=library,
        )
    except NotConvertibleError as e:
        return JSONResponse({"error": str(e)}, status_code=422)
    return JSONResponse({"workspace": apply_layout(workspace, layout) if layout else workspace})


@router.post("/scripts/blocks/to-code", name="visual_script_to_code")
async def visual_script_to_code(request: Request) -> JSONResponse:
    """The blocks (a Blockly workspace as JSON) as code, with the problems that keep it from compiling."""
    try:
        workspace: Final[object] = await request.json()
    except ValueError:
        return JSONResponse({"error": "The blocks couldn't be read."}, status_code=400)
    generated: Final = blocks_to_code(workspace)
    return JSONResponse({"code": generated.code, "problems": generated.problems})
