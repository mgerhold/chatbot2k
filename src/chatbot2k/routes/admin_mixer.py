"""The audio mixer (#318, #392): its page (channel strips like on a mixing desk), the routes that change it, the test
buttons and the level meters. (The admin overview shows what's muted or soloed, and links to the page.)

The test buttons play something real where they can: a random soundboard clip, a random entrance sound, or a test
sentence synthesized by the TTS engine. The master channel, and a channel with nothing to play (or a failed
synthesis), play a short test tone instead.

Included in the admin router, so only the broadcaster can use it. Every change is saved and reaches the connected
overlays at once (see `chatbot2k.mixer`). The level meters (#385) come from the overlay (see `chatbot2k.meters`).
"""

import asyncio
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
from fastapi import HTTPException
from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import ValidationError
from starlette.requests import Request
from starlette.responses import Response
from starlette.responses import StreamingResponse
from starlette.templating import Jinja2Templates

from chatbot2k.app_state import AppState
from chatbot2k.constants import RELATIVE_SOUNDBOARD_FILES_DIRECTORY
from chatbot2k.database.engine import Database
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_templates
from chatbot2k.mixer import MixerChannel
from chatbot2k.mixer import MixerTestEvent
from chatbot2k.mixer import SoundKind
from chatbot2k.mixer import channel_icon
from chatbot2k.mixer import channel_label
from chatbot2k.mixer import load_mixer_state
from chatbot2k.mixer import update_limiter
from chatbot2k.mixer import update_mixer_channel
from chatbot2k.models.overlay_event import OverlayEvent
from chatbot2k.models.soundboard_event import SoundboardEvent
from chatbot2k.models.tts_event import TtsEvent
from chatbot2k.stage.assets import default_asset_resolver
from chatbot2k.tts.player import TtsError
from chatbot2k.tts.types import TtsLanguage
from chatbot2k.types.template_contexts import AdminDashboardActivePage
from chatbot2k.types.template_contexts import AdminMixerContext
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.template_contexts import MixerChannelControl
from chatbot2k.utils.desk_fader import SCALE
from chatbot2k.utils.desk_fader import db_position
from chatbot2k.utils.desk_fader import format_db
from chatbot2k.utils.desk_fader import gain_db
from chatbot2k.utils.htmx import Toast
from chatbot2k.utils.htmx import ToastKind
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


def mixer_channel_controls(database: Database) -> list[MixerChannelControl]:
    """The channels in the order the mixer card shows them."""
    state: Final = load_mixer_state(database)
    return [
        MixerChannelControl(
            channel=channel.value,
            label=channel_label(channel),
            icon=channel_icon(channel),
            input_gain_db=state.channel(channel).input_gain_db,
            volume=state.channel(channel).volume,
            is_muted=state.channel(channel).is_muted,
            is_soloed=state.channel(channel).is_soloed,
            limiter=state.channel(channel).limiter,
            fader_position=db_position(gain_db(state.channel(channel).volume)),
            fader_label=format_db(gain_db(state.channel(channel).volume)),
            input_gain_label=format_db(state.channel(channel).input_gain_db),
        )
        for channel in (MixerChannel.SOUNDBOARD, MixerChannel.ENTRANCE_SOUND, MixerChannel.TTS, MixerChannel.MASTER)
    ]


def _unprocessable(error: ValidationError | ValueError) -> HTTPException:
    if isinstance(error, ValidationError):
        return HTTPException(status_code=422, detail=error.errors(include_url=False, include_input=False))
    return HTTPException(status_code=422, detail=str(error))


@router.get("", name="admin_mixer")
async def admin_mixer(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    """The mixer page (#392): channel strips like on a mixing desk, with the master on the right."""
    context: Final = AdminMixerContext(
        **common_context.model_dump(),
        active_page=AdminDashboardActivePage.MIXER,
        mixer_channels=mixer_channel_controls(app_state.database),
        fader_scale=[(tick.label, tick.position, tick.is_zero) for tick in SCALE],
    )
    return templates.TemplateResponse(request=request, name="admin/mixer.html", context=context.model_dump())


@final
class _SetChannelRequest(BaseModel):
    """The settings of a channel strip to change (the others stay). The ranges are those of `MixerChannelState`."""

    model_config = ConfigDict(extra="forbid")

    input_gain_db: Optional[float] = None
    # The fader, as linear gain.
    volume: Optional[float] = None
    is_muted: Optional[bool] = None
    is_soloed: Optional[bool] = None


@router.post("/{channel}", name="set_mixer_channel")
async def set_mixer_channel(
    channel: MixerChannel,
    request_data: _SetChannelRequest,
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> Response:
    """Changes the input gain, fader, mute or solo of a channel (the master has no input gain and no solo)."""
    try:
        await update_mixer_channel(app_state, channel, request_data.model_dump(exclude_none=True))
    except (ValidationError, ValueError) as error:
        raise _unprocessable(error) from error
    return Response(status_code=200)


@final
class _SetLimiterRequest(BaseModel):
    """The settings to change (the others stay). The ranges are those of `LimiterSettings`."""

    model_config = ConfigDict(extra="forbid")

    is_bypassed: Optional[bool] = None
    ceiling_db: Optional[float] = None
    output_gain_db: Optional[float] = None
    release_ms: Optional[float] = None
    lookahead_ms: Optional[float] = None


@router.post("/{channel}/limiter", name="set_mixer_channel_limiter")
async def set_mixer_channel_limiter(
    channel: MixerChannel,
    request_data: _SetLimiterRequest,
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> Response:
    """Changes settings of a channel's limiter (#386). Sent by the limiter's settings
    (`frontend/components/limiter.js`)."""
    try:
        await update_limiter(app_state, channel, request_data.model_dump(exclude_none=True))
    except ValidationError as error:
        raise _unprocessable(error) from error
    return Response(status_code=200)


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


def _test_tone(channel: MixerChannel, label: str, fallback_reason: str | None = None) -> _TestSound:
    return _TestSound(
        events=[MixerTestEvent(mixer_test=channel)],
        description=f"a test tone for {label}",
        fallback_reason=fallback_reason,
    )


async def _test_sound(channel: MixerChannel, app_state: AppState) -> _TestSound:
    """What the test button of the channel plays: something real where possible, else the test tone."""
    label: Final = channel_label(channel)
    match channel:
        case MixerChannel.SOUNDBOARD:
            clips: Final = app_state.database.get_soundboard_commands()
            if not clips:
                return _test_tone(channel, label, "There are no soundboard clips yet.")
            clip: Final = random.choice(clips)  # noqa: S311 # Not security-sensitive.
            return _TestSound(
                events=[SoundboardEvent(clip_url=_clip_url(clip.filename), volume=clip.volume)],
                description=f"the soundboard clip !{clip.name}",
            )
        case MixerChannel.ENTRANCE_SOUND:
            entrance_sounds: Final = app_state.database.get_all_entry_sounds()
            if not entrance_sounds:
                return _test_tone(channel, label, "There are no entrance sounds yet.")
            entrance_sound: Final = random.choice(entrance_sounds)  # noqa: S311 # Not security-sensitive.
            return _TestSound(
                events=[
                    SoundboardEvent(
                        clip_url=_clip_url(entrance_sound.filename), volume=1.0, sound_kind=SoundKind.ENTRANCE_SOUND
                    )
                ],
                description="a random entrance sound",
            )
        case MixerChannel.TTS:
            text, language = random.choice(TTS_TEST_SENTENCES)  # noqa: S311 # Not security-sensitive.
            try:
                # Synthesized like a preview, so it doesn't go through (or show up in) the TTS queue. The overlay
                # still plays it after the TTS audio it is playing.
                preview: Final = await app_state.tts_player.preview(text, language=language)
            except TtsError:
                return _test_tone(channel, label, "The TTS engine couldn't synthesize the test sentence.")
            if preview.failed or not preview.chunks:
                return _test_tone(channel, label, "The TTS engine couldn't synthesize the test sentence.")
            return _TestSound(
                events=[TtsEvent(tts_audio_url=chunk.audio_url, volume=1.0) for chunk in preview.chunks],
                description=f'"{text}" (TTS)',
            )
        case MixerChannel.OVERLAY:
            sound: Final = random.choice(default_asset_resolver().sounds())  # noqa: S311 # Not security-sensitive.
            return _TestSound(
                events=[SoundboardEvent(clip_url=sound.url, volume=1.0, sound_kind=SoundKind.OVERLAY)],
                description=f"the overlay sound '{sound.name}'",
            )
        case MixerChannel.MASTER:
            return _test_tone(channel, label)


@router.post("/{channel}/test", name="test_mixer_channel")
async def test_mixer_channel(
    channel: MixerChannel,
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> Response:
    """Plays something through the channel on the overlay (htmx; the answer only carries a toast)."""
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
    test_sound: Final = await _test_sound(channel, app_state)
    for event in test_sound.events:
        await app_state.publish_overlay_event(event)
    state: Final = load_mixer_state(app_state.database)
    is_silent: Final = state.is_silenced(channel)
    message: Final = (
        (f"{test_sound.fallback_reason} " if test_sound.fallback_reason is not None else "")
        + f"Played {test_sound.description} on the overlay."
        + (" It's muted (or another channel is soloed), so you won't hear it." if is_silent else "")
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
