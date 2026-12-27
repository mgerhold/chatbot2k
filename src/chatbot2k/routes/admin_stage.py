"""The Stage page (#346): the overlay URL and its key, the OBS setup, the connected overlays, a live preview, and the
layers with their sound routes. The home for everything the overlay shows and plays (the mixer, and later alerts and
widgets; the assets have their own page, `admin_assets`).

Included in the admin router, so only the broadcaster can use it. The forms are sent with htmx and answered with the
updated part of the page; without JavaScript they redirect back to the page.
"""

import asyncio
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
from chatbot2k.mixer import SoundKind
from chatbot2k.mixer import kind_label
from chatbot2k.stage.animations import AnimationPhase
from chatbot2k.stage.animations import UnknownAnimationError
from chatbot2k.stage.animations import animation_names
from chatbot2k.stage.animations import parse_animation
from chatbot2k.stage.assets import asset_resolver
from chatbot2k.stage.elements import ElementError
from chatbot2k.stage.elements import find_element
from chatbot2k.stage.elements import hide_element
from chatbot2k.stage.elements import load_persistent_elements
from chatbot2k.stage.elements import show_element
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
from chatbot2k.stage.layers import set_layer_muted
from chatbot2k.stage.layers import update_layer
from chatbot2k.stage.overlay_key import OVERLAY_KEY_PARAMETER
from chatbot2k.stage.overlay_key import get_overlay_key
from chatbot2k.stage.overlay_key import rotate_overlay_key
from chatbot2k.stage.templates import BUILTIN_TEMPLATES
from chatbot2k.stage.templates import MAX_TEXT_LENGTH
from chatbot2k.stage.templates import TemplateError
from chatbot2k.stage.templates import fill_template
from chatbot2k.stage.templates import require_template
from chatbot2k.stage.templates import stored_templates
from chatbot2k.types.template_contexts import AdminDashboardActivePage
from chatbot2k.types.template_contexts import AdminStageContext
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.template_contexts import StageElementRow
from chatbot2k.types.template_contexts import StageElementsView
from chatbot2k.types.template_contexts import StageLayerRow
from chatbot2k.types.template_contexts import StageOverlayStatusView
from chatbot2k.types.template_contexts import StageSoundRouteRow
from chatbot2k.types.template_contexts import StageTemplateRow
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


# Shown instead of the key until "Reveal" is pressed (#430): its length doesn't depend on the key's.
_MASKED_KEY: Final = "\u2022" * 12


def masked_overlay_url(app_state: AppState) -> str:
    """The overlay's full URL with its key masked, as the Stage page shows it by default (#430)."""
    return f"{get_public_base_url(app_state.config)}/overlay?{OVERLAY_KEY_PARAMETER}={_MASKED_KEY}"


def layer_rows(state: StageLayersState) -> list[StageLayerRow]:
    """The layers as the page lists them: the top layer first."""
    count: Final = len(state.layers)
    return [
        StageLayerRow(
            id=layer.id,
            name=layer.name,
            is_visible=layer.is_visible,
            volume=layer.volume,
            is_muted=layer.is_effectively_muted,
            is_muted_while_hidden=not layer.is_visible and layer.is_effectively_muted,
            is_top=layer.position == count - 1,
            is_bottom=layer.position == 0,
            routed_kinds=[kind_label(kind) for kind, layer_id in state.sound_routes.items() if layer_id == layer.id],
        )
        for layer in reversed(state.layers)
    ]


def sound_route_rows(state: StageLayersState) -> list[StageSoundRouteRow]:
    return [
        StageSoundRouteRow(
            kind=kind.value,
            label=kind_label(kind),
            layer_id=state.sound_routes.get(kind),
            help=(
                "Sounds of scripts ('sound_play') and of videos in elements. Elements from scripts show on this layer, "
                + "too, unless the script names another."
                if kind == SoundKind.OVERLAY
                else None
            ),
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


def template_rows(app_state: AppState) -> list[StageTemplateRow]:
    """The built-in templates, then the stored ones (#578)."""
    return [
        StageTemplateRow(
            name=template.name, description=template.description, duration_seconds=template.duration_ms / 1000.0
        )
        for template in [*BUILTIN_TEMPLATES, *stored_templates(app_state.database)]
    ]


def elements_view(app_state: AppState) -> StageElementsView:
    names: Final = {layer.id: layer.name for layer in load_stage_layers(app_state.database).layers}
    persistent: Final = load_persistent_elements(app_state.database)
    persistent_ids: Final = {element.id for element in persistent}
    return StageElementsView(
        persistent=[
            StageElementRow(
                id=element.id,
                template=element.template,
                text=element.text,
                layer_name=None if element.layer_id is None else names.get(element.layer_id),
            )
            for element in persistent
        ],
        showing_count=sum(1 for element_id in app_state.stage.elements if element_id not in persistent_ids),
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
        masked_overlay_url=masked_overlay_url(app_state),
        preview_url=overlay_path(app_state, preview=True),
        overlay_status=_status(app_state),
        layers=layer_rows(state),
        sound_routes=sound_route_rows(state),
        max_layer_name_length=MAX_LAYER_NAME_LENGTH,
        templates=template_rows(app_state),
        enter_animations=animation_names(AnimationPhase.ENTER),
        max_text_length=MAX_TEXT_LENGTH,
        elements=elements_view(app_state),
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
            # The Elements card's layer list follows (#433).
            "oob_layer_options": True,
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
    """Shows (`is_visible=true`) or hides a layer. A hidden layer also mutes its sounds (unless it was unmuted while
    hidden, #433)."""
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
    """Mutes or unmutes a layer. A hidden layer is muted by default; unmuting it plays its sounds while it stays hidden
    (#433)."""
    muted: Final = _parse_bool(is_muted)
    if muted is None:
        return _layer_error(request, LayerError("Say whether the layer is muted (true or false)."))
    try:
        state: Final = await set_layer_muted(app_state, layer_id, is_muted=muted)
    except LayerError as error:
        return _layer_error(request, error)
    return _layers_response(request, templates, state)


@final
class _SetVolumeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Linear gain, 0.0 (off) to +6 dB (the fader of the layer's strip in the mixer, #435).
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
            "masked_overlay_url": masked_overlay_url(app_state),
            "preview_url": overlay_path(app_state, preview=True),
            # The preview needs the new key, too.
            "oob_preview": True,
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


# The test elements' timers (kept, so they aren't garbage-collected while they wait).
_test_timers: Final[set[asyncio.Task[None]]] = set()


async def _hide_later(app_state: AppState, element_id: str, seconds: float) -> None:
    await asyncio.sleep(seconds)
    shown: Final = find_element(app_state, element_id)
    if shown is not None and not shown.is_persistent:
        await hide_element(app_state, element_id)


@router.get("/elements", name="admin_stage_elements")
async def admin_stage_elements(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """The elements on the overlay alone (reloaded whenever `admin_stage_status_changes` says so)."""
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/stage_elements.html",
        context={"elements": elements_view(app_state).model_dump()},
    )


@router.post("/elements/test", name="test_stage_template")
async def test_stage_template(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    template: Annotated[str, Form()] = "",
    text: Annotated[str, Form()] = "",
    animation: Annotated[str, Form()] = "",
    layer_id: Annotated[str, Form()] = "",
) -> Response:
    """Shows an element on the overlay like a script would, and lets it leave after its template's duration."""
    try:
        chosen: Final = require_template(template, app_state.database)
        enter: Final = parse_animation(animation or chosen.enter, AnimationPhase.ENTER)
        layer: Final = _layer_choice(app_state, layer_id)
        filled: Final = fill_template(chosen, text, asset_resolver(app_state.database))
        shown: Final = await show_element(
            app_state,
            template=chosen,
            root=filled.root,
            text=text,
            enter=enter,
            exit=parse_animation(chosen.exit, AnimationPhase.EXIT),
            layer_id=layer,
            sounds=filled.sounds,
        )
    except (TemplateError, ElementError, UnknownAnimationError, LayerError) as error:
        if not is_htmx_request(request):
            raise HTTPException(status_code=422, detail=str(error)) from error
        return htmx_error_response(str(error), status_code=422)
    timer: Final = asyncio.create_task(_hide_later(app_state, shown.element.id, shown.remaining_seconds()))
    _test_timers.add(timer)
    timer.add_done_callback(_test_timers.discard)
    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("admin_stage"), status_code=303)
    connected: Final = app_state.stage.overlay_count(app_state.overlay_event_queues) > 0
    missing: Final = f" {' '.join(filled.warnings)}" if filled.warnings else ""
    toast: Final = (
        Toast(
            kind=ToastKind.WARNING if missing else ToastKind.SUCCESS,
            message=f"Showing “{chosen.name}” on the overlay.{missing}",
        )
        if connected
        else Toast(
            kind=ToastKind.WARNING, message=f"No overlay is connected, so it only shows in the preview.{missing}"
        )
    )
    return trigger_toast(Response(status_code=204), toast)


def _layer_choice(app_state: AppState, layer_id: str) -> Optional[int]:
    """The test form's layer: '' for the layer of the overlay's sounds, else a layer's ID."""
    if not layer_id:
        route: Final = load_stage_layers(app_state.database).route(SoundKind.OVERLAY)
        return None if route is None else route.id
    try:
        parsed: Final = int(layer_id)
    except ValueError:
        raise LayerError("This layer doesn't exist (any more).") from None
    if load_stage_layers(app_state.database).layer(parsed) is None:
        raise LayerError("This layer doesn't exist (any more).")
    return parsed


@router.post("/elements/{element_id}/remove", name="remove_stage_element")
async def remove_stage_element(
    element_id: str,
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """Removes a persistent element (it leaves with its exit animation)."""
    removed: Final = await hide_element(app_state, element_id)
    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("admin_stage"), status_code=303)
    response: Final = templates.TemplateResponse(
        request=request,
        name="admin/partials/stage_elements.html",
        context={"elements": elements_view(app_state).model_dump()},
    )
    toast: Final = (
        Toast(kind=ToastKind.SUCCESS, message="Element removed.")
        if removed
        else Toast(kind=ToastKind.INFO, message="This element was already gone.")
    )
    return trigger_toast(response, toast)
