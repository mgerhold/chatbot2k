"""The audio mixer (#318, #392): a channel strip per kind of sound that plays on the overlay, plus a master channel.

A channel strip is, in signal order: input gain → effect slots → fader → mute and solo. The effect slots are the same
for every channel and in a fixed order (`EFFECT_SLOTS`; for now only the limiter of #386). Every effect has a bypass
switch, on by default: nothing processes the sound unless it was switched on. The master has no input gain and no
solo, and the sum of all channels goes through it.

Solo: while any channel is soloed, the channels that aren't are silent (the master never is). Mute wins over solo.

The overlay mixes the sound itself (Web Audio API, see `templates/overlay.html`), so this works in OBS with "Control
audio via OBS" (#345); an overlay that seems to ignore the mixer is an old page (#382). The Stage (#346) will add a
gain per layer before the channel strip.

The settings are saved in the database. Every change is sent to the connected overlays at once (`MixerEvent`), so it
also changes sounds that are playing; an overlay that (re)connects gets the current state first.

To add a kind of sound (e.g. alerts or sounds played by scripts): add it to `SoundKind`, `_CHANNEL_LABELS` and
`_CHANNEL_ICONS`, and send the kind along with the overlay event that plays the sound. To add an effect: add its
settings model to `EffectSettings` and its type to `EFFECT_SLOTS` (in signal order), a table for its settings, and its
node to the overlay.
"""

from collections.abc import Mapping
from enum import StrEnum
from typing import TYPE_CHECKING
from typing import Final
from typing import Literal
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
    """A kind of sound that plays on the overlay. Each has a channel of its own in the mixer."""

    SOUNDBOARD = "soundboard"
    ENTRANCE_SOUND = "entrance_sound"
    TTS = "tts"
    # The overlay's own sounds (#347): 'sound_play' and the sound of videos in elements.
    OVERLAY = "overlay"


@final
class MixerChannel(StrEnum):
    """A channel of the mixer: the master, or one of the kinds of sound (same values as `SoundKind`)."""

    MASTER = "master"
    SOUNDBOARD = SoundKind.SOUNDBOARD.value
    ENTRANCE_SOUND = SoundKind.ENTRANCE_SOUND.value
    TTS = SoundKind.TTS.value
    OVERLAY = SoundKind.OVERLAY.value


# In the order the mixer shows them: the master comes last, like on a mixing desk.
_CHANNEL_LABELS: Final[dict[MixerChannel, str]] = {
    MixerChannel.SOUNDBOARD: "Soundboard",
    MixerChannel.ENTRANCE_SOUND: "Entrance sounds",
    MixerChannel.TTS: "TTS",
    MixerChannel.OVERLAY: "Overlay",
    MixerChannel.MASTER: "Master",
}

# The icons of the channel strips (symbols in static/icons.svg).
_CHANNEL_ICONS: Final[dict[MixerChannel, str]] = {
    MixerChannel.SOUNDBOARD: "pads",
    MixerChannel.ENTRANCE_SOUND: "entrance",
    MixerChannel.TTS: "speaking-head",
    MixerChannel.OVERLAY: "layers",
    MixerChannel.MASTER: "sliders",
}

# The fader goes up to +6 dB (as linear gain, like every volume).
MAX_FADER_DB: Final = 6.0
MAX_VOLUME: Final = 10.0 ** (MAX_FADER_DB / 20.0)
MIN_INPUT_GAIN_DB: Final = -24.0
MAX_INPUT_GAIN_DB: Final = 24.0


def desk_channels() -> tuple[MixerChannel, ...]:
    """Every channel, in the order the mixer shows them (the master last)."""
    return tuple(_CHANNEL_LABELS)


def channel_label(channel: MixerChannel) -> str:
    return _CHANNEL_LABELS[channel]


def channel_icon(channel: MixerChannel) -> str:
    return _CHANNEL_ICONS[channel]


@final
class EffectType(StrEnum):
    LIMITER = "limiter"


@final
class LimiterSettings(BaseModel):
    """The limiter of a channel (#386): its output never goes above the ceiling (plus the output gain). Bypassed (the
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

# The effect slots of every channel, in signal order.
EFFECT_SLOTS: Final[tuple[EffectType, ...]] = (EffectType.LIMITER,)


def _default_effects() -> tuple[EffectSettings, ...]:
    return (LimiterSettings(),)


@final
class MixerChannelState(BaseModel):
    """A channel strip. One that was never changed is at 0 dB, not muted or soloed, and its effects are bypassed."""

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


def _default_channels() -> dict[MixerChannel, MixerChannelState]:
    return {channel: MixerChannelState() for channel in MixerChannel}


@final
class MixerState(BaseModel):
    """The settings of every channel."""

    model_config = ConfigDict(frozen=True)

    channels: dict[MixerChannel, MixerChannelState] = Field(default_factory=_default_channels)

    def channel(self, channel: MixerChannel) -> MixerChannelState:
        return self.channels.get(channel, MixerChannelState())

    @property
    def is_any_soloed(self) -> bool:
        return any(state.is_soloed for channel, state in self.channels.items() if channel != MixerChannel.MASTER)

    def is_silenced(self, channel: MixerChannel) -> bool:
        """Whether the channel can't be heard because of a mute or a solo (its own, another's or the master's)."""
        if self.channel(MixerChannel.MASTER).is_muted:
            return True
        if channel == MixerChannel.MASTER:
            return False
        state: Final = self.channel(channel)
        return state.is_muted or (self.is_any_soloed and not state.is_soloed)


@final
class MixerEvent(BaseModel):
    """Tells the overlay the current settings of the mixer (sent on every change and when an overlay connects)."""

    mixer: MixerState


@final
class MixerTestEvent(BaseModel):
    """Tells the overlay to play a short test sound through the channel (for the "Test" buttons of the mixer)."""

    mixer_test: MixerChannel


def load_mixer_state(database: "Database") -> MixerState:
    saved: Final = {setting.channel: setting for setting in database.get_mixer_channel_settings()}
    saved_limiters: Final = {
        setting.channel: LimiterSettings.model_validate(setting.model_dump(exclude={"channel"}))
        for setting in database.get_limiter_settings()
    }
    channels: Final[dict[MixerChannel, MixerChannelState]] = {}
    for channel in MixerChannel:
        setting = saved.get(channel.value)
        effects = (saved_limiters.get(channel.value, LimiterSettings()),)
        channels[channel] = (
            MixerChannelState(effects=effects)
            if setting is None
            else MixerChannelState(
                input_gain_db=setting.input_gain_db,
                volume=setting.volume,
                is_muted=setting.is_muted,
                is_soloed=setting.is_soloed,
                effects=effects,
            )
        )
    return MixerState(channels=channels)


async def update_mixer_channel(
    app_state: "AppState", channel: MixerChannel, changes: Mapping[str, object]
) -> MixerState:
    """Saves changes to the input gain, fader, mute or solo of a channel (validated: `MixerChannelState` raises
    `ValidationError`; the master has no input gain and no solo: `ValueError`) and sends the new state to the connected
    overlays."""
    if channel == MixerChannel.MASTER and (
        changes.get("input_gain_db", 0.0) != 0.0 or changes.get("is_soloed", False) is not False
    ):
        raise ValueError("The master has no input gain and no solo")
    current: Final = load_mixer_state(app_state.database).channel(channel)
    updated: Final = MixerChannelState.model_validate({**current.model_dump(exclude={"effects"}), **changes})
    app_state.database.store_mixer_channel_setting(channel=channel.value, **updated.model_dump(exclude={"effects"}))
    state: Final = load_mixer_state(app_state.database)
    await app_state.publish_overlay_event(MixerEvent(mixer=state))
    return state


async def update_limiter(app_state: "AppState", channel: MixerChannel, changes: Mapping[str, object]) -> MixerState:
    """Saves the changed settings of a channel's limiter (validated: `LimiterSettings` raises `ValidationError`) and
    sends the new state to the connected overlays."""
    current: Final = load_mixer_state(app_state.database).channel(channel).limiter
    settings: Final = LimiterSettings.model_validate({**current.model_dump(), **changes})
    app_state.database.store_limiter_setting(
        LimiterSetting(channel=channel.value, **settings.model_dump(exclude={"type"}))
    )
    state: Final = load_mixer_state(app_state.database)
    await app_state.publish_overlay_event(MixerEvent(mixer=state))
    return state
