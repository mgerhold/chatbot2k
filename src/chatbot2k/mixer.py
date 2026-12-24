"""The audio mixer (#318, #392, #435): channel strips like on a mixing desk.

The strips (#435):

- **Layers** of the Stage (#346) are the input channels: every layer has a strip. Its fader and mute are the layer's
  volume and mute on the Stage page (one setting, two places). A hidden layer is muted, unless it was unmuted while
  hidden (#433).
- **Groups** are buses: a layer feeds the master or one group; a group always feeds the master (never another group).
- The **master** gets the sum of everything.

The kinds of sound (`SoundKind`: soundboard, entrance sounds, TTS, the overlay's own sounds) are *sources*, not strips:
the routing table (`StageSoundRoute`, set on the mixer page or the Stage page) sends each kind to a layer. A kind
without a route goes straight to the master. The chain of a sound: clip × clip volume → layer strip → (group strip) →
master strip.

A strip is, in signal order: input gain → effect slots → fader → mute and solo. The effect slots are the same for every
strip and in a fixed order (`EFFECT_SLOTS`; for now only the limiter of #386). Every effect has a bypass switch, on by
default: nothing processes the sound unless it was switched on. The master has no input gain and no solo.

Solo ("solo in place"): while any layer or group is soloed, only these are heard: a soloed layer, every layer of a
soloed group, and a group that is soloed or has a soloed layer (so that layer can be heard through it). Sounds that go
straight to the master are silent then, too. The master is never silenced by a solo. Mute wins over solo.

The overlay mixes the sound itself (Web Audio API, see `templates/overlay.html`), so this works in OBS with "Control
audio via OBS" (#345); an overlay that seems to ignore the mixer is an old page (#382).

Strips are named by a key: "master", "layer-<id>" or "group-<id>" (the meters, the limiters and the overlay use it).
The settings are saved in the database: the master's in `MixerChannelSetting`, a layer's with the layer
(`StageLayer`), a group's with the group (`MixerGroup`), and every limiter in `LimiterSetting` (by key). Every change
is sent to the connected overlays at once (`MixerEvent`), so it also changes sounds that are playing; an overlay that
(re)connects gets the current state first.

To add a kind of sound: add it to `SoundKind`, `_KIND_LABELS` and `_KIND_ICONS`, and send the kind along with the
overlay event that plays the sound. To add an effect: add its settings model to `EffectSettings` and its type to
`EFFECT_SLOTS` (in signal order), a table for its settings, and its node to the overlay.
"""

import re
from collections.abc import Iterable
from collections.abc import Mapping
from enum import StrEnum
from typing import TYPE_CHECKING
from typing import Final
from typing import Literal
from typing import Optional
from typing import Self
from typing import final

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import model_validator

from chatbot2k.database.tables import LimiterSetting

if TYPE_CHECKING:
    from chatbot2k.app_state import AppState
    from chatbot2k.database.engine import Database


@final
class SoundKind(StrEnum):
    """A kind of sound that plays on the overlay. Routed to a layer, or straight to the master (#435)."""

    SOUNDBOARD = "soundboard"
    ENTRANCE_SOUND = "entrance_sound"
    TTS = "tts"
    # The overlay's own sounds (#347): 'sound_play' and the sound of videos in elements.
    OVERLAY = "overlay"


_KIND_LABELS: Final[dict[SoundKind, str]] = {
    SoundKind.SOUNDBOARD: "Soundboard",
    SoundKind.ENTRANCE_SOUND: "Entrance sounds",
    SoundKind.TTS: "TTS",
    SoundKind.OVERLAY: "Overlay",
}

# (Symbols in static/icons.svg.) Also the icons of the layers the migration of #435 made from the kinds' strips.
_KIND_ICONS: Final[dict[SoundKind, str]] = {
    SoundKind.SOUNDBOARD: "pads",
    SoundKind.ENTRANCE_SOUND: "entrance",
    SoundKind.TTS: "speaking-head",
    SoundKind.OVERLAY: "layers",
}


def kind_label(kind: SoundKind) -> str:
    return _KIND_LABELS[kind]


def kind_icon(kind: SoundKind) -> str:
    return _KIND_ICONS[kind]


# The key of the master strip.
MASTER: Final = "master"
MASTER_LABEL: Final = "Master"
MASTER_ICON: Final = "sliders"

# The icons a layer or group can have on its strip (symbols in static/icons.svg), in the order the picker shows them.
STRIP_ICONS: Final[tuple[str, ...]] = (
    "layers",
    "pads",
    "entrance",
    "speaking-head",
    "music",
    "mic",
    "bell",
    "gift",
    "star",
    "chat",
    "wave",
    "volume",
    "user",
    "queue",
    # More choices (#463).
    "headphones",
    "speaker",
    "radio",
    "disc",
    "activity",
    "zap",
    "video",
    "film",
    "camera",
    "image",
    "monitor",
    "cast",
    "gamepad",
    "bot",
    "users",
    "smile",
    "heart",
    "thumbs-up",
    "award",
    "crown",
    "target",
    "flag",
    "bookmark",
    "tag",
    "dollar",
    "trending-up",
    "clock",
    "alert",
    "shield",
    "eye",
    "code",
    "settings",
    "inbox",
    "book",
    "globe",
    "home",
    "sun",
    "moon",
    "cloud",
    "coffee",
)
DEFAULT_LAYER_ICON: Final = "layers"
DEFAULT_GROUP_ICON: Final = "queue"

MAX_GROUP_NAME_LENGTH: Final = 40
# How many groups there can be (a desk has a handful of buses).
MAX_GROUPS: Final = 16

# The fader goes up to +6 dB (as linear gain, like every volume).
MAX_FADER_DB: Final = 6.0
MAX_VOLUME: Final = 10.0 ** (MAX_FADER_DB / 20.0)
MIN_INPUT_GAIN_DB: Final = -24.0
MAX_INPUT_GAIN_DB: Final = 24.0


@final
class StripKind(StrEnum):
    MASTER = "master"
    LAYER = "layer"
    GROUP = "group"


_STRIP_KEY: Final = re.compile(r"^(?:master|(layer|group)-([1-9][0-9]{0,9}))$")
# A strip key, as the meters and the limiters use it.
STRIP_KEY_PATTERN: Final = _STRIP_KEY.pattern


def layer_key(layer_id: int) -> str:
    return f"layer-{layer_id}"


def group_key(group_id: int) -> str:
    return f"group-{group_id}"


def parse_strip_key(key: str) -> tuple[StripKind, Optional[int]]:
    """The kind of strip and its layer's or group's ID (`None` for the master). Raises `ValueError` for anything else
    (it doesn't check that the layer or group exists)."""
    match: Final = _STRIP_KEY.match(key)
    if match is None:
        raise ValueError(f"Not a mixer strip: {key!r}")
    if match.group(1) is None:
        return StripKind.MASTER, None
    return StripKind(match.group(1)), int(match.group(2))


@final
class EffectType(StrEnum):
    LIMITER = "limiter"


@final
class LimiterSettings(BaseModel):
    """The limiter of a strip (#386): its output never goes above the ceiling (plus the output gain). Bypassed (the
    default), the sound passes unchanged and without the lookahead delay."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    type: Literal[EffectType.LIMITER] = EffectType.LIMITER
    is_bypassed: bool = True
    # The limited signal never goes above it (dBFS).
    ceiling_db: float = Field(default=-1.0, ge=-30.0, le=0.0)
    # Makeup gain after limiting (dB).
    output_gain_db: float = Field(default=0.0, ge=0.0, le=12.0)
    # How fast the gain recovers after a peak.
    release_ms: float = Field(default=100.0, ge=10.0, le=1000.0)
    # How early peaks are seen: more is cleaner, but delays the sound a little more.
    lookahead_ms: float = Field(default=5.0, ge=1.0, le=10.0)


# The settings of any effect (a union discriminated by `type` once there are more).
type EffectSettings = LimiterSettings

# The effect slots of every strip, in signal order.
EFFECT_SLOTS: Final[tuple[EffectType, ...]] = (EffectType.LIMITER,)


def _default_effects() -> tuple[EffectSettings, ...]:
    return (LimiterSettings(),)


@final
class MixerChannelState(BaseModel):
    """The settings of a strip. One that was never changed is at 0 dB, not muted or soloed, and its effects are
    bypassed."""

    model_config = ConfigDict(frozen=True)

    input_gain_db: float = Field(default=0.0, ge=MIN_INPUT_GAIN_DB, le=MAX_INPUT_GAIN_DB)
    # The fader, as linear gain (0.0 is off).
    volume: float = Field(default=1.0, ge=0.0, le=MAX_VOLUME)
    is_muted: bool = False
    is_soloed: bool = False
    # One per slot of `EFFECT_SLOTS`, in that order.
    effects: tuple[EffectSettings, ...] = Field(default_factory=_default_effects)

    @model_validator(mode="after")
    def _check_effect_slots(self) -> Self:
        if tuple(effect.type for effect in self.effects) != EFFECT_SLOTS:
            raise ValueError(f"The effects must fill the slots {[slot.value for slot in EFFECT_SLOTS]} in order")
        return self

    @property
    def limiter(self) -> LimiterSettings:
        return next(effect for effect in self.effects if effect.type == EffectType.LIMITER)


@final
class LayerStrip(BaseModel):
    """The strip of a Stage layer."""

    model_config = ConfigDict(frozen=True)

    id: int
    name: str
    icon: str = DEFAULT_LAYER_ICON
    # 0 at the bottom (as on the Stage).
    position: int = 0
    # The group it feeds (`None`: the master).
    group_id: Optional[int] = None
    is_visible: bool = True
    # Unmuted while hidden (#433): its sounds play although it shows nothing.
    plays_while_hidden: bool = False
    # `strip.volume` and `strip.is_muted` are the layer's volume and (own) mute.
    strip: MixerChannelState = Field(default_factory=MixerChannelState)

    @property
    def key(self) -> str:
        return layer_key(self.id)

    @property
    def is_muted_while_hidden(self) -> bool:
        """Hidden and silent (its mute button shows it muted, grayed out)."""
        return not self.is_visible and (self.strip.is_muted or not self.plays_while_hidden)

    @property
    def is_effectively_muted(self) -> bool:
        """Muted, or hidden (unless it plays while hidden)."""
        return self.strip.is_muted or (not self.is_visible and not self.plays_while_hidden)


@final
class GroupStrip(BaseModel):
    """The strip of a group (a bus that layers feed)."""

    model_config = ConfigDict(frozen=True)

    id: int
    name: str
    icon: str = DEFAULT_GROUP_ICON
    position: int = 0
    strip: MixerChannelState = Field(default_factory=MixerChannelState)

    @property
    def key(self) -> str:
        return group_key(self.id)


@final
class MixerState(BaseModel):
    """Every strip, and where each kind of sound goes."""

    model_config = ConfigDict(frozen=True)

    master: MixerChannelState = Field(default_factory=MixerChannelState)
    # From the bottom to the top (the Stage's order).
    layers: tuple[LayerStrip, ...] = ()
    # In their order on the desk.
    groups: tuple[GroupStrip, ...] = ()
    # Only the kinds that are routed to a layer; the others go straight to the master.
    sound_routes: dict[SoundKind, int] = Field(default_factory=dict[SoundKind, int])

    def layer(self, layer_id: int) -> Optional[LayerStrip]:
        return next((layer for layer in self.layers if layer.id == layer_id), None)

    def group(self, group_id: int) -> Optional[GroupStrip]:
        return next((group for group in self.groups if group.id == group_id), None)

    def route(self, kind: SoundKind) -> Optional[LayerStrip]:
        """The layer a kind of sound goes to (`None`: straight to the master)."""
        layer_id: Final = self.sound_routes.get(kind)
        return None if layer_id is None else self.layer(layer_id)

    def group_of(self, layer: LayerStrip) -> Optional[GroupStrip]:
        return None if layer.group_id is None else self.group(layer.group_id)

    def strip(self, key: str) -> Optional[MixerChannelState]:
        """The settings of a strip (`None`: no such strip)."""
        kind, number = parse_strip_key(key)
        if kind == StripKind.MASTER:
            return self.master
        found: Final = (self.layer if kind == StripKind.LAYER else self.group)(number or 0)
        return None if found is None else found.strip

    @property
    def is_any_soloed(self) -> bool:
        return any(layer.strip.is_soloed for layer in self.layers) or any(
            group.strip.is_soloed for group in self.groups
        )

    def _is_layer_heard_in_solo(self, layer: LayerStrip) -> bool:
        group: Final = self.group_of(layer)
        return layer.strip.is_soloed or (group is not None and group.strip.is_soloed)

    def _is_group_heard_in_solo(self, group: GroupStrip) -> bool:
        return group.strip.is_soloed or any(
            layer.strip.is_soloed for layer in self.layers if layer.group_id == group.id
        )

    def is_silenced(self, key: str) -> bool:
        """Whether the strip can't be heard because of a mute (its own, its group's, the master's), hiding (layers) or
        a solo."""
        if self.master.is_muted:
            return True
        kind, number = parse_strip_key(key)
        if kind == StripKind.MASTER:
            return False
        if kind == StripKind.GROUP:
            group: Final = self.group(number or 0)
            if group is None:
                return True
            return group.strip.is_muted or (self.is_any_soloed and not self._is_group_heard_in_solo(group))
        layer: Final = self.layer(number or 0)
        if layer is None:
            return True
        layer_group: Final = self.group_of(layer)
        if layer.is_effectively_muted or (layer_group is not None and layer_group.strip.is_muted):
            return True
        return self.is_any_soloed and not self._is_layer_heard_in_solo(layer)

    def is_kind_silenced(self, kind: SoundKind) -> bool:
        """Whether a kind of sound can't be heard: its layer is silenced, or (without a route) the master is muted or
        something is soloed."""
        layer: Final = self.route(kind)
        if layer is not None:
            return self.is_silenced(layer.key)
        return self.master.is_muted or self.is_any_soloed

    def strip_label(self, key: str) -> str:
        kind, number = parse_strip_key(key)
        if kind == StripKind.MASTER:
            return MASTER_LABEL
        found: Final = (self.layer if kind == StripKind.LAYER else self.group)(number or 0)
        return found.name if found is not None else key


@final
class MixerEvent(BaseModel):
    """Tells the overlay the current settings of the mixer (sent on every change and when an overlay connects)."""

    mixer: MixerState


@final
class MixerTestEvent(BaseModel):
    """Tells the overlay to play a short test tone through a strip (its key; for the "Test" buttons of the mixer)."""

    mixer_test: str


@final
class MixerError(ValueError):
    """A change to the mixer that isn't possible, with a message for the broadcaster."""


def _strip(
    limiters: Mapping[str, LimiterSettings],
    key: str,
    *,
    input_gain_db: float = 0.0,
    volume: float = 1.0,
    is_muted: bool = False,
    is_soloed: bool = False,
) -> MixerChannelState:
    return MixerChannelState(
        input_gain_db=min(MAX_INPUT_GAIN_DB, max(MIN_INPUT_GAIN_DB, input_gain_db)),
        volume=min(MAX_VOLUME, max(0.0, volume)),
        is_muted=is_muted,
        is_soloed=is_soloed and key != MASTER,
        effects=(limiters.get(key, LimiterSettings()),),
    )


def load_mixer_state(database: "Database") -> MixerState:
    limiters: Final = {
        setting.channel: LimiterSettings.model_validate(setting.model_dump(exclude={"channel"}))
        for setting in database.get_limiter_settings()
    }
    master_setting: Final = next(
        (setting for setting in database.get_mixer_channel_settings() if setting.channel == MASTER), None
    )
    master: Final = (
        _strip(limiters, MASTER)
        if master_setting is None
        else _strip(limiters, MASTER, volume=master_setting.volume, is_muted=master_setting.is_muted)
    )
    groups: Final = tuple(
        GroupStrip(
            id=group.id,
            name=group.name,
            icon=group.icon,
            position=position,
            strip=_strip(
                limiters,
                group_key(group.id),
                input_gain_db=group.input_gain_db,
                volume=group.volume,
                is_muted=group.is_muted,
                is_soloed=group.is_soloed,
            ),
        )
        for position, group in enumerate(database.get_mixer_groups())
        if group.id is not None
    )
    group_ids: Final = {group.id for group in groups}
    layers: Final = tuple(
        LayerStrip(
            id=layer.id,
            name=layer.name,
            icon=layer.icon,
            position=position,
            group_id=layer.group_id if layer.group_id in group_ids else None,
            is_visible=layer.is_visible,
            plays_while_hidden=layer.plays_while_hidden,
            strip=_strip(
                limiters,
                layer_key(layer.id),
                input_gain_db=layer.input_gain_db,
                volume=layer.volume,
                is_muted=layer.is_muted,
                is_soloed=layer.is_soloed,
            ),
        )
        for position, layer in enumerate(database.get_stage_layers())
        if layer.id is not None
    )
    layer_ids: Final = {layer.id for layer in layers}
    routes: Final[dict[SoundKind, int]] = {}
    for route in database.get_stage_sound_routes():
        try:
            kind = SoundKind(route.sound_kind)
        except ValueError:
            # A kind of sound that no longer exists.
            continue
        if route.layer_id in layer_ids:
            routes[kind] = route.layer_id
    return MixerState(master=master, layers=layers, groups=groups, sound_routes=routes)


async def publish_mixer(app_state: "AppState") -> MixerState:
    """Sends the current state to the connected overlays."""
    state: Final = load_mixer_state(app_state.database)
    await app_state.publish_overlay_event(MixerEvent(mixer=state))
    return state


def validated_strip(current: MixerChannelState, changes: Mapping[str, object]) -> MixerChannelState:
    """The strip with the changes to its input gain, fader, mute or solo (validated: raises `ValidationError`)."""
    return MixerChannelState.model_validate({**current.model_dump(exclude={"effects"}), **changes})


async def update_master(app_state: "AppState", changes: Mapping[str, object]) -> MixerState:
    """Saves changes to the master's fader or mute (it has no input gain and no solo: `ValueError`)."""
    if changes.get("input_gain_db", 0.0) != 0.0 or changes.get("is_soloed", False) is not False:
        raise ValueError("The master has no input gain and no solo")
    updated: Final = validated_strip(load_mixer_state(app_state.database).master, changes)
    app_state.database.store_mixer_channel_setting(channel=MASTER, volume=updated.volume, is_muted=updated.is_muted)
    return await publish_mixer(app_state)


def _require_group(state: MixerState, group_id: int) -> GroupStrip:
    group: Final = state.group(group_id)
    if group is None:
        raise MixerError("This group doesn't exist (any more).")
    return group


async def update_group(app_state: "AppState", group_id: int, changes: Mapping[str, object]) -> MixerState:
    """Saves changes to a group's input gain, fader, mute or solo (validated: raises `ValidationError`)."""
    group: Final = _require_group(load_mixer_state(app_state.database), group_id)
    updated: Final = validated_strip(group.strip, changes)
    app_state.database.update_mixer_group(
        group_id,
        input_gain_db=updated.input_gain_db,
        volume=updated.volume,
        is_muted=updated.is_muted,
        is_soloed=updated.is_soloed,
    )
    return await publish_mixer(app_state)


async def update_limiter(app_state: "AppState", key: str, changes: Mapping[str, object]) -> MixerState:
    """Saves the changed settings of a strip's limiter (validated: `LimiterSettings` raises `ValidationError`; an
    unknown strip: `MixerError`) and sends the new state to the connected overlays."""
    strip: Final = load_mixer_state(app_state.database).strip(key)
    if strip is None:
        raise MixerError("This strip doesn't exist (any more).")
    settings: Final = LimiterSettings.model_validate({**strip.limiter.model_dump(), **changes})
    app_state.database.store_limiter_setting(LimiterSetting(channel=key, **settings.model_dump(exclude={"type"})))
    return await publish_mixer(app_state)


def check_icon(icon: str) -> str:
    if icon not in STRIP_ICONS:
        raise MixerError("Choose one of the icons.")
    return icon


def _clean_group_name(database: "Database", name: str, *, group_id: Optional[int] = None) -> str:
    cleaned: Final = " ".join(name.split())
    if not cleaned:
        raise MixerError("Enter a name for the group.")
    if len(cleaned) > MAX_GROUP_NAME_LENGTH:
        raise MixerError(f"A group's name can have at most {MAX_GROUP_NAME_LENGTH} characters.")
    for group in database.get_mixer_groups():
        if group.id != group_id and group.name.casefold() == cleaned.casefold():
            raise MixerError(f"There already is a group called “{group.name}”.")
    return cleaned


async def add_group(app_state: "AppState", name: str, layer_ids: Iterable[int] = ()) -> GroupStrip:
    """Adds a group after the others (at 0 dB, its effects bypassed). The layers `layer_ids` feed it right away (#456),
    also those that fed another group so far."""
    if len(app_state.database.get_mixer_groups()) >= MAX_GROUPS:
        raise MixerError(f"There can be at most {MAX_GROUPS} groups.")
    cleaned: Final = _clean_group_name(app_state.database, name)
    existing_layers: Final = {layer.id for layer in load_mixer_state(app_state.database).layers}
    fed_by: Final = sorted(set(layer_ids))
    if any(layer_id not in existing_layers for layer_id in fed_by):
        raise MixerError("One of the chosen layers doesn't exist (any more).")
    group_id: Final = app_state.database.add_mixer_group(cleaned, icon=DEFAULT_GROUP_ICON).id
    if group_id is None:
        raise MixerError("The group couldn't be added.")
    for layer_id in fed_by:
        app_state.database.update_stage_layer(layer_id, group_id=group_id)
    group: Final = (await publish_mixer(app_state)).group(group_id)
    if group is None:
        raise MixerError("The group couldn't be added.")
    return group


async def rename_group(app_state: "AppState", group_id: int, name: str) -> MixerState:
    _require_group(load_mixer_state(app_state.database), group_id)
    app_state.database.update_mixer_group(group_id, name=_clean_group_name(app_state.database, name, group_id=group_id))
    return await publish_mixer(app_state)


async def set_group_icon(app_state: "AppState", group_id: int, icon: str) -> MixerState:
    _require_group(load_mixer_state(app_state.database), group_id)
    app_state.database.update_mixer_group(group_id, icon=check_icon(icon))
    return await publish_mixer(app_state)


async def delete_group(app_state: "AppState", group_id: int) -> MixerState:
    """Deletes a group; the layers that fed it feed the master again."""
    if not app_state.database.delete_mixer_group(group_id):
        raise MixerError("This group doesn't exist (any more).")
    return await publish_mixer(app_state)
