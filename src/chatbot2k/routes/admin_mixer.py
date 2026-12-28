"""The audio mixer (#318, #392, #435): its page (strips like on a mixing desk: a strip per Stage layer, then the groups,
then the master; the routing table of the kinds of sound; the groups), the routes that change it, the test buttons and
the level meters. (The admin overview shows what's muted or soloed, and links to the page.)

The test buttons play something real where they can: a layer's button plays a sound of the first kind routed to it (a
random soundboard clip, a random entrance sound, a test sentence synthesized by the TTS engine, or an overlay sound).
A layer without routed sounds, a group, the master, or a failed synthesis play a short test tone through the strip.

Included in the admin router, so only the broadcaster can use it. Every change is saved and reaches the connected
overlays at once (see `chatbot2k.mixer`). The level meters (#385) come from the overlay (see `chatbot2k.meters`).
"""

import asyncio
import json
import random
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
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
from pydantic import ValidationError
from starlette.requests import Request
from starlette.responses import RedirectResponse
from starlette.responses import Response
from starlette.responses import StreamingResponse
from starlette.templating import Jinja2Templates

from chatbot2k.app_state import AppState
from chatbot2k.constants import RELATIVE_SOUNDBOARD_FILES_DIRECTORY
from chatbot2k.database.engine import Database
from chatbot2k.database.engine import placement_of
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_templates
from chatbot2k.mixer import EFFECT_DESCRIPTIONS
from chatbot2k.mixer import EFFECT_LABELS
from chatbot2k.mixer import MASTER
from chatbot2k.mixer import MASTER_ICON
from chatbot2k.mixer import MASTER_LABEL
from chatbot2k.mixer import MAX_EFFECTS
from chatbot2k.mixer import MAX_GROUP_NAME_LENGTH
from chatbot2k.mixer import MAX_GROUPS
from chatbot2k.mixer import MAX_SENDS
from chatbot2k.mixer import OUTPUT_MASTER
from chatbot2k.mixer import OUTPUT_NONE
from chatbot2k.mixer import STRIP_ICONS
from chatbot2k.mixer import EffectType
from chatbot2k.mixer import LayerStrip
from chatbot2k.mixer import MixerChannelState
from chatbot2k.mixer import MixerError
from chatbot2k.mixer import MixerState
from chatbot2k.mixer import MixerTestEvent
from chatbot2k.mixer import SoundKind
from chatbot2k.mixer import StripKind
from chatbot2k.mixer import add_effect
from chatbot2k.mixer import add_group
from chatbot2k.mixer import add_send
from chatbot2k.mixer import delete_group
from chatbot2k.mixer import kind_icon
from chatbot2k.mixer import kind_label
from chatbot2k.mixer import load_mixer_state
from chatbot2k.mixer import parse_strip_key
from chatbot2k.mixer import remove_effect
from chatbot2k.mixer import remove_send
from chatbot2k.mixer import rename_group
from chatbot2k.mixer import reorder_effects
from chatbot2k.mixer import set_group_icon
from chatbot2k.mixer import set_group_output
from chatbot2k.mixer import set_send_target
from chatbot2k.mixer import update_effect
from chatbot2k.mixer import update_group
from chatbot2k.mixer import update_master
from chatbot2k.mixer import update_send
from chatbot2k.models.overlay_event import OverlayEvent
from chatbot2k.models.soundboard_event import SoundboardEvent
from chatbot2k.models.tts_event import TtsEvent
from chatbot2k.stage.assets import asset_resolver
from chatbot2k.stage.layers import LayerError
from chatbot2k.stage.layers import route_sound
from chatbot2k.stage.layers import set_layer_icon
from chatbot2k.stage.layers import set_layer_output
from chatbot2k.stage.layers import update_layer_strip
from chatbot2k.tts.player import TtsError
from chatbot2k.tts.types import TtsLanguage
from chatbot2k.types.clip_placement import pick_of
from chatbot2k.types.template_contexts import AdminDashboardActivePage
from chatbot2k.types.template_contexts import AdminMixerContext
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.template_contexts import MixerChannelControl
from chatbot2k.types.template_contexts import MixerChoice
from chatbot2k.types.template_contexts import MixerGroupRow
from chatbot2k.types.template_contexts import MixerLayerOutputRow
from chatbot2k.types.template_contexts import MixerRouteRow
from chatbot2k.types.template_contexts import MixerSendControl
from chatbot2k.utils.desk_fader import SCALE
from chatbot2k.utils.desk_fader import db_position
from chatbot2k.utils.desk_fader import format_db
from chatbot2k.utils.desk_fader import gain_db
from chatbot2k.utils.htmx import Toast
from chatbot2k.utils.htmx import ToastKind
from chatbot2k.utils.htmx import close_dialogs
from chatbot2k.utils.htmx import htmx_error_response
from chatbot2k.utils.htmx import is_htmx_request
from chatbot2k.utils.htmx import trigger_toast
from chatbot2k.utils.sse import sse_encode

router: Final = APIRouter(prefix="/mixer")

# What the TTS test button reads out (one of them, at random).
TTS_TEST_SENTENCES: Final[tuple[tuple[str, TtsLanguage], ...]] = (
    ("This is a test of the text-to-speech channel.", TtsLanguage.ENGLISH),
    ("Testing, testing, one, two, three.", TtsLanguage.ENGLISH),
    ("Can you hear me? This is the TTS test.", TtsLanguage.ENGLISH),
    ("Das ist ein Test der Sprachausgabe.", TtsLanguage.GERMAN),
    ("Eins, zwei, drei, ist dieses Ding an?", TtsLanguage.GERMAN),
)


def _control(
    key: str, kind: StripKind, label: str, icon: str, strip: MixerChannelState, **extra: object
) -> MixerChannelControl:
    return MixerChannelControl.model_validate(
        {
            "channel": key,
            "kind": kind.value,
            "label": label,
            "icon": icon,
            "input_gain_db": strip.input_gain_db,
            "volume": strip.volume,
            "is_muted": strip.is_muted,
            "is_soloed": strip.is_soloed,
            "effects": list(strip.effects),
            "fader_position": db_position(gain_db(strip.volume)),
            "fader_label": format_db(gain_db(strip.volume)),
            "input_gain_label": format_db(strip.input_gain_db),
            **extra,
        }
    )


def _group_choices(state: MixerState, layer_id: int) -> list[MixerChoice]:
    """The groups a layer can go or send into, grayed out where that would loop (#398)."""
    return [
        MixerChoice(value=str(group.id), label=group.name, is_disabled=not state.can_feed(layer_id, group.id))
        for group in state.groups
    ]


def _output_choices(state: MixerState, group_id: int) -> list[MixerChoice]:
    """Where a group can go (#398): the master, none, or a side-chain target (grayed out where it would loop)."""
    return [
        MixerChoice(value=OUTPUT_MASTER, label="Master"),
        MixerChoice(value=OUTPUT_NONE, label="None"),
        *(
            MixerChoice(
                value=target.key,
                label=target.label,
                is_disabled=not state.can_output_to(group_id, target.key),
            )
            for target in state.side_chain_targets()
        ),
    ]


def _send_controls(state: MixerState, layer: LayerStrip) -> list[MixerSendControl]:
    group_names: Final = {group.id: group.name for group in state.groups}
    choices: Final = _group_choices(state, layer.id)
    return [
        MixerSendControl(
            id=send.id,
            group_id=send.group_id,
            group_name=group_names.get(send.group_id, "?"),
            level_db=send.level_db,
            is_on=send.is_on,
            tap=send.tap.value,
            target_choices=choices,
        )
        for send in layer.sends
    ]


def mixer_channel_controls(database: Database) -> list[MixerChannelControl]:
    """The strips in the order the mixer page shows them: the layers (the top one first), the groups, the master."""
    state: Final = load_mixer_state(database)
    layers: Final = [
        _control(
            layer.key,
            StripKind.LAYER,
            layer.name,
            layer.icon,
            layer.strip,
            is_muted=layer.strip.is_muted or layer.is_muted_while_hidden,
            is_hidden=not layer.is_visible,
            is_muted_while_hidden=layer.is_muted_while_hidden,
            group_id=layer.group_id,
            sources=[kind_label(kind) for kind in SoundKind if state.sound_routes.get(kind) == layer.id],
            group_choices=_group_choices(state, layer.id),
            sends=_send_controls(state, layer),
            send_choices=_group_choices(state, layer.id),
        )
        for layer in reversed(state.layers)
    ]
    groups: Final = [
        _control(
            group.key,
            StripKind.GROUP,
            group.name,
            group.icon,
            group.strip,
            output=group.output,
            output_choices=_output_choices(state, group.id),
        )
        for group in state.groups
    ]
    return [*layers, *groups, _control(MASTER, StripKind.MASTER, MASTER_LABEL, MASTER_ICON, state.master)]


def mixer_route_rows(state: MixerState) -> list[MixerRouteRow]:
    return [
        MixerRouteRow(
            kind=kind.value, label=kind_label(kind), icon=kind_icon(kind), layer_id=state.sound_routes.get(kind)
        )
        for kind in SoundKind
    ]


def _unprocessable(error: ValidationError | ValueError) -> HTTPException:
    if isinstance(error, ValidationError):
        return HTTPException(status_code=422, detail=error.errors(include_url=False, include_input=False))
    return HTTPException(status_code=422, detail=str(error))


def _strip_key(key: str) -> tuple[StripKind, Optional[int]]:
    """The strip of a URL: 404 if it isn't one, or the layer or group doesn't exist (any more)."""
    try:
        parsed: Final = parse_strip_key(key)
    except ValueError:
        raise HTTPException(status_code=404, detail="No such mixer strip") from None
    return parsed


def _require_strip(database: Database, key: str) -> tuple[StripKind, Optional[int]]:
    kind, number = _strip_key(key)
    if load_mixer_state(database).strip(key) is None:
        raise HTTPException(status_code=404, detail="This strip doesn't exist (any more).")
    return kind, number


def _render_page(
    request: Request, app_state: AppState, templates: Jinja2Templates, common_context: CommonContext
) -> Response:
    state: Final = load_mixer_state(app_state.database)
    group_names: Final = {group.id: group.name for group in state.groups}
    context: Final = AdminMixerContext(
        **common_context.model_dump(),
        active_page=AdminDashboardActivePage.MIXER,
        mixer_channels=mixer_channel_controls(app_state.database),
        fader_scale=[(tick.label, tick.position, tick.is_zero) for tick in SCALE],
        routes=mixer_route_rows(state),
        groups=[MixerGroupRow(id=group.id, name=group.name) for group in state.groups],
        layer_choices=[(layer.id, layer.name) for layer in reversed(state.layers)],
        layer_outputs=[
            MixerLayerOutputRow(
                id=layer.id,
                name=layer.name,
                group_name=group_names.get(layer.group_id) if layer.group_id is not None else None,
            )
            for layer in reversed(state.layers)
        ],
        strip_icons=list(STRIP_ICONS),
        max_group_name_length=MAX_GROUP_NAME_LENGTH,
        max_groups=MAX_GROUPS,
        effect_menu=[(kind.value, label, EFFECT_DESCRIPTIONS[kind]) for kind, label in EFFECT_LABELS.items()],
        effect_labels={kind.value: label for kind, label in EFFECT_LABELS.items()},
        max_effects=MAX_EFFECTS,
        max_sends=MAX_SENDS,
    )
    return templates.TemplateResponse(request=request, name="admin/mixer.html", context=context.model_dump())


@router.get("", name="admin_mixer")
async def admin_mixer(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    """The mixer page (#392, #435): strips like on a mixing desk, with the master on the right."""
    return _render_page(request, app_state, templates, common_context)


def _mixer_error(request: Request, error: ValueError) -> Response:
    if not is_htmx_request(request):
        raise HTTPException(status_code=422, detail=str(error))
    return htmx_error_response(str(error), status_code=422)


def _updated_page(
    request: Request,
    app_state: AppState,
    templates: Jinja2Templates,
    common_context: CommonContext,
    message: str,
) -> Response:
    """After adding, renaming or deleting a group (the desk gets, changes or loses a strip, #456): the page again.
    htmx takes the desk and the groups card out of it (`hx-select`), so the page updates in place."""
    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("admin_mixer"), status_code=303)
    response: Final = _render_page(request, app_state, templates, common_context)
    return trigger_toast(close_dialogs(response), Toast(kind=ToastKind.SUCCESS, message=message))


def _layer_ids(values: list[str]) -> list[int]:
    try:
        return [int(value) for value in values if value.strip()]
    except ValueError:
        raise MixerError("Choose layers from the list.") from None


# (The routes with fixed paths come before those of a strip: "/groups" isn't a strip.)


@router.post("/groups", name="add_mixer_group")
async def add_mixer_group(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    name: Annotated[str, Form()] = "",
    layer_ids: Annotated[Optional[list[str]], Form()] = None,
) -> Response:
    """Adds a group (the plus on the desk, #456); the chosen layers feed it right away."""
    try:
        group: Final = await add_group(app_state, name, _layer_ids(layer_ids or []))
    except MixerError as error:
        return _mixer_error(request, error)
    return _updated_page(request, app_state, templates, common_context, f"Added the group {group.name}.")


@router.post("/groups/{group_id}/rename", name="rename_mixer_group")
async def rename_mixer_group(
    group_id: int,
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    name: Annotated[str, Form()] = "",
) -> Response:
    try:
        state: Final = await rename_group(app_state, group_id, name)
    except MixerError as error:
        return _mixer_error(request, error)
    group: Final = state.group(group_id)
    return _updated_page(
        request, app_state, templates, common_context, f"Renamed the group to {group.name if group else name}."
    )


@router.post("/groups/{group_id}/delete", name="delete_mixer_group")
async def delete_mixer_group(
    group_id: int,
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    """Deletes a group (the X on its strip, #456); the layers that fed it feed the master again."""
    group: Final = load_mixer_state(app_state.database).group(group_id)
    try:
        await delete_group(app_state, group_id)
    except MixerError as error:
        return _mixer_error(request, error)
    return _updated_page(
        request,
        app_state,
        templates,
        common_context,
        f"Deleted the group {group.name}." if group is not None else "Deleted the group.",
    )


@router.post("/routes/{kind}", name="set_mixer_route")
async def set_mixer_route(
    kind: SoundKind,
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    layer_id: Annotated[str, Form()] = "",
) -> Response:
    """The routing table: sends a kind of sound to a layer (an empty `layer_id`: straight to the master)."""
    try:
        await route_sound(app_state, kind, int(layer_id) if layer_id.strip() else None)
    except ValueError as error:
        return _mixer_error(request, error if isinstance(error, LayerError) else LayerError("Choose a layer."))
    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("admin_mixer"), status_code=303)
    target: Final = load_mixer_state(app_state.database).route(kind)
    return trigger_toast(
        Response(status_code=200),
        Toast(
            kind=ToastKind.SUCCESS,
            message=f"{kind_label(kind)} goes to "
            + (f"the layer {target.name}." if target is not None else "the master.")
            + " (The strips show it after a reload.)",
        ),
    )


@final
class _SetChannelRequest(BaseModel):
    """The settings of a strip to change (the others stay). The ranges are those of `MixerChannelState`."""

    model_config = ConfigDict(extra="forbid")

    input_gain_db: Optional[float] = None
    # The fader, as linear gain.
    volume: Optional[float] = None
    is_muted: Optional[bool] = None
    is_soloed: Optional[bool] = None


@router.post("/{channel}", name="set_mixer_channel")
async def set_mixer_channel(
    channel: str,
    request_data: _SetChannelRequest,
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> Response:
    """Changes the input gain, fader, mute or solo of a strip (the master has no input gain and no solo)."""
    kind, number = _require_strip(app_state.database, channel)
    changes: Final = request_data.model_dump(exclude_none=True)
    try:
        match kind:
            case StripKind.MASTER:
                await update_master(app_state, changes)
            case StripKind.LAYER:
                await update_layer_strip(app_state, number or 0, changes)
            case StripKind.GROUP:
                await update_group(app_state, number or 0, changes)
    except (ValidationError, ValueError) as error:
        raise _unprocessable(error) from error
    return Response(status_code=200)


@router.post("/{channel}/effects", name="add_mixer_effect")
async def add_mixer_effect(
    channel: str,
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    effect_type: Annotated[str, Form(alias="type")] = "",
) -> Response:
    """Adds an effect to a strip's chain (#398; the "Add effect" menu): bypassed, with its default settings. The page
    swaps the desk, and opens the new effect's settings."""
    _require_strip(app_state.database, channel)
    try:
        kind: Final = EffectType(effect_type)
    except ValueError:
        return _mixer_error(request, MixerError("Choose an effect from the list."))
    try:
        _state, effect = await add_effect(app_state, channel, kind)
    except MixerError as error:
        return _mixer_error(request, error)
    response: Final = _updated_page(
        request, app_state, templates, common_context, f"Added {EFFECT_LABELS[kind]} (bypassed)."
    )
    if is_htmx_request(request):
        # (mixer-desk.js opens its settings once the desk is swapped.)
        response.headers["HX-Trigger-After-Settle"] = json.dumps(
            {"mixer-effect-added": {"key": f"{channel}/{effect.id}"}}
        )
    return response


@final
class _ReorderEffectsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Every effect of the strip, each once, in the new order.
    ids: list[int]


@router.post("/{channel}/effects/order", name="reorder_mixer_effects")
async def reorder_mixer_effects(
    channel: str,
    request_data: _ReorderEffectsRequest,
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> Response:
    """Puts a strip's effects into a new order (dragged on the mixer page, #398)."""
    _require_strip(app_state.database, channel)
    try:
        await reorder_effects(app_state, channel, request_data.ids)
    except MixerError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return Response(status_code=200)


@router.post("/{channel}/effects/{effect_id}", name="set_mixer_effect")
async def set_mixer_effect(
    channel: str,
    effect_id: int,
    request_data: dict[str, bool | float | str],
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> Response:
    """Changes settings of an effect, its bypass too (#386, #398; the others stay; the ranges are those of its
    settings model in `chatbot2k.mixer`). Sent by its settings (`frontend/components/effects.js`)."""
    _require_strip(app_state.database, channel)
    strip: Final = load_mixer_state(app_state.database).strip(channel)
    if strip is None or strip.effect(effect_id) is None:
        raise HTTPException(status_code=404, detail="This effect doesn't exist (any more).")
    try:
        await update_effect(app_state, channel, effect_id, request_data)
    except (ValidationError, MixerError) as error:
        raise _unprocessable(error) from error
    return Response(status_code=200)


@router.post("/{channel}/effects/{effect_id}/delete", name="remove_mixer_effect")
async def remove_mixer_effect(
    channel: str,
    effect_id: int,
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    """Removes an effect from a strip's chain (#398); the page swaps the desk."""
    _require_strip(app_state.database, channel)
    strip: Final = load_mixer_state(app_state.database).strip(channel)
    effect: Final = strip.effect(effect_id) if strip is not None else None
    try:
        await remove_effect(app_state, channel, effect_id)
    except MixerError as error:
        return _mixer_error(request, error)
    label: Final = EFFECT_LABELS[effect.type] if effect is not None else "the effect"
    return _updated_page(request, app_state, templates, common_context, f"Removed {label}.")


@router.post("/{channel}/icon", name="set_mixer_channel_icon")
async def set_mixer_channel_icon(
    channel: str,
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    icon: Annotated[str, Form()] = "",
) -> Response:
    """The icon of a layer's or group's strip (the icon picker on its nameplate)."""
    kind, number = _require_strip(app_state.database, channel)
    try:
        match kind:
            case StripKind.MASTER:
                raise MixerError("The master's icon can't be changed.")
            case StripKind.LAYER:
                await set_layer_icon(app_state, number or 0, icon)
            case StripKind.GROUP:
                await set_group_icon(app_state, number or 0, icon)
    except ValueError as error:
        return _mixer_error(request, error)
    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("admin_mixer"), status_code=303)
    return Response(status_code=204)


@router.post("/{channel}/output", name="set_mixer_channel_output")
async def set_mixer_channel_output(
    channel: str,
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    group_id: Annotated[str, Form()] = "",
    output: Annotated[str, Form()] = "",
) -> Response:
    """Where a strip goes: a layer into a group, or (an empty `group_id`) the master; a group (#398) to the master,
    nothing ("none") or a side-chain target (`output`: a compressor's effect key). Refused if it would loop. The page
    swaps the desk (the choices that would loop change)."""
    kind, number = _require_strip(app_state.database, channel)
    try:
        match kind:
            case StripKind.LAYER:
                await set_layer_output(app_state, number or 0, int(group_id) if group_id.strip() else None)
            case StripKind.GROUP:
                await set_group_output(app_state, number or 0, output.strip())
            case StripKind.MASTER:
                raise MixerError("The master always goes to the stream.")
    except ValueError as error:
        return _mixer_error(
            request, error if isinstance(error, (LayerError, MixerError)) else MixerError("Choose a group.")
        )
    return _updated_page(request, app_state, templates, common_context, "Changed the routing.")


def _require_layer_key(database: Database, channel: str) -> int:
    kind, number = _require_strip(database, channel)
    if kind != StripKind.LAYER or number is None:
        raise HTTPException(status_code=404, detail="Only layers have sends.")
    return number


def _send_key(channel: str, send_id: int) -> str:
    """The key of a send's settings popover (mixer-desk.js opens it after the desk is swapped)."""
    return f"{channel}/send-{send_id}"


def _with_open_popover(request: Request, response: Response, key: str) -> Response:
    if is_htmx_request(request):
        # (mixer-desk.js opens the popover once the desk is swapped.)
        response.headers["HX-Trigger-After-Settle"] = json.dumps({"mixer-effect-added": {"key": key}})
    return response


def _group_id(value: str) -> int:
    try:
        return int(value)
    except ValueError:
        raise MixerError("Choose a group.") from None


@router.post("/{channel}/sends", name="add_mixer_send")
async def add_mixer_send(
    channel: str,
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    group_id: Annotated[str, Form()] = "",
) -> Response:
    """Adds a send of a layer into a group (#398; the "Add send" menu): off, at 0 dB, before the fader. The page swaps
    the desk and opens the send's settings."""
    layer_id: Final = _require_layer_key(app_state.database, channel)
    try:
        state, send = await add_send(app_state, layer_id, _group_id(group_id))
    except MixerError as error:
        return _mixer_error(request, error)
    group: Final = state.group(send.group_id)
    response: Final = _updated_page(
        request, app_state, templates, common_context, f"Added a send to {group.name if group else 'the group'} (off)."
    )
    return _with_open_popover(request, response, _send_key(channel, send.id))


@router.post("/{channel}/sends/{send_id}", name="set_mixer_send")
async def set_mixer_send(
    channel: str,
    send_id: int,
    request_data: dict[str, bool | float | str],
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> Response:
    """Changes a send's level, on/off switch or tap (#398; JSON, sent by `frontend/components/effects.js`)."""
    layer_id: Final = _require_layer_key(app_state.database, channel)
    layer: Final = load_mixer_state(app_state.database).layer(layer_id)
    if layer is None or layer.send(send_id) is None:
        raise HTTPException(status_code=404, detail="This send doesn't exist (any more).")
    try:
        await update_send(app_state, layer_id, send_id, request_data)
    except (ValidationError, MixerError) as error:
        raise _unprocessable(error) from error
    return Response(status_code=200)


@router.post("/{channel}/sends/{send_id}/target", name="set_mixer_send_target")
async def set_mixer_send_target(
    channel: str,
    send_id: int,
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    group_id: Annotated[str, Form()] = "",
) -> Response:
    """The group a send goes into (#398; refused if it would loop). The page swaps the desk."""
    layer_id: Final = _require_layer_key(app_state.database, channel)
    try:
        await set_send_target(app_state, layer_id, send_id, _group_id(group_id))
    except MixerError as error:
        return _mixer_error(request, error)
    response: Final = _updated_page(request, app_state, templates, common_context, "Changed the send.")
    return _with_open_popover(request, response, _send_key(channel, send_id))


@router.post("/{channel}/sends/{send_id}/delete", name="remove_mixer_send")
async def remove_mixer_send(
    channel: str,
    send_id: int,
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    """Removes a send (#398); the page swaps the desk."""
    layer_id: Final = _require_layer_key(app_state.database, channel)
    try:
        await remove_send(app_state, layer_id, send_id)
    except MixerError as error:
        return _mixer_error(request, error)
    return _updated_page(request, app_state, templates, common_context, "Removed the send.")


@router.post("/{channel}/effects/{effect_id}/side-chain", name="set_mixer_effect_side_chain")
async def set_mixer_effect_side_chain(
    channel: str,
    effect_id: int,
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    is_side_chain_on: Annotated[str, Form()] = "",
) -> Response:
    """Switches a compressor's side-chain (#398): on, groups can be routed to it; off, the groups routed to it go to
    "none". The page swaps the desk (the groups' choices change) and opens the compressor's settings again."""
    _require_strip(app_state.database, channel)
    strip: Final = load_mixer_state(app_state.database).strip(channel)
    effect: Final = strip.effect(effect_id) if strip is not None else None
    if effect is None or effect.type != EffectType.COMPRESSOR:
        raise HTTPException(status_code=404, detail="This compressor doesn't exist (any more).")
    is_on: Final = is_side_chain_on.strip().lower() in ("on", "true", "1")
    try:
        await update_effect(app_state, channel, effect_id, {"is_side_chain_on": is_on})
    except (ValidationError, MixerError) as error:
        return _mixer_error(request, MixerError(str(error)))
    response: Final = _updated_page(
        request, app_state, templates, common_context, f"Side-chain {'on' if is_on else 'off'}."
    )
    return _with_open_popover(request, response, f"{channel}/{effect_id}")


@final
@dataclass(frozen=True)
class _TestSound:
    events: list[OverlayEvent]
    # Completes "Played … on the overlay."
    description: str
    # Why the test tone plays instead of something real (`None` if it doesn't).
    fallback_reason: str | None = None


def _clip_url(filename: str) -> str:
    return f"/{RELATIVE_SOUNDBOARD_FILES_DIRECTORY.as_posix()}/{filename}"


def _test_tone(key: str, label: str, fallback_reason: str | None = None) -> _TestSound:
    return _TestSound(
        events=[MixerTestEvent(mixer_test=key)],
        description=f"a test tone for {label}",
        fallback_reason=fallback_reason,
    )


async def _kind_test_sound(kind: SoundKind, key: str, label: str, app_state: AppState) -> _TestSound:
    """Something real of a kind of sound (it goes where the kind is routed), or the test tone through the strip."""
    match kind:
        case SoundKind.SOUNDBOARD:
            clips: Final = app_state.database.get_soundboard_commands()
            if not clips:
                return _test_tone(key, label, "There are no soundboard clips yet.")
            clip: Final = random.choice(clips)  # noqa: S311 # Not security-sensitive.
            return _TestSound(
                events=[
                    SoundboardEvent(
                        clip_url=_clip_url(clip.filename), volume=clip.volume, placement=pick_of(placement_of(clip))
                    )
                ],
                description=f"the soundboard clip !{clip.name}",
            )
        case SoundKind.ENTRANCE_SOUND:
            entrance_sounds: Final = app_state.database.get_all_entry_sounds()
            if not entrance_sounds:
                return _test_tone(key, label, "There are no entrance sounds yet.")
            entrance_sound: Final = random.choice(entrance_sounds)  # noqa: S311 # Not security-sensitive.
            return _TestSound(
                events=[
                    SoundboardEvent(
                        clip_url=_clip_url(entrance_sound.filename),
                        volume=1.0,
                        sound_kind=SoundKind.ENTRANCE_SOUND,
                        placement=pick_of(placement_of(entrance_sound)),
                    )
                ],
                description="a random entrance sound",
            )
        case SoundKind.TTS:
            text, language = random.choice(TTS_TEST_SENTENCES)  # noqa: S311 # Not security-sensitive.
            try:
                # Synthesized like a preview, so it doesn't go through (or show up in) the TTS queue. The overlay
                # still plays it after the TTS audio it is playing.
                preview: Final = await app_state.tts_player.preview(text, language=language)
            except TtsError:
                return _test_tone(key, label, "The TTS engine couldn't synthesize the test sentence.")
            if preview.failed or not preview.chunks:
                return _test_tone(key, label, "The TTS engine couldn't synthesize the test sentence.")
            return _TestSound(
                events=[TtsEvent(tts_audio_url=chunk.audio_url, volume=1.0) for chunk in preview.chunks],
                description=f'"{text}" (TTS)',
            )
        case SoundKind.OVERLAY:
            sounds: Final = asset_resolver(app_state.database).sounds()
            if not sounds:
                return _test_tone(key, label, "There are no sound assets yet.")
            sound: Final = random.choice(sounds)  # noqa: S311 # Not security-sensitive.
            return _TestSound(
                events=[SoundboardEvent(clip_url=sound.url, volume=1.0, sound_kind=SoundKind.OVERLAY)],
                description=f"the overlay sound '{sound.name}'",
            )


async def _test_sound(key: str, kind: StripKind, number: Optional[int], app_state: AppState) -> _TestSound:
    """What the test button of a strip plays: for a layer a sound of the first kind routed to it, else the tone."""
    state: Final = load_mixer_state(app_state.database)
    label: Final = state.strip_label(key)
    if kind != StripKind.LAYER:
        return _test_tone(key, label)
    routed: Final = [kind for kind in SoundKind if state.sound_routes.get(kind) == number]
    if not routed:
        return _test_tone(key, label)
    return await _kind_test_sound(routed[0], key, label, app_state)


@router.post("/{channel}/test", name="test_mixer_channel")
async def test_mixer_channel(
    channel: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> Response:
    """Plays something through the strip on the overlay (htmx; the answer only carries a toast)."""
    kind, number = _require_strip(app_state.database, channel)
    response: Final = Response(status_code=200)
    if not app_state.stage.overlay_count(app_state.overlay_event_queues):
        return trigger_toast(
            response,
            Toast(
                kind=ToastKind.WARNING,
                title="No overlay connected",
                message=(
                    "Add the overlay URL from the Stage page as a browser source in OBS (or open it in a browser) "
                    + "to hear the test sound."
                ),
            ),
        )
    test_sound: Final = await _test_sound(channel, kind, number, app_state)
    for event in test_sound.events:
        await app_state.publish_overlay_event(event)
    state: Final = load_mixer_state(app_state.database)
    is_silent: Final = state.is_silenced(channel)
    message: Final = (
        (f"{test_sound.fallback_reason} " if test_sound.fallback_reason is not None else "")
        + f"Played {test_sound.description} on the overlay."
        + (" It's muted (or hidden, or another strip is soloed), so you won't hear it." if is_silent else "")
    )
    return trigger_toast(
        response,
        Toast(kind=ToastKind.WARNING if is_silent else ToastKind.INFO, message=message),
    )


# At most this many snapshots a second per page: the overlay sends about 20 frames a second.
_METER_MIN_INTERVAL_SECONDS: Final = 0.05
# Without frames, a snapshot this often anyway, so the page notices an overlay that stopped sending levels.
_METER_IDLE_INTERVAL_SECONDS: Final = 0.5


@router.get("/meters", name="mixer_meters")
async def mixer_meters(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> StreamingResponse:
    """Server-sent events with the newest levels (a `MeterSnapshot`), for the meters of the mixer card. A slow page
    misses frames instead of getting a backlog: each snapshot is made when it's sent."""
    relay: Final = app_state.meter_relay

    def _snapshot() -> bytes:
        return sse_encode(
            relay.snapshot(overlays=app_state.stage.overlay_count(app_state.overlay_event_queues))
        ).encode("utf-8")

    async def _generate() -> AsyncIterator[bytes]:
        try:
            version = relay.changes.version
            sent_at = time.monotonic()
            yield _snapshot()
            while not app_state.is_shutting_down.is_set() and not await request.is_disconnected():
                await relay.changes.wait(since=version, timeout_seconds=_METER_IDLE_INTERVAL_SECONDS)
                remaining = _METER_MIN_INTERVAL_SECONDS - (time.monotonic() - sent_at)
                if remaining > 0:
                    await asyncio.sleep(remaining)
                version = relay.changes.version
                sent_at = time.monotonic()
                yield _snapshot()
        except asyncio.CancelledError:
            # The browser went away.
            pass

    return StreamingResponse(
        _generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
