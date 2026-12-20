"""The audio mixer (#318) on the admin overview: a volume, a mute switch and a test button per channel.

Included in the admin router, so only the broadcaster can use it. Every change is saved and reaches the connected
overlays at once (see `chatbot2k.mixer`).
"""

from typing import Annotated
from typing import Final
from typing import final

from fastapi import APIRouter
from fastapi import Depends
from pydantic import BaseModel
from pydantic import Field
from starlette.responses import Response

from chatbot2k.app_state import AppState
from chatbot2k.database.engine import Database
from chatbot2k.dependencies import get_app_state
from chatbot2k.mixer import MixerChannel
from chatbot2k.mixer import MixerTestEvent
from chatbot2k.mixer import channel_label
from chatbot2k.mixer import load_mixer_state
from chatbot2k.mixer import update_mixer_channel
from chatbot2k.types.template_contexts import MixerChannelControl
from chatbot2k.utils.htmx import Toast
from chatbot2k.utils.htmx import ToastKind
from chatbot2k.utils.htmx import trigger_toast

router: Final = APIRouter(prefix="/mixer")


def mixer_channel_controls(database: Database) -> list[MixerChannelControl]:
    """The channels in the order the mixer card shows them."""
    state: Final = load_mixer_state(database)
    return [
        MixerChannelControl(
            channel=channel.value,
            label=channel_label(channel),
            volume=state.channel(channel).volume,
            is_muted=state.channel(channel).is_muted,
        )
        for channel in (MixerChannel.SOUNDBOARD, MixerChannel.ENTRANCE_SOUND, MixerChannel.TTS, MixerChannel.MASTER)
    ]


@final
class _SetVolumeRequest(BaseModel):
    volume: float = Field(ge=0.0, le=1.0)


@final
class _SetMutedRequest(BaseModel):
    is_muted: bool


@router.post("/{channel}/volume", name="set_mixer_channel_volume")
async def set_mixer_channel_volume(
    channel: MixerChannel,
    request_data: _SetVolumeRequest,
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> Response:
    """Saves the volume of a channel (0.0–1.0). Sent by the volume control (`frontend/components/clip-player.js`)."""
    await update_mixer_channel(app_state, channel, volume=request_data.volume)
    return Response(status_code=200)


@router.post("/{channel}/muted", name="set_mixer_channel_muted")
async def set_mixer_channel_muted(
    channel: MixerChannel,
    request_data: _SetMutedRequest,
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> Response:
    """Mutes or unmutes a channel. Sent by the mute switch (`frontend/components/mixer.js`)."""
    await update_mixer_channel(app_state, channel, is_muted=request_data.is_muted)
    return Response(status_code=200)


@router.post("/{channel}/test", name="test_mixer_channel")
async def test_mixer_channel(
    channel: MixerChannel,
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> Response:
    """Plays a short test sound through the channel on the overlay (htmx; the answer only carries a toast)."""
    label: Final = channel_label(channel)
    response: Final = Response(status_code=200)
    if not app_state.overlay_event_queues:
        return trigger_toast(
            response,
            Toast(
                kind=ToastKind.WARNING,
                title="No overlay connected",
                message="Add /overlay as a browser source in OBS (or open it in a browser) to hear the test sound.",
            ),
        )
    await app_state.publish_overlay_event(MixerTestEvent(mixer_test=channel))
    state: Final = load_mixer_state(app_state.database)
    is_silent: Final = state.channel(channel).is_muted or (channel != MixerChannel.MASTER and state.master.is_muted)
    return trigger_toast(
        response,
        Toast(
            kind=ToastKind.WARNING if is_silent else ToastKind.INFO,
            message=f"Played a test sound for {label} on the overlay."
            + (" It's muted, so you won't hear it." if is_silent else ""),
        ),
    )
