"""The block editor (#436, #491 spec §8): the "Blocks" tab of the script editors (`frontend/blocks_editor_v3.js`).

The code stays the truth: the editor sends the code to get blocks, and the blocks to get code, which it puts into the
code field. Saving and testing use that code.

`router` (the tab the editors open with) is included in the admin router; `v3_router` (the palette and the
conversions) by `include_scripting_v3_routes()`. Only the broadcaster can use them.
"""

from typing import Annotated
from typing import Final
from typing import Optional
from typing import cast

from fastapi import APIRouter
from fastapi import Depends
from fastapi import FastAPI
from fastapi import Form
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.responses import Response

from chatbot2k.app_state import AppState
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.script_assist import asset_options
from chatbot2k.script_versions import library_lookup
from chatbot2k.scripting.blocks.arms import missing_arm_blocks
from chatbot2k.scripting.blocks.arms import regenerate_when_triggered
from chatbot2k.scripting.blocks.from_blocks import blocks_to_code as v3_blocks_to_code_
from chatbot2k.scripting.blocks.palette import palette
from chatbot2k.scripting.blocks.to_blocks import script_to_blocks
from chatbot2k.scripting.catalogue.triggers import TriggerKind as V3TriggerKind
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.checker.main import trigger_kinds
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.libraries import imported_names
from chatbot2k.scripting.parser import parse as parse_v3
from chatbot2k.types.user_info import UserInfo

router: Final = APIRouter()


# The tabs of the script editors.
SCRIPT_EDITOR_VIEWS: Final = frozenset({"blocks", "code"})


def script_editor_view(app_state: AppState, user: Optional[UserInfo]) -> str:
    """The tab the script editors open with for the user: the one used last ("code" at first)."""
    profile: Final = None if user is None else app_state.database.get_user_profile(twitch_user_id=user.id)
    view: Final = None if profile is None else profile.script_editor_view
    return view if view in SCRIPT_EDITOR_VIEWS else "code"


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


# The block editor's endpoints (#491, spec §8). `v3_router` is included by `main.py` and the e2e server, both through
# `include_scripting_v3_routes()`. All of them take and return JSON.

v3_router: Final = APIRouter()


def include_scripting_v3_routes(app: FastAPI) -> None:
    """Makes the endpoints of the new language reachable in `app`, under `/admin`, for the broadcaster only: those of
    the block editor and those of the script editors (`chatbot2k.routes.admin_scripts_v3`)."""
    # Imported here: that module imports the script editors' modules, which import this one.
    from chatbot2k.routes.admin_scripts_v3 import v3_editor_router  # noqa: PLC0415

    app.include_router(v3_router, prefix="/admin", dependencies=[Depends(get_broadcaster_user)])
    app.include_router(v3_editor_router, prefix="/admin", dependencies=[Depends(get_broadcaster_user)])


TRIGGER_KIND_VALUES: Final = frozenset(kind.value for kind in V3TriggerKind)


async def _json_body(request: Request) -> Optional[dict[str, object]]:
    try:
        body: Final[object] = await request.json()
    except ValueError:
        return None
    return cast(dict[str, object], body) if isinstance(body, dict) else None


def _v3_context(body: dict[str, object], app_state: Optional[AppState] = None) -> Optional[CheckContext]:
    """The check context from the body's `triggers` (trigger kind values) and `mayControlObs`, with the current roles
    of `app_state` (none but the broadcaster's without it); `None` if invalid."""
    triggers: Final = body.get("triggers", [])
    if not isinstance(triggers, list) or not all(t in TRIGGER_KIND_VALUES for t in cast(list[object], triggers)):
        return None
    kinds: Final = [V3TriggerKind(t) for t in cast(list[str], triggers)]
    role: Final = None if app_state is None else app_state.v3_scripts.roles.enum
    return CheckContext.for_triggers(kinds, may_control_obs=body.get("mayControlObs") is True, role=role)


def _bad_request(message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=400)


def _source(body: dict[str, object]) -> str:
    source: Final = body.get("source", "")
    return source.replace("\r\n", "\n") if isinstance(source, str) else ""


@v3_router.post("/scripts/v3/blocks/palette", name="v3_blocks_palette")
async def v3_blocks_palette(request: Request, app_state: Annotated[AppState, Depends(get_app_state)]) -> JSONResponse:
    """The palette and toolbox for a script (`source`, may be empty) with its `triggers` and the saved libraries it
    imports. If the source doesn't parse, the palette has no declarations of the script."""
    body: Final = await _json_body(request)
    context: Final = None if body is None else _v3_context(body, app_state)
    if body is None or context is None:
        return _bad_request("The request couldn't be read.")
    parsed: Final = parse_v3(_source(body))
    # The assets for the dropdown of asset arguments (#704: it shows their names and stores their IDs).
    # (Without an app state, in tests of the blocks alone: none.)
    assets: Final = {"assets": [] if cast(object, app_state) is None else asset_options(app_state)}
    if parsed.diagnostics:
        return JSONResponse({**palette(None, context), **assets})
    if not imported_names(parsed.script):
        return JSONResponse({**palette(parsed.script, context), **assets})
    imports: Final = app_state.v3_scripts.session(library_lookup(app_state)).imports(parsed.script)
    with_libraries: Final = imports.context(trigger_kinds(context), may_control_obs=context.may_control_obs)
    return JSONResponse({**palette(parsed.script, with_libraries), **assets})


def _diagnostic_json(diagnostic: Diagnostic) -> dict[str, object]:
    return {
        "code": diagnostic.code.value,
        "message": diagnostic.message,
        "line": diagnostic.line,
        "column": diagnostic.column,
        "endLine": diagnostic.end.line,
        "endColumn": diagnostic.end.column,
    }


@v3_router.post("/scripts/v3/blocks/from-code", name="v3_blocks_from_code")
async def v3_blocks_from_code(request: Request) -> JSONResponse:
    """The code (`source`) as blocks; or (422) the syntax errors that keep it from being opened as blocks."""
    body: Final = await _json_body(request)
    if body is None:
        return _bad_request("The request couldn't be read.")
    parsed: Final = parse_v3(_source(body))
    if parsed.diagnostics:
        return JSONResponse({"diagnostics": [_diagnostic_json(d) for d in parsed.diagnostics]}, status_code=422)
    return JSONResponse({"workspace": script_to_blocks(parsed.script)})


@v3_router.post("/scripts/v3/blocks/to-code", name="v3_blocks_to_code")
async def v3_blocks_to_code(request: Request) -> JSONResponse:
    """The blocks (`workspace`) as canonical code, with the blocks that keep it from being code."""
    body: Final = await _json_body(request)
    if body is None:
        return _bad_request("The request couldn't be read.")
    generated: Final = v3_blocks_to_code_(body.get("workspace"))
    problems: Final = [{"blockId": p.block_id, "message": p.message} for p in generated.problems]
    return JSONResponse({"code": generated.code, "problems": problems})


@v3_router.post("/scripts/v3/blocks/missing-arms", name="v3_blocks_missing_arms")
async def v3_blocks_missing_arms(
    request: Request, app_state: Annotated[AppState, Depends(get_app_state)]
) -> JSONResponse:
    """The arms to add to the `match` block `blockId` of `workspace` ("add missing arms"); 422 if the blocks don't
    make code yet, so the type of the matched value isn't known."""
    body: Final = await _json_body(request)
    context: Final = None if body is None else _v3_context(body, app_state)
    block_id: Final = None if body is None else body.get("blockId")
    if body is None or context is None or not isinstance(block_id, str):
        return _bad_request("The request couldn't be read.")
    arms: Final = missing_arm_blocks(body.get("workspace"), block_id, context)
    if arms is None:
        return JSONResponse({"error": "Fix the blocks marked as problems first."}, status_code=422)
    return JSONResponse({"arms": cast(list[object], arms)})


@v3_router.post("/scripts/v3/blocks/when-triggered", name="v3_blocks_when_triggered")
async def v3_blocks_when_triggered(request: Request) -> JSONResponse:
    """`workspace` with its "when triggered" arms regenerated for `triggers`, and the arms that are removed (the editor
    asks before removing arms that hold blocks: `needsConfirmation`)."""
    body: Final = await _json_body(request)
    context: Final = None if body is None else _v3_context(body)
    if body is None or context is None:
        return _bad_request("The request couldn't be read.")
    result: Final = regenerate_when_triggered(body.get("workspace"), trigger_kinds(context))
    return JSONResponse(
        {
            "workspace": result.workspace,
            "dropped": [{"variant": arm.variant, "empty": arm.empty} for arm in result.dropped],
            "needsConfirmation": result.needs_confirmation,
        }
    )
