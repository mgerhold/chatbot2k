"""The audio mixer (#318): a volume (0–100 %) and a mute switch per kind of sound that plays on the overlay, plus a
master channel.

The overlay mixes the sound itself (Web Audio API, see `templates/overlay.html`): every sound plays through the gain
of its kind, which feeds the master gain. The effective volume of a sound is master × kind × clip (only soundboard
clips have a volume of their own). The Stage (#346) will add a gain per layer between the kind and the master. This
works in OBS with "Control audio via OBS" (#345); an overlay that seems to ignore the mixer is an old page (#382).

The settings are saved in the database. Every change is sent to the connected overlays at once (`MixerEvent`), so it
also changes sounds that are playing; an overlay that (re)connects gets the current state first.

To add a kind of sound (e.g. alerts or sounds played by scripts): add it to `SoundKind` and `_CHANNEL_LABELS`, and
send the kind along with the overlay event that plays the sound.
"""

from enum import StrEnum
from typing import TYPE_CHECKING
from typing import Final
from typing import final

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field

if TYPE_CHECKING:
    from chatbot2k.app_state import AppState
    from chatbot2k.database.engine import Database


@final
class SoundKind(StrEnum):
    """A kind of sound that plays on the overlay. Each has a channel of its own in the mixer."""

    SOUNDBOARD = "soundboard"
    ENTRANCE_SOUND = "entrance_sound"
    TTS = "tts"


@final
class MixerChannel(StrEnum):
    """A channel of the mixer: the master, or one of the kinds of sound (same values as `SoundKind`)."""

    MASTER = "master"
    SOUNDBOARD = SoundKind.SOUNDBOARD.value
    ENTRANCE_SOUND = SoundKind.ENTRANCE_SOUND.value
    TTS = SoundKind.TTS.value


# In the order the admin page shows them: the master comes last, like on a mixing desk.
_CHANNEL_LABELS: Final[dict[MixerChannel, str]] = {
    MixerChannel.SOUNDBOARD: "Soundboard",
    MixerChannel.ENTRANCE_SOUND: "Entrance sounds",
    MixerChannel.TTS: "TTS",
    MixerChannel.MASTER: "Master",
}


def channel_label(channel: MixerChannel) -> str:
    return _CHANNEL_LABELS[channel]


@final
class MixerChannelState(BaseModel):
    model_config = ConfigDict(frozen=True)

    volume: float = Field(default=1.0, ge=0.0, le=1.0)
    is_muted: bool = False


@final
class MixerState(BaseModel):
    """The settings of every channel. Channels that were never changed are at full volume and not muted."""

    model_config = ConfigDict(frozen=True)

    master: MixerChannelState
    kinds: dict[SoundKind, MixerChannelState]

    def channel(self, channel: MixerChannel) -> MixerChannelState:
        return self.master if channel == MixerChannel.MASTER else self.kinds[SoundKind(channel.value)]


@final
class MixerEvent(BaseModel):
    """Tells the overlay the current settings of the mixer (sent on every change and when an overlay connects)."""

    mixer: MixerState


@final
class MixerTestEvent(BaseModel):
    """Tells the overlay to play a short test sound through the channel (for the "Test" buttons of the mixer)."""

    mixer_test: MixerChannel


def load_mixer_state(database: "Database") -> MixerState:
    saved: Final = {
        setting.channel: MixerChannelState(volume=setting.volume, is_muted=setting.is_muted)
        for setting in database.get_mixer_channel_settings()
    }
    return MixerState(
        master=saved.get(MixerChannel.MASTER.value, MixerChannelState()),
        kinds={kind: saved.get(kind.value, MixerChannelState()) for kind in SoundKind},
    )


async def update_mixer_channel(
    app_state: "AppState",
    channel: MixerChannel,
    *,
    volume: float | None = None,
    is_muted: bool | None = None,
) -> MixerState:
    """Saves the changed volume and/or mute switch of a channel and sends the new state to the connected overlays."""
    current: Final = load_mixer_state(app_state.database).channel(channel)
    app_state.database.store_mixer_channel_setting(
        channel=channel.value,
        volume=current.volume if volume is None else volume,
        is_muted=current.is_muted if is_muted is None else is_muted,
    )
    state: Final = load_mixer_state(app_state.database)
    await app_state.publish_overlay_event(MixerEvent(mixer=state))
    return state
