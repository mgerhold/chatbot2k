"""The layers of the Stage (#346): planes of the overlay, drawn from the bottom (position 0) to the top.

A layer shows the elements put on it (alerts, later widgets) and plays the sounds routed to it. Every layer has:

- a name (unique, case-insensitively, up to `MAX_LAYER_NAME_LENGTH` characters),
- its place in the order (z-order),
- whether it's visible: a hidden layer shows nothing and mutes its sounds, unless the broadcaster unmuted it while it
  was hidden (`plays_while_hidden`, #433: e.g. background music on a layer that shows nothing),
- a strip in the audio mixer (#435): the layers are the mixer's input channels. The layer's volume (linear gain, up
  to +6 dB) and mute are the strip's fader and mute; the strip also has an input gain, effects, solo, an icon, and
  feeds the master or a group (see `chatbot2k.mixer`): clip x clip volume -> layer strip -> (group) -> master.

Which layer a sound plays on depends on its kind (`StageSoundRoute`, the mixer's routing table, set on the mixer page
or the Stage page): e.g. TTS on a layer "Alerts". A kind without a route plays on no layer, straight into the master.
Elements from scripts (#347) show on the layer of the overlay's own sounds (`SoundKind.OVERLAY`) unless the script
names one; without a route, above every layer.

Every change is saved and sent to the connected overlays at once (`StageLayersEvent` for the renderer and `MixerEvent`
for the sound, each the whole state: they're small). An overlay that connects gets them after the mixer settings.
"""

from collections.abc import Mapping
from typing import TYPE_CHECKING
from typing import Final
from typing import Optional
from typing import final

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field

from chatbot2k.mixer import MAX_VOLUME
from chatbot2k.mixer import MixerError
from chatbot2k.mixer import SoundKind
from chatbot2k.mixer import check_icon
from chatbot2k.mixer import load_mixer_state
from chatbot2k.mixer import publish_mixer
from chatbot2k.mixer import validated_strip

if TYPE_CHECKING:
    from chatbot2k.app_state import AppState
    from chatbot2k.database.engine import Database

MAX_LAYER_NAME_LENGTH: Final = 40
# How many layers there can be (a page of layers is plenty; this keeps a runaway script or form from adding thousands).
MAX_LAYERS: Final = 50


@final
class LayerError(ValueError):
    """A change to the layers that isn't possible, with a message for the broadcaster."""


@final
class LayerState(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: int
    name: str
    # 0 at the bottom.
    position: int
    is_visible: bool
    # The fader of its strip in the mixer (#435), as linear gain: up to +6 dB.
    volume: float = Field(ge=0.0, le=MAX_VOLUME)
    # The broadcaster's own mute.
    is_muted: bool
    # Whether its sounds stay audible while it's hidden (set by unmuting it while it's hidden, #433).
    plays_while_hidden: bool = False

    @property
    def is_effectively_muted(self) -> bool:
        """Whether its sounds are silent: muted, or hidden (unless it plays while hidden)."""
        return self.is_muted or (not self.is_visible and not self.plays_while_hidden)

    @property
    def gain(self) -> float:
        """The gain the layer applies to its sounds: off while it's (effectively) muted."""
        return 0.0 if self.is_effectively_muted else self.volume


@final
class StageLayersState(BaseModel):
    """The layers (from the bottom to the top) and which layer each kind of sound plays on."""

    model_config = ConfigDict(frozen=True)

    layers: tuple[LayerState, ...] = ()
    # Only the kinds that are routed to a layer.
    sound_routes: dict[SoundKind, int] = Field(default_factory=dict[SoundKind, int])

    def layer(self, layer_id: int) -> Optional[LayerState]:
        return next((layer for layer in self.layers if layer.id == layer_id), None)

    def route(self, kind: SoundKind) -> Optional[LayerState]:
        """The layer the kind of sound plays on (`None`: no layer)."""
        layer_id: Final = self.sound_routes.get(kind)
        return None if layer_id is None else self.layer(layer_id)


@final
class StageLayersEvent(BaseModel):
    """Tells the overlay the layers and the sound routes (sent on every change and when an overlay connects)."""

    stage_layers: StageLayersState


def load_stage_layers(database: "Database") -> StageLayersState:
    layers: Final = tuple(
        LayerState(
            id=layer.id,
            name=layer.name,
            position=position,
            is_visible=layer.is_visible,
            volume=min(MAX_VOLUME, max(0.0, layer.volume)),
            is_muted=layer.is_muted,
            plays_while_hidden=layer.plays_while_hidden,
        )
        for position, layer in enumerate(database.get_stage_layers())
        if layer.id is not None
    )
    known: Final = {layer.id for layer in layers}
    routes: Final[dict[SoundKind, int]] = {}
    for route in database.get_stage_sound_routes():
        try:
            kind = SoundKind(route.sound_kind)
        except ValueError:
            # A kind of sound that no longer exists.
            continue
        if route.layer_id in known:
            routes[kind] = route.layer_id
    return StageLayersState(layers=layers, sound_routes=routes)


async def _publish(app_state: "AppState") -> StageLayersState:
    state: Final = load_stage_layers(app_state.database)
    await app_state.publish_overlay_event(StageLayersEvent(stage_layers=state))
    # The layers are the mixer's strips (#435).
    await publish_mixer(app_state)
    return state


def _clean_name(database: "Database", name: str, *, layer_id: Optional[int] = None) -> str:
    cleaned: Final = " ".join(name.split())
    if not cleaned:
        raise LayerError("Enter a name for the layer.")
    if len(cleaned) > MAX_LAYER_NAME_LENGTH:
        raise LayerError(f"A layer's name can have at most {MAX_LAYER_NAME_LENGTH} characters.")
    for layer in database.get_stage_layers():
        if layer.id != layer_id and layer.name.casefold() == cleaned.casefold():
            raise LayerError(f"There already is a layer called “{layer.name}”.")
    return cleaned


def _require_layer(database: "Database", layer_id: int) -> None:
    if database.get_stage_layer(layer_id) is None:
        raise LayerError("This layer doesn't exist (any more).")


async def add_layer(app_state: "AppState", name: str) -> StageLayersState:
    """Adds a layer on top of the others: visible, at full volume."""
    if len(app_state.database.get_stage_layers()) >= MAX_LAYERS:
        raise LayerError(f"There can be at most {MAX_LAYERS} layers.")
    app_state.database.add_stage_layer(_clean_name(app_state.database, name))
    return await _publish(app_state)


async def rename_layer(app_state: "AppState", layer_id: int, name: str) -> StageLayersState:
    _require_layer(app_state.database, layer_id)
    app_state.database.update_stage_layer(layer_id, name=_clean_name(app_state.database, name, layer_id=layer_id))
    return await _publish(app_state)


async def move_layer(app_state: "AppState", layer_id: int, *, steps: int) -> StageLayersState:
    """Moves a layer up (positive `steps`, towards the top) or down in the order, as far as it goes."""
    _require_layer(app_state.database, layer_id)
    ids: Final = [layer.id for layer in app_state.database.get_stage_layers() if layer.id is not None]
    index: Final = ids.index(layer_id)
    target: Final = max(0, min(len(ids) - 1, index + steps))
    ids.insert(target, ids.pop(index))
    app_state.database.reorder_stage_layers(ids)
    return await _publish(app_state)


async def set_layer_order(app_state: "AppState", layer_ids: list[int]) -> StageLayersState:
    """Puts the layers in this order, from the bottom to the top (every layer exactly once)."""
    existing: Final = sorted(layer.id for layer in app_state.database.get_stage_layers() if layer.id is not None)
    if sorted(layer_ids) != existing:
        raise LayerError("The order must list every layer exactly once.")
    app_state.database.reorder_stage_layers(layer_ids)
    return await _publish(app_state)


async def update_layer(
    app_state: "AppState",
    layer_id: int,
    *,
    is_visible: Optional[bool] = None,
    volume: Optional[float] = None,
    is_muted: Optional[bool] = None,
) -> StageLayersState:
    """Shows or hides a layer, or changes its volume (0.0 to +6 dB as linear gain) or its own mute (the mute button
    goes through `set_layer_muted`)."""
    _require_layer(app_state.database, layer_id)
    if volume is not None and not 0.0 <= volume <= MAX_VOLUME:
        raise LayerError("A layer's volume goes from 0.0 (off) to +6 dB.")
    app_state.database.update_stage_layer(layer_id, is_visible=is_visible, volume=volume, is_muted=is_muted)
    return await _publish(app_state)


async def set_layer_muted(app_state: "AppState", layer_id: int, *, is_muted: bool) -> StageLayersState:
    """The layer's mute button (#433). On a visible layer, it mutes or unmutes it. A hidden layer is muted by default:
    unmuting it makes its sounds audible while it stays hidden (`plays_while_hidden`), and muting it again goes back
    to that default (hidden means silent; it plays again once it's shown)."""
    layer: Final = load_stage_layers(app_state.database).layer(layer_id)
    if layer is None:
        raise LayerError("This layer doesn't exist (any more).")
    if layer.is_visible:
        app_state.database.update_stage_layer(layer_id, is_muted=is_muted)
    elif is_muted:
        app_state.database.update_stage_layer(layer_id, plays_while_hidden=False)
    else:
        app_state.database.update_stage_layer(layer_id, is_muted=False, plays_while_hidden=True)
    return await _publish(app_state)


async def update_layer_strip(app_state: "AppState", layer_id: int, changes: Mapping[str, object]) -> StageLayersState:
    """Changes the input gain, fader (volume), mute or solo of a layer's strip in the mixer (#435; validated: raises
    `ValidationError`). The mute works like the layer's mute button (`set_layer_muted`)."""
    layer: Final = load_mixer_state(app_state.database).layer(layer_id)
    if layer is None:
        raise LayerError("This layer doesn't exist (any more).")
    updated: Final = validated_strip(layer.strip, {key: value for key, value in changes.items() if key != "is_muted"})
    app_state.database.update_stage_layer(
        layer_id, input_gain_db=updated.input_gain_db, volume=updated.volume, is_soloed=updated.is_soloed
    )
    muted: Final = changes.get("is_muted")
    if isinstance(muted, bool):
        return await set_layer_muted(app_state, layer_id, is_muted=muted)
    return await _publish(app_state)


async def set_layer_icon(app_state: "AppState", layer_id: int, icon: str) -> StageLayersState:
    """The icon of the layer's strip in the mixer (#435)."""
    _require_layer(app_state.database, layer_id)
    try:
        checked: Final = check_icon(icon)
    except MixerError as error:
        raise LayerError(str(error)) from None
    app_state.database.update_stage_layer(layer_id, icon=checked)
    return await _publish(app_state)


async def set_layer_output(app_state: "AppState", layer_id: int, group_id: Optional[int]) -> StageLayersState:
    """Where the layer's strip goes: a group, or (`None`) the master (#435)."""
    _require_layer(app_state.database, layer_id)
    if group_id is None:
        app_state.database.update_stage_layer(layer_id, clear_group=True)
    else:
        state = load_mixer_state(app_state.database)
        group = state.group(group_id)
        if group is None:
            raise LayerError("This group doesn't exist (any more).")
        if not state.can_feed(layer_id, group_id):
            raise LayerError(f"Going into {group.name} would make a loop: its sound already comes back to this layer.")
        app_state.database.update_stage_layer(layer_id, group_id=group_id)
    return await _publish(app_state)


async def delete_layer(app_state: "AppState", layer_id: int) -> StageLayersState:
    """Deletes a layer (and its strip). The kinds of sound routed to it go straight to the master again."""
    if not app_state.database.delete_stage_layer(layer_id):
        raise LayerError("This layer doesn't exist (any more).")
    return await _publish(app_state)


async def route_sound(app_state: "AppState", kind: SoundKind, layer_id: Optional[int]) -> StageLayersState:
    """Routes a kind of sound to a layer (`None`: to no layer, straight to the master)."""
    if layer_id is not None:
        _require_layer(app_state.database, layer_id)
    app_state.database.set_stage_sound_route(kind.value, layer_id)
    return await _publish(app_state)
