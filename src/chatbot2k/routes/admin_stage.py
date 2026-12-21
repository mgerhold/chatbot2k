"""The Stage page (#346): the overlay URL and its key, the OBS setup, the connected overlays, a live preview, and the
layers with their sound routes. The home for everything the overlay shows and plays (the mixer, and later the assets,
alerts and widgets).

Included in the admin router, so only the broadcaster can use it. The forms are sent with htmx and answered with the
updated part of the page; without JavaScript they redirect back to the page.
"""

from typing import Annotated
from typing import Final
from typing import Optional
from typing import final

from fastapi import APIRouter
from fastapi import Depends
from fastapi import Form
from fastapi import HTTPException
from pydantic import BaseModel
from pydantic import ConfigDict
from starlette.requests import Request
from starlette.responses import RedirectResponse
from starlette.responses import Response
from starlette.templating import Jinja2Templates

from chatbot2k.app_state import AppState
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_templates
from chatbot2k.mixer import MixerChannel
from chatbot2k.mixer import SoundKind
from chatbot2k.mixer import channel_label
from chatbot2k.stage.hub import OverlayStatus
from chatbot2k.stage.layers import MAX_LAYER_NAME_LENGTH
from chatbot2k.stage.layers import LayerError
from chatbot2k.stage.layers import StageLayersState
from chatbot2k.stage.layers import add_layer
from chatbot2k.stage.layers import delete_layer
from chatbot2k.stage.layers import load_stage_layers
from chatbot2k.stage.layers import move_layer
from chatbot2k.stage.layers import rename_layer
from chatbot2k.stage.layers import route_sound
from chatbot2k.stage.layers import update_layer
from chatbot2k.stage.overlay_key import OVERLAY_KEY_PARAMETER
from chatbot2k.stage.overlay_key import get_overlay_key
from chatbot2k.stage.overlay_key import rotate_overlay_key
from chatbot2k.types.template_contexts import AdminDashboardActivePage
from chatbot2k.types.template_contexts import AdminStageContext
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.template_contexts import StageLayerRow
from chatbot2k.types.template_contexts import StageOverlayStatusView
from chatbot2k.types.template_contexts import StageSoundRouteRow
from chatbot2k.utils.htmx import Toast
from chatbot2k.utils.htmx import ToastKind
from chatbot2k.utils.htmx import close_dialogs
from chatbot2k.utils.htmx import htmx_error_response
from chatbot2k.utils.htmx import is_htmx_request
from chatbot2k.utils.htmx import trigger_toast
from chatbot2k.utils.public_url import get_public_base_url
from chatbot2k.utils.server_sent_events import change_events

router: Final = APIRouter(prefix="/stage")


def overlay_path(app_state: AppState, *, preview: bool = False) -> str:
    """The overlay's path with its key (for the preview: relative, so it works on any host)."""
    path: Final = f"/overlay?{OVERLAY_KEY_PARAMETER}={get_overlay_key(app_state.database)}"
    return path + "&preview=1" if preview else path


def layer_rows(state: StageLayersState) -> list[StageLayerRow]:
    """The layers as the page lists them: the top layer first."""
    count: Final = len(state.layers)
    return [
        StageLayerRow(
            id=layer.id,
            name=layer.name,
            is_visible=layer.is_visible,
            volume=layer.volume,
            is_muted=layer.is_muted,
            is_top=layer.position == count - 1,
            is_bottom=layer.position == 0,
            routed_kinds=[
                channel_label(MixerChannel(kind.value))
                for kind, layer_id in state.sound_routes.items()
                if layer_id == layer.id
            ],
        )
        for layer in reversed(state.layers)
    ]


def sound_route_rows(state: StageLayersState) -> list[StageSoundRouteRow]:
    return [
        StageSoundRouteRow(
            kind=kind.value,
            label=channel_label(MixerChannel(kind.value)),
            layer_id=state.sound_routes.get(kind),
        )
        for kind in SoundKind
    ]


def overlay_status_view(status: OverlayStatus) -> StageOverlayStatusView:
    renderers: Final = sorted({renderer.label for renderer in status.renderers})
    return StageOverlayStatusView(
        count=status.count,
        renderers=renderers,
        is_rendering_unavailable=status.is_rendering_unavailable,
        renderer_errors=list(status.renderer_errors),
    )


def _status(app_state: AppState) -> StageOverlayStatusView:
    return overlay_status_view(app_state.stage.status(app_state.overlay_event_queues))


@router.get("", name="admin_stage")
async def admin_stage(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    state: Final = load_stage_layers(app_state.database)
    context: Final = AdminStageContext(
        **common_context.model_dump(),
        active_page=AdminDashboardActivePage.STAGE,
        overlay_url=get_public_base_url(app_state.config) + overlay_path(app_state),
        preview_url=overlay_path(app_state, preview=True),
        overlay_status=_status(app_state),
        layers=layer_rows(state),
        sound_routes=sound_route_rows(state),
        max_layer_name_length=MAX_LAYER_NAME_LENGTH,
    )
    response: Final = templates.TemplateResponse(request=request, name="admin/stage.html", context=context.model_dump())
    # The page contains the overlay's key.
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@router.get("/status", name="admin_stage_status")
async def admin_stage_status(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """The connected overlays alone (reloaded whenever `admin_stage_status_changes` says so)."""
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/stage_status.html",
        context={"overlay_status": _status(app_state).model_dump()},
    )


@router.get("/status/changes", name="admin_stage_status_changes")
async def admin_stage_status_changes(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> Response:
    return change_events(request, app_state, [app_state.stage.changes])


def _layers_response(
    request: Request,
    templates: Jinja2Templates,
    state: StageLayersState,
    toast: Optional[Toast] = None,
) -> Response:
    """The layers and the sound routes (htmx), or back to the page."""
    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("admin_stage"), status_code=303)
    response: Final = templates.TemplateResponse(
        request=request,
        name="admin/partials/stage_layers.html",
        context={
            "layers": [row.model_dump() for row in layer_rows(state)],
            "sound_routes": [row.model_dump() for row in sound_route_rows(state)],
            "max_layer_name_length": MAX_LAYER_NAME_LENGTH,
        },
    )
    return response if toast is None else trigger_toast(response, toast)


def _layer_error(request: Request, error: LayerError) -> Response:
    if not is_htmx_request(request):
        raise HTTPException(status_code=422, detail=str(error))
    return htmx_error_response(str(error), status_code=422)


@router.post("/layers", name="add_stage_layer")
async def add_stage_layer(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    name: Annotated[str, Form()] = "",
) -> Response:
    try:
        state: Final = await add_layer(app_state, name)
    except LayerError as error:
        return _layer_error(request, error)
    return _layers_response(request, templates, state, Toast(kind=ToastKind.SUCCESS, message="Layer added."))


@router.post("/layers/{layer_id}/rename", name="rename_stage_layer")
async def rename_stage_layer(
    layer_id: int,
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    name: Annotated[str, Form()] = "",
) -> Response:
    try:
        state: Final = await rename_layer(app_state, layer_id, name)
    except LayerError as error:
        return _layer_error(request, error)
    return _layers_response(request, templates, state, Toast(kind=ToastKind.SUCCESS, message="Layer renamed."))


@router.post("/layers/{layer_id}/move", name="move_stage_layer")
async def move_stage_layer(
    layer_id: int,
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    direction: Annotated[str, Form()] = "",
) -> Response:
    """Moves a layer one step `up` (towards the top) or `down`."""
    if direction not in ("up", "down"):
        return _layer_error(request, LayerError("Move a layer up or down."))
    try:
        state: Final = await move_layer(app_state, layer_id, steps=1 if direction == "up" else -1)
    except LayerError as error:
        return _layer_error(request, error)
    return _layers_response(request, templates, state)


def _parse_bool(value: str) -> Optional[bool]:
    return {"true": True, "false": False}.get(value.lower())


@router.post("/layers/{layer_id}/visibility", name="set_stage_layer_visibility")
async def set_stage_layer_visibility(
    layer_id: int,
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    is_visible: Annotated[str, Form()] = "",
) -> Response:
    """Shows (`is_visible=true`) or hides a layer. A hidden layer also mutes its sounds."""
    visible: Final = _parse_bool(is_visible)
    if visible is None:
        return _layer_error(request, LayerError("Say whether the layer is visible (true or false)."))
    try:
        state: Final = await update_layer(app_state, layer_id, is_visible=visible)
    except LayerError as error:
        return _layer_error(request, error)
    return _layers_response(request, templates, state)


@router.post("/layers/{layer_id}/mute", name="set_stage_layer_mute")
async def set_stage_layer_mute(
    layer_id: int,
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    is_muted: Annotated[str, Form()] = "",
) -> Response:
    muted: Final = _parse_bool(is_muted)
    if muted is None:
        return _layer_error(request, LayerError("Say whether the layer is muted (true or false)."))
    try:
        state: Final = await update_layer(app_state, layer_id, is_muted=muted)
    except LayerError as error:
        return _layer_error(request, error)
    return _layers_response(request, templates, state)


@final
class _SetVolumeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Linear gain, 0.0 (off) to 1.0 (0 dB).
    volume: float


@router.post("/layers/{layer_id}/volume", name="set_stage_layer_volume")
async def set_stage_layer_volume(
    layer_id: int,
    request_data: _SetVolumeRequest,
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> Response:
    """Changes a layer's volume (sent by the volume control while it's dragged)."""
    try:
        await update_layer(app_state, layer_id, volume=request_data.volume)
    except LayerError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return Response(status_code=200)


@router.post("/layers/{layer_id}/delete", name="delete_stage_layer")
async def delete_stage_layer(
    layer_id: int,
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    try:
        state: Final = await delete_layer(app_state, layer_id)
    except LayerError as error:
        return _layer_error(request, error)
    response: Final = _layers_response(
        request, templates, state, Toast(kind=ToastKind.SUCCESS, message="Layer deleted.")
    )
    return close_dialogs(response) if is_htmx_request(request) else response


@router.post("/routes/{kind}", name="set_stage_sound_route")
async def set_stage_sound_route(
    kind: SoundKind,
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    layer_id: Annotated[str, Form()] = "",
) -> Response:
    """Routes a kind of sound to a layer (an empty `layer_id`: to no layer)."""
    try:
        state: Final = await route_sound(app_state, kind, int(layer_id) if layer_id.strip() else None)
    except ValueError as error:
        message: Final = str(error) if isinstance(error, LayerError) else "Choose a layer from the list."
        return _layer_error(request, LayerError(message))
    return _layers_response(request, templates, state)


@router.post("/key", name="rotate_overlay_key")
async def rotate_stage_overlay_key(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """Replaces the overlay's key: the old URL stops working, and connected overlays are disconnected."""
    await rotate_overlay_key(app_state)
    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("admin_stage"), status_code=303)
    response: Final = templates.TemplateResponse(
        request=request,
        name="admin/partials/stage_overlay_url.html",
        context={
            "overlay_url": get_public_base_url(app_state.config) + overlay_path(app_state),
            "preview_url": overlay_path(app_state, preview=True),
        },
    )
    response.headers["Cache-Control"] = "no-store"
    return trigger_toast(
        close_dialogs(response),
        Toast(
            kind=ToastKind.WARNING,
            title="New overlay key",
            message="The old overlay URL no longer works. Paste the new URL into the browser source in OBS.",
        ),
    )
