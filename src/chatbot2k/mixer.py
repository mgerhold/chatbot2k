"""The audio mixer (#318, #392, #435): channel strips like on a mixing desk.

The strips (#435):

- **Layers** of the Stage (#346) are the input channels: every layer has a strip. Its fader and mute are the layer's
  volume and mute on the Stage page (one setting, two places). A hidden layer is muted, unless it was unmuted while
  hidden (#433).
- **Groups** are buses: a layer feeds the master or one group; a group feeds the master (never another group), a
  side-chain target, or nothing.
- The **master** gets the sum of everything.

Sends and side-chains (#398, decided 2026-12-27/28): a layer has up to `MAX_SENDS` sends, each into a group (only groups
are targets; several sends may go into the same group). A send has a level, an on/off switch, and taps the layer before
or after its fader; it ignores the layer's mute and solo. Groups have no sends. A compressor with its side-chain on is a
**side-chain target**: a group whose output is set to it isn't heard, its signal drives the compressor instead of the
compressor's own input (ducking). Several groups may key one target (their signals add up). Routing that would loop
(a group keying a compressor on a strip whose sound flows into that group) is refused (`MixerState.would_loop`); the
mixer page grays those choices out. When a group's target disappears (the compressor removed, its side-chain off, its
strip deleted), the group's output becomes "none" (silent).

The kinds of sound (`SoundKind`: soundboard, entrance sounds, TTS, the overlay's own sounds) are *sources*, not strips:
the routing table (`StageSoundRoute`, set on the mixer page or the Stage page) sends each kind to a layer. A kind
without a route goes straight to the master. The chain of a sound: clip × clip volume → layer strip → (group strip) →
master strip.

A strip is, in signal order: input gain → effect chain → fader → mute and solo. The chain (#398) is a free list: the
broadcaster adds effects of any type (`EffectType`, each type as often as wanted, on the master too), removes them and
puts them in any order. A strip that was never changed has one limiter (#386). Every effect has a bypass switch, on by
default: nothing processes the sound unless it was switched on. The master has no input gain and no solo.

Solo ("solo in place"): while any layer or group is soloed, only these are heard: a soloed layer, every layer of a
soloed group, and a group that is soloed or has a soloed layer (so that layer can be heard through it). Sounds that go
straight to the master are silent then, too. The master is never silenced by a solo. Mute wins over solo.

The overlay mixes the sound itself (Web Audio API, see `templates/overlay.html`), so this works in OBS with "Control
audio via OBS" (#345); an overlay that seems to ignore the mixer is an old page (#382).

Strips are named by a key: "master", "layer-<id>" or "group-<id>" (the meters, the effects and the overlay use it); an
effect by its strip's key and its ID within the strip ("<strip>/<id>", e.g. for the limiters' meters).
The settings are saved in the database: the master's in `MixerChannelSetting`, a layer's with the layer
(`StageLayer`, its sends as JSON), a group's with the group (`MixerGroup`, its output too), and every strip's effects in
`MixerEffectChain` (by key, as JSON). Every change
is sent to the connected overlays at once (`MixerEvent`), so it also changes sounds that are playing; an overlay that
(re)connects gets the current state first.

To add a kind of sound: add it to `SoundKind`, `_KIND_LABELS` and `_KIND_ICONS`, and send the kind along with the
overlay event that plays the sound. To add a type of effect: add its type to `EffectType`, `EFFECT_LABELS` and
`EFFECT_DESCRIPTIONS`, its settings model to `EffectSettings`, its settings to `templates/components/mixer.html`, and
its nodes to the overlay (`EFFECT_BUILDERS` in `templates/overlay.html`).
"""

import logging
import re
from collections.abc import Iterable
from collections.abc import Mapping
from enum import StrEnum
from typing import TYPE_CHECKING
from typing import Annotated
from typing import Final
from typing import Literal
from typing import Optional
from typing import Self
from typing import final

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import TypeAdapter
from pydantic import ValidationError
from pydantic import model_validator

from chatbot2k.database.tables import MixerEffectChain
from chatbot2k.database.tables import StageLayer

if TYPE_CHECKING:
    from chatbot2k.app_state import AppState
    from chatbot2k.database.engine import Database

logger: Final = logging.getLogger(__name__)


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
# A strip key, as the meters use it.
STRIP_KEY_PATTERN: Final = _STRIP_KEY.pattern
# An effect of a strip: "<strip key>/<effect ID>" (the limiters' meters use it).
EFFECT_KEY_PATTERN: Final = r"^(?:master|(?:layer|group)-[1-9][0-9]{0,9})/[1-9][0-9]{0,4}$"


def effect_key(strip_key: str, effect_id: int) -> str:
    return f"{strip_key}/{effect_id}"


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
    """The kinds of effect a strip can have (#386, #398). Every kind can be in a chain more than once."""

    EQ = "eq"
    ECHO = "echo"
    PAN = "pan"
    TELEPHONE = "telephone"
    DISTORTION = "distortion"
    REVERB = "reverb"
    COMPRESSOR = "compressor"
    BITCRUSHER = "bitcrusher"
    ROBOT = "robot"
    LIMITER = "limiter"


# How many effects a strip can have.
MAX_EFFECTS: Final = 12
# Effect IDs are unique within their strip (not reused while the chain has a higher one).
MAX_EFFECT_ID: Final = 99_999

type EffectId = Annotated[int, Field(ge=1, le=MAX_EFFECT_ID)]


class _Effect(BaseModel):
    """What every effect has: its ID within the strip, and a bypass switch (on by default, #392: bypassed, the effect
    doesn't touch the sound)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: EffectId = 1
    is_bypassed: bool = True


@final
class LimiterSettings(_Effect):
    """A limiter (#386): its output never goes above the ceiling (plus the output gain). Bypassed, the sound passes
    unchanged and without the lookahead delay."""

    type: Literal[EffectType.LIMITER] = EffectType.LIMITER
    # The limited signal never goes above it (dBFS).
    ceiling_db: float = Field(default=-1.0, ge=-30.0, le=0.0)
    # Makeup gain after limiting (dB).
    output_gain_db: float = Field(default=0.0, ge=0.0, le=12.0)
    # How fast the gain recovers after a peak.
    release_ms: float = Field(default=100.0, ge=10.0, le=1000.0)
    # How early peaks are seen: more is cleaner, but delays the sound a little more.
    lookahead_ms: float = Field(default=5.0, ge=1.0, le=10.0)


MIN_EQ_GAIN_DB: Final = -18.0
MAX_EQ_GAIN_DB: Final = 18.0

type EqGain = Annotated[float, Field(ge=MIN_EQ_GAIN_DB, le=MAX_EQ_GAIN_DB)]
type EqFrequency = Annotated[float, Field(ge=20.0, le=20_000.0)]
type EqQ = Annotated[float, Field(ge=0.1, le=18.0)]


@final
class EqSettings(_Effect):
    """An equalizer (#398): high-pass, low shelf, three peaking bands, high shelf and low-pass, in that order. At 0 dB
    and with the passes off, it doesn't change the sound."""

    type: Literal[EffectType.EQ] = EffectType.EQ
    is_high_pass_on: bool = False
    high_pass_hz: EqFrequency = 80.0
    low_shelf_hz: EqFrequency = 120.0
    low_shelf_gain_db: EqGain = 0.0
    band_1_hz: EqFrequency = 300.0
    band_1_gain_db: EqGain = 0.0
    band_1_q: EqQ = 1.0
    band_2_hz: EqFrequency = 1_000.0
    band_2_gain_db: EqGain = 0.0
    band_2_q: EqQ = 1.0
    band_3_hz: EqFrequency = 3_500.0
    band_3_gain_db: EqGain = 0.0
    band_3_q: EqQ = 1.0
    high_shelf_hz: EqFrequency = 8_000.0
    high_shelf_gain_db: EqGain = 0.0
    is_low_pass_on: bool = False
    low_pass_hz: EqFrequency = 12_000.0


type Percent = Annotated[float, Field(ge=0.0, le=100.0)]


@final
class EchoSettings(_Effect):
    """An echo (#398): the sound repeats after `time_ms`, each repeat `feedback_percent` as loud as the one before."""

    type: Literal[EffectType.ECHO] = EffectType.ECHO
    time_ms: float = Field(default=350.0, ge=10.0, le=2_000.0)
    feedback_percent: float = Field(default=35.0, ge=0.0, le=90.0)
    # How much of the echo is heard (the dry sound stays at full level).
    mix_percent: Percent = 30.0


@final
class PanSettings(_Effect):
    """Panning (#398): the stereo position (−100 left … +100 right), and auto-pan, which moves the sound from side to
    side (`auto_pan_depth_percent` 0: off)."""

    type: Literal[EffectType.PAN] = EffectType.PAN
    position: float = Field(default=0.0, ge=-100.0, le=100.0)
    auto_pan_depth_percent: Percent = 0.0
    auto_pan_rate_hz: float = Field(default=0.5, ge=0.05, le=10.0)


@final
class TelephonePreset(StrEnum):
    TELEPHONE = "telephone"
    RADIO = "radio"
    MEGAPHONE = "megaphone"


@final
class TelephoneSettings(_Effect):
    """Telephone, radio or megaphone (#398): a band-pass, a little distortion and some noise that follows the sound (so
    silence stays silent). The preset sets the band and the distortion."""

    type: Literal[EffectType.TELEPHONE] = EffectType.TELEPHONE
    preset: TelephonePreset = TelephonePreset.TELEPHONE
    noise_percent: Percent = 25.0


@final
class DistortionSettings(_Effect):
    """Distortion (#398): soft clipping after `drive_db` of gain, then a low-pass (`tone_hz`) and the output gain."""

    type: Literal[EffectType.DISTORTION] = EffectType.DISTORTION
    drive_db: float = Field(default=12.0, ge=0.0, le=40.0)
    tone_hz: float = Field(default=6_000.0, ge=500.0, le=20_000.0)
    # How much of the distorted sound is heard (the rest is the dry sound).
    mix_percent: Percent = 100.0
    output_gain_db: float = Field(default=0.0, ge=-24.0, le=12.0)


@final
class ReverbSpace(StrEnum):
    """The impulse responses of the reverb (static/overlay/reverb/, made by tools/generate_reverb_impulses.py)."""

    ROOM = "room"
    HALL = "hall"
    CAVE = "cave"


@final
class ReverbSettings(_Effect):
    """Reverb (#398): a convolution with a recorded-like room (`space`)."""

    type: Literal[EffectType.REVERB] = EffectType.REVERB
    space: ReverbSpace = ReverbSpace.ROOM
    # How much of the reverb is heard (the dry sound stays at full level).
    mix_percent: Percent = 25.0
    # Silence before the reverb starts.
    pre_delay_ms: float = Field(default=0.0, ge=0.0, le=200.0)


@final
class CompressorSettings(_Effect):
    """A compressor (#398): above the threshold, the level rises only 1/ratio as fast (over a soft knee); attack and
    release set how fast it reacts. The makeup gain makes it louder afterwards. Stereo-linked, without a delay."""

    type: Literal[EffectType.COMPRESSOR] = EffectType.COMPRESSOR
    threshold_db: float = Field(default=-18.0, ge=-60.0, le=0.0)
    ratio: float = Field(default=4.0, ge=1.0, le=20.0)
    # How wide the bend around the threshold is (0: a hard knee).
    knee_db: float = Field(default=6.0, ge=0.0, le=24.0)
    attack_ms: float = Field(default=10.0, ge=0.1, le=200.0)
    release_ms: float = Field(default=150.0, ge=10.0, le=2_000.0)
    makeup_gain_db: float = Field(default=0.0, ge=0.0, le=24.0)
    # How long the reduction is kept after the level fell below the threshold, before the release starts.
    hold_ms: float = Field(default=0.0, ge=0.0, le=2_000.0)
    # On: the compressor reacts to the groups routed to it (a side-chain target, #398), not to its own input.
    is_side_chain_on: bool = False


@final
class BitcrusherSettings(_Effect):
    """A bitcrusher (#398): the sound with fewer bits and a lower sample rate (grainy, lo-fi), mixed with the dry
    sound."""

    type: Literal[EffectType.BITCRUSHER] = EffectType.BITCRUSHER
    bits: int = Field(default=8, ge=1, le=16)
    sample_rate_hz: float = Field(default=8_000.0, ge=500.0, le=48_000.0)
    # How much of the crushed sound is heard (the rest is the dry sound).
    mix_percent: Percent = 100.0


@final
class RobotSettings(_Effect):
    """Robot voice (#398): a ring modulator, the sound times a sine of `frequency_hz`, mixed with the dry sound."""

    type: Literal[EffectType.ROBOT] = EffectType.ROBOT
    frequency_hz: float = Field(default=50.0, ge=10.0, le=2_000.0)
    # How much of the modulated sound is heard (the rest is the dry sound).
    mix_percent: Percent = 100.0


# The settings of any effect, told apart by `type`.
type EffectSettings = Annotated[
    LimiterSettings
    | EqSettings
    | EchoSettings
    | PanSettings
    | TelephoneSettings
    | DistortionSettings
    | ReverbSettings
    | CompressorSettings
    | BitcrusherSettings
    | RobotSettings,
    Field(discriminator="type"),
]

# The names in the "Add effect" menu and on the effect slots, in the menu's order.
EFFECT_LABELS: Final[dict[EffectType, str]] = {
    EffectType.EQ: "EQ",
    EffectType.COMPRESSOR: "Compressor",
    EffectType.ECHO: "Echo",
    EffectType.REVERB: "Reverb",
    EffectType.PAN: "Pan",
    EffectType.TELEPHONE: "Telephone",
    EffectType.ROBOT: "Robot voice",
    EffectType.DISTORTION: "Distortion",
    EffectType.BITCRUSHER: "Bitcrusher",
    EffectType.LIMITER: "Limiter",
}

EFFECT_DESCRIPTIONS: Final[dict[EffectType, str]] = {
    EffectType.EQ: "Filters, shelves and three bands",
    EffectType.COMPRESSOR: "Evens out loud and quiet parts",
    EffectType.ECHO: "Repeats the sound",
    EffectType.REVERB: "Room, hall or cave",
    EffectType.PAN: "Left or right, or moving",
    EffectType.TELEPHONE: "Telephone, radio or megaphone",
    EffectType.ROBOT: "Ring modulator",
    EffectType.DISTORTION: "Drive and tone",
    EffectType.BITCRUSHER: "Fewer bits, lower sample rate",
    EffectType.LIMITER: "A ceiling for the level",
}

_EFFECT_ADAPTER: Final = TypeAdapter[EffectSettings](EffectSettings)
_EFFECTS_ADAPTER: Final = TypeAdapter(tuple[EffectSettings, ...])


def default_effects() -> tuple[EffectSettings, ...]:
    """The chain of a strip that was never changed: one limiter, bypassed (as before #398)."""
    return (LimiterSettings(id=1),)


def effects_from_json(text: str) -> tuple[EffectSettings, ...]:
    """A saved chain (raises `ValidationError` if it isn't one)."""
    return _EFFECTS_ADAPTER.validate_json(text)


def effects_to_json(effects: Iterable[EffectSettings]) -> str:
    return _EFFECTS_ADAPTER.dump_json(tuple(effects)).decode("utf-8")


# How many sends a layer can have (#398).
MAX_SENDS: Final = 8
MIN_SEND_LEVEL_DB: Final = -60.0
MAX_SEND_LEVEL_DB: Final = 6.0


@final
class SendTap(StrEnum):
    """Where a send takes the layer's sound: before its fader (the fader doesn't change it) or after it."""

    PRE_FADER = "pre_fader"
    POST_FADER = "post_fader"


@final
class SendSettings(BaseModel):
    """A send of a layer (#398): the layer's sound (after its effects, before or after its fader) into a group, at a
    level. Independent of the layer's mute and solo. Off by default."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: EffectId = 1
    group_id: int = Field(ge=1)
    level_db: float = Field(default=0.0, ge=MIN_SEND_LEVEL_DB, le=MAX_SEND_LEVEL_DB)
    is_on: bool = False
    tap: SendTap = SendTap.PRE_FADER


_SENDS_ADAPTER: Final = TypeAdapter(tuple[SendSettings, ...])


def sends_from_json(text: str) -> tuple[SendSettings, ...]:
    """Saved sends (raises `ValidationError` if they aren't)."""
    return _SENDS_ADAPTER.validate_json(text)


def sends_to_json(sends: Iterable[SendSettings]) -> str:
    return _SENDS_ADAPTER.dump_json(tuple(sends)).decode("utf-8")


# A group's output (#398): the master, nothing (silent), or a side-chain target (an effect key, "<strip>/<id>").
OUTPUT_MASTER: Final = MASTER
OUTPUT_NONE: Final = "none"
_EFFECT_KEY: Final = re.compile(r"^((?:master|(?:layer|group)-[1-9][0-9]{0,9}))/([1-9][0-9]{0,4})$")


def parse_effect_key(key: str) -> Optional[tuple[str, int]]:
    """The strip key and effect ID of an effect key (`None` if it isn't one)."""
    match: Final = _EFFECT_KEY.match(key)
    return None if match is None else (match.group(1), int(match.group(2)))


@final
class SideChainTarget(BaseModel):
    """A compressor with its side-chain on (#398): groups can be routed to it."""

    model_config = ConfigDict(frozen=True)

    # "<strip>/<id>".
    key: str
    strip_key: str
    # E.g. "TTS · Compressor" (with its number among the strip's compressors if there are several).
    label: str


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
    # The effect chain, in signal order (#398).
    effects: tuple[EffectSettings, ...] = Field(default_factory=default_effects, max_length=MAX_EFFECTS)

    @model_validator(mode="after")
    def _check_effect_ids(self) -> Self:
        ids: Final = [effect.id for effect in self.effects]
        if len(set(ids)) != len(ids):
            raise ValueError("The effects of a strip need different IDs")
        return self

    def effect(self, effect_id: int) -> Optional[EffectSettings]:
        return next((effect for effect in self.effects if effect.id == effect_id), None)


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
    # Its sends into groups (#398), in their order on the strip.
    sends: tuple[SendSettings, ...] = Field(default=(), max_length=MAX_SENDS)

    @model_validator(mode="after")
    def _check_send_ids(self) -> Self:
        ids: Final = [send.id for send in self.sends]
        if len(set(ids)) != len(ids):
            raise ValueError("The sends of a layer need different IDs")
        return self

    def send(self, send_id: int) -> Optional[SendSettings]:
        return next((send for send in self.sends if send.id == send_id), None)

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
    # Where it goes (#398): `OUTPUT_MASTER`, `OUTPUT_NONE` or a side-chain target's effect key.
    output: str = OUTPUT_MASTER

    @property
    def key(self) -> str:
        return group_key(self.id)

    @property
    def is_heard(self) -> bool:
        """Whether it feeds the master (not a side-chain target or nothing)."""
        return self.output == OUTPUT_MASTER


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
            return (
                not group.is_heard
                or group.strip.is_muted
                or (self.is_any_soloed and not self._is_group_heard_in_solo(group))
            )
        layer: Final = self.layer(number or 0)
        if layer is None:
            return True
        layer_group: Final = self.group_of(layer)
        if layer.is_effectively_muted or (
            layer_group is not None and (layer_group.strip.is_muted or not layer_group.is_heard)
        ):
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

    def side_chain_targets(self) -> list[SideChainTarget]:
        """The compressors with their side-chain on (#398), in the desk's order: the layers (the top one first), the
        groups, the master."""
        strips: Final = [
            *((layer.key, layer.name, layer.strip) for layer in reversed(self.layers)),
            *((group.key, group.name, group.strip) for group in self.groups),
            (MASTER, MASTER_LABEL, self.master),
        ]
        targets: Final[list[SideChainTarget]] = []
        for key, name, strip in strips:
            compressors = [effect for effect in strip.effects if isinstance(effect, CompressorSettings)]
            for number, compressor in enumerate(compressors, start=1):
                if not compressor.is_side_chain_on:
                    continue
                label = f"{name} · Compressor" + (f" {number}" if len(compressors) > 1 else "")
                targets.append(SideChainTarget(key=effect_key(key, compressor.id), strip_key=key, label=label))
        return targets

    def _edges(self) -> dict[str, set[str]]:
        """Where each strip's sound goes (#398): a layer to its group (or the master) and the groups of its sends, a
        group to the master or the strip of its side-chain target."""
        group_ids: Final = {group.id for group in self.groups}
        edges: Final[dict[str, set[str]]] = {MASTER: set()}
        for layer in self.layers:
            targets = {group_key(layer.group_id) if layer.group_id in group_ids else MASTER}
            targets.update(group_key(send.group_id) for send in layer.sends if send.group_id in group_ids)
            edges[layer.key] = targets
        for group in self.groups:
            parsed = parse_effect_key(group.output)
            edges[group.key] = {MASTER} if group.output == OUTPUT_MASTER else {parsed[0]} if parsed else set()
        return edges

    def _reaches(self, start: str, goal: str) -> bool:
        edges: Final = self._edges()
        seen: Final[set[str]] = set()
        pending: Final = [start]
        while pending:
            current = pending.pop()
            if current == goal:
                return True
            if current in seen:
                continue
            seen.add(current)
            pending.extend(edges.get(current, ()))
        return False

    def would_loop(self, source: str, target: str) -> bool:
        """Whether sound from the strip `source` into the strip `target` would loop: `target`'s sound already flows
        into `source` (e.g. a group keying a compressor on a layer that sends into that group)."""
        return self._reaches(target, source)

    def can_feed(self, layer_id: int, group_id: int) -> bool:
        """Whether a layer may go (or send) into the group without a loop."""
        return not self.would_loop(layer_key(layer_id), group_key(group_id))

    def can_output_to(self, group_id: int, output: str) -> bool:
        """Whether a group's output may be set to this (the master, none, or a side-chain target without a loop)."""
        if output in (OUTPUT_MASTER, OUTPUT_NONE):
            return True
        target: Final = next((target for target in self.side_chain_targets() if target.key == output), None)
        return target is not None and not self.would_loop(group_key(group_id), target.strip_key)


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
    chains: Mapping[str, tuple[EffectSettings, ...]],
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
        effects=chains.get(key, default_effects()),
    )


def _load_chains(database: "Database") -> dict[str, tuple[EffectSettings, ...]]:
    chains: Final[dict[str, tuple[EffectSettings, ...]]] = {}
    for row in database.get_mixer_effect_chains():
        try:
            effects = effects_from_json(row.effects_json)
            # (Checks the IDs and the length.)
            MixerChannelState(effects=effects)
        except ValidationError:
            logger.warning(f"The saved effects of the mixer strip {row.channel!r} are invalid; using the defaults.")
            continue
        chains[row.channel] = effects
    return chains


def _load_sends(layer: StageLayer) -> tuple[SendSettings, ...]:
    try:
        sends: Final = sends_from_json(layer.sends_json)
        # (Checks the IDs and the length.)
        LayerStrip(id=1, name="", sends=sends)
    except ValidationError:
        logger.warning(f"The saved sends of the layer {layer.id} are invalid; dropping them.")
        return ()
    return sends


def _cleaned_routing(state: MixerState) -> MixerState:
    """The state without sends into groups that don't exist, and with "none" as the output of groups whose side-chain
    target is gone or would loop (#398; e.g. after the compressor was removed or the strip deleted)."""
    group_ids: Final = {group.id for group in state.groups}
    layers: Final = tuple(
        layer.model_copy(update={"sends": tuple(send for send in layer.sends if send.group_id in group_ids)})
        for layer in state.layers
    )
    cleaned = state.model_copy(update={"layers": layers})
    target_keys: Final = {target.key: target.strip_key for target in cleaned.side_chain_targets()}
    groups: Final = [
        group
        if group.output in (OUTPUT_MASTER, OUTPUT_NONE, *target_keys)
        else group.model_copy(update={"output": OUTPUT_NONE})
        for group in cleaned.groups
    ]
    cleaned = cleaned.model_copy(update={"groups": tuple(groups)})
    for index, group in enumerate(groups):
        if group.output in target_keys and cleaned.would_loop(group.key, target_keys[group.output]):
            # (Only after a hand edit of the database: the routes refuse it.)
            groups[index] = group.model_copy(update={"output": OUTPUT_NONE})
            cleaned = cleaned.model_copy(update={"groups": tuple(groups)})
    return cleaned


def load_mixer_state(database: "Database") -> MixerState:
    chains: Final = _load_chains(database)
    master_setting: Final = next(
        (setting for setting in database.get_mixer_channel_settings() if setting.channel == MASTER), None
    )
    master: Final = (
        _strip(chains, MASTER)
        if master_setting is None
        else _strip(chains, MASTER, volume=master_setting.volume, is_muted=master_setting.is_muted)
    )
    groups: Final = tuple(
        GroupStrip(
            id=group.id,
            name=group.name,
            icon=group.icon,
            position=position,
            strip=_strip(
                chains,
                group_key(group.id),
                input_gain_db=group.input_gain_db,
                volume=group.volume,
                is_muted=group.is_muted,
                is_soloed=group.is_soloed,
            ),
            output=group.output,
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
                chains,
                layer_key(layer.id),
                input_gain_db=layer.input_gain_db,
                volume=layer.volume,
                is_muted=layer.is_muted,
                is_soloed=layer.is_soloed,
            ),
            sends=_load_sends(layer),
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
    return _cleaned_routing(MixerState(master=master, layers=layers, groups=groups, sound_routes=routes))


def _save_cleaned_routing(database: "Database", state: MixerState) -> None:
    """Saves what `_cleaned_routing` changed (so a lost side-chain target stays "none", even if a new compressor gets
    the old effect key later)."""
    groups: Final = {group.id: group for group in state.groups}
    for row in database.get_mixer_groups():
        group = groups.get(row.id or 0)
        if group is not None and group.output != row.output:
            database.update_mixer_group(group.id, output=group.output)
    layers: Final = {layer.id: layer for layer in state.layers}
    for row in database.get_stage_layers():
        layer = layers.get(row.id or 0)
        if layer is not None and sends_to_json(layer.sends) != row.sends_json:
            database.update_stage_layer(layer.id, sends_json=sends_to_json(layer.sends))


async def publish_mixer(app_state: "AppState") -> MixerState:
    """Sends the current state to the connected overlays."""
    state: Final = load_mixer_state(app_state.database)
    _save_cleaned_routing(app_state.database, state)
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


def _require_strip_state(app_state: "AppState", key: str) -> MixerChannelState:
    strip: Final = load_mixer_state(app_state.database).strip(key)
    if strip is None:
        raise MixerError("This strip doesn't exist (any more).")
    return strip


def _require_effect(strip: MixerChannelState, effect_id: int) -> EffectSettings:
    effect: Final = strip.effect(effect_id)
    if effect is None:
        raise MixerError("This effect doesn't exist (any more).")
    return effect


async def _store_effects(app_state: "AppState", key: str, effects: Iterable[EffectSettings]) -> MixerState:
    validated: Final = MixerChannelState(effects=tuple(effects)).effects
    app_state.database.store_mixer_effect_chain(MixerEffectChain(channel=key, effects_json=effects_to_json(validated)))
    return await publish_mixer(app_state)


def _with_new_effect(effects: tuple[EffectSettings, ...], effect: EffectSettings) -> tuple[EffectSettings, ...]:
    """The chain with the new effect at its place: at the end, but before the limiters at the end (a limiter stays
    last, as the ceiling), unless it's a limiter itself."""
    position = len(effects)
    if effect.type != EffectType.LIMITER:
        while position > 0 and effects[position - 1].type == EffectType.LIMITER:
            position -= 1
    return (*effects[:position], effect, *effects[position:])


async def add_effect(app_state: "AppState", key: str, effect_type: EffectType) -> tuple[MixerState, EffectSettings]:
    """Adds an effect (bypassed, with its default settings) to a strip's chain (see `_with_new_effect` for where)."""
    strip: Final = _require_strip_state(app_state, key)
    if len(strip.effects) >= MAX_EFFECTS:
        raise MixerError(f"A strip can have at most {MAX_EFFECTS} effects.")
    effect_id: Final = max((effect.id for effect in strip.effects), default=0) + 1
    if effect_id > MAX_EFFECT_ID:
        raise MixerError("Remove an effect first.")
    effect: Final = _EFFECT_ADAPTER.validate_python({"type": effect_type, "id": effect_id})
    return await _store_effects(app_state, key, _with_new_effect(strip.effects, effect)), effect


async def update_effect(app_state: "AppState", key: str, effect_id: int, changes: Mapping[str, object]) -> MixerState:
    """Saves changed settings of an effect, its bypass switch too (validated by its model: raises `ValidationError`;
    an unknown strip or effect: `MixerError`), and sends the new state to the connected overlays."""
    if "id" in changes or "type" in changes:
        raise MixerError("An effect's ID and type can't be changed.")
    strip: Final = _require_strip_state(app_state, key)
    effect: Final = _require_effect(strip, effect_id)
    updated: Final = type(effect).model_validate({**effect.model_dump(), **changes})
    return await _store_effects(
        app_state, key, (updated if other.id == effect_id else other for other in strip.effects)
    )


async def remove_effect(app_state: "AppState", key: str, effect_id: int) -> MixerState:
    strip: Final = _require_strip_state(app_state, key)
    _require_effect(strip, effect_id)
    return await _store_effects(app_state, key, (effect for effect in strip.effects if effect.id != effect_id))


async def reorder_effects(app_state: "AppState", key: str, effect_ids: Iterable[int]) -> MixerState:
    """Puts a strip's effects into a new order (`effect_ids`: all of its effects' IDs, each once)."""
    strip: Final = _require_strip_state(app_state, key)
    order: Final = list(effect_ids)
    if sorted(order) != sorted(effect.id for effect in strip.effects):
        raise MixerError("The effects changed meanwhile. Reload the page.")
    by_id: Final = {effect.id: effect for effect in strip.effects}
    return await _store_effects(app_state, key, (by_id[effect_id] for effect_id in order))


def _require_layer_strip(state: MixerState, layer_id: int) -> LayerStrip:
    layer: Final = state.layer(layer_id)
    if layer is None:
        raise MixerError("This layer doesn't exist (any more).")
    return layer


def _require_send(layer: LayerStrip, send_id: int) -> SendSettings:
    send: Final = layer.send(send_id)
    if send is None:
        raise MixerError("This send doesn't exist (any more).")
    return send


def _check_send_target(state: MixerState, layer_id: int, group_id: int) -> None:
    group: Final = _require_group(state, group_id)
    if not state.can_feed(layer_id, group_id):
        raise MixerError(f"Sending into {group.name} would make a loop: its sound already comes back to this layer.")


async def _store_sends(app_state: "AppState", layer: LayerStrip, sends: Iterable[SendSettings]) -> MixerState:
    validated: Final = layer.model_copy(update={"sends": tuple(sends)})
    LayerStrip.model_validate(validated.model_dump())
    app_state.database.update_stage_layer(layer.id, sends_json=sends_to_json(validated.sends))
    return await publish_mixer(app_state)


async def add_send(app_state: "AppState", layer_id: int, group_id: int) -> tuple[MixerState, SendSettings]:
    """Adds a send of a layer into a group (#398): off, at 0 dB, before the fader."""
    state: Final = load_mixer_state(app_state.database)
    layer: Final = _require_layer_strip(state, layer_id)
    if len(layer.sends) >= MAX_SENDS:
        raise MixerError(f"A layer can have at most {MAX_SENDS} sends.")
    _check_send_target(state, layer_id, group_id)
    send_id: Final = max((send.id for send in layer.sends), default=0) + 1
    if send_id > MAX_EFFECT_ID:
        raise MixerError("Remove a send first.")
    send: Final = SendSettings(id=send_id, group_id=group_id)
    return await _store_sends(app_state, layer, (*layer.sends, send)), send


async def update_send(app_state: "AppState", layer_id: int, send_id: int, changes: Mapping[str, object]) -> MixerState:
    """Saves a send's level, on/off switch or tap (validated: raises `ValidationError`; its target changes with
    `set_send_target`)."""
    if "id" in changes or "group_id" in changes:
        raise MixerError("A send's ID and group can't be changed here.")
    layer: Final = _require_layer_strip(load_mixer_state(app_state.database), layer_id)
    send: Final = _require_send(layer, send_id)
    updated: Final = SendSettings.model_validate({**send.model_dump(), **changes})
    return await _store_sends(app_state, layer, (updated if other.id == send_id else other for other in layer.sends))


async def set_send_target(app_state: "AppState", layer_id: int, send_id: int, group_id: int) -> MixerState:
    state: Final = load_mixer_state(app_state.database)
    layer: Final = _require_layer_strip(state, layer_id)
    send: Final = _require_send(layer, send_id)
    _check_send_target(state, layer_id, group_id)
    updated: Final = send.model_copy(update={"group_id": group_id})
    return await _store_sends(app_state, layer, (updated if other.id == send_id else other for other in layer.sends))


async def remove_send(app_state: "AppState", layer_id: int, send_id: int) -> MixerState:
    layer: Final = _require_layer_strip(load_mixer_state(app_state.database), layer_id)
    _require_send(layer, send_id)
    return await _store_sends(app_state, layer, (send for send in layer.sends if send.id != send_id))


async def set_group_output(app_state: "AppState", group_id: int, output: str) -> MixerState:
    """Where a group goes (#398): the master, nothing, or a side-chain target (refused if it would loop)."""
    state: Final = load_mixer_state(app_state.database)
    group: Final = _require_group(state, group_id)
    if not state.can_output_to(group_id, output):
        if any(target.key == output for target in state.side_chain_targets()):
            raise MixerError(f"This would make a loop: the sound of {group.name} flows into that strip.")
        raise MixerError("Choose the master, none, or a compressor with its side-chain on.")
    app_state.database.update_mixer_group(group_id, output=output)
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
