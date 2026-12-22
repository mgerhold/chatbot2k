"""The editor for visual scripting (#436): the block palette and the conversions between code and blocks, for the
"Blocks" tab of the script editors (`frontend/blocks_editor.js`).

The code stays the truth: the editor sends the code to get blocks, and the blocks to get code, which it puts into the
code field. Saving and testing use that code as before.

Included in the admin router, so only the broadcaster can use it.
"""

from typing import Annotated
from typing import Final

from fastapi import APIRouter
from fastapi import Form
from starlette.requests import Request
from starlette.responses import JSONResponse

from chatbot2k.visual_scripts.blocks_to_code import blocks_to_code
from chatbot2k.visual_scripts.code_to_blocks import NotConvertibleError
from chatbot2k.visual_scripts.code_to_blocks import code_to_blocks
from chatbot2k.visual_scripts.palette import palette

router: Final = APIRouter()


@router.get("/scripts/blocks/palette", name="visual_script_palette")
async def visual_script_palette() -> JSONResponse:
    """The block definitions and the toolbox (the same for every script)."""
    return JSONResponse(palette(), headers={"Cache-Control": "private, max-age=300"})


@router.post("/scripts/blocks/from-code", name="visual_script_from_code")
async def visual_script_from_code(source_code: Annotated[str, Form()] = "") -> JSONResponse:
    """The code as blocks, or (422) why it can't be opened as blocks."""
    try:
        workspace: Final = code_to_blocks(source_code.replace("\r\n", "\n"))
    except NotConvertibleError as e:
        return JSONResponse({"error": str(e)}, status_code=422)
    return JSONResponse({"workspace": workspace})


@router.post("/scripts/blocks/to-code", name="visual_script_to_code")
async def visual_script_to_code(request: Request) -> JSONResponse:
    """The blocks (a Blockly workspace as JSON) as code, with the problems that keep it from compiling."""
    try:
        workspace: Final[object] = await request.json()
    except ValueError:
        return JSONResponse({"error": "The blocks couldn't be read."}, status_code=400)
    generated: Final = blocks_to_code(workspace)
    return JSONResponse({"code": generated.code, "problems": generated.problems})
