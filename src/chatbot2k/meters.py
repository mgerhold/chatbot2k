"""Level meters of the mixer (#385), measured in the overlay and shown in the web interface.

The overlay measures peak and RMS after each kind gain and after the master gain (an AudioWorklet,
`static/overlay/mixer-worklet.js`; the limiters of #386 and the compressors of #398 report their own meters) and
sends them about 20 times a second over a WebSocket (`/overlay/meters`). This module relays them to the admin pages
(server-sent events, `/admin/mixer/meters`). It keeps only the newest frame and stores nothing.

Several overlays can be connected (e.g. OBS and a browser tab). The meters show one of them: the one that connected
to `/overlay/meters` first, and the next one when it disconnects.

The WebSocket needs a proxy that passes `Upgrade` and `Connection` (nginx: `proxy_http_version 1.1;`,
`proxy_set_header Upgrade $http_upgrade;`, `proxy_set_header Connection "upgrade";`).
"""

import time
from collections.abc import Callable
from typing import Annotated
from typing import Final
from typing import Optional
from typing import final
from uuid import UUID
from uuid import uuid4

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field

from chatbot2k.mixer import EFFECT_KEY_PATTERN
from chatbot2k.mixer import MAX_EFFECTS
from chatbot2k.mixer import MAX_GROUPS
from chatbot2k.mixer import STRIP_KEY_PATTERN
from chatbot2k.stage.layers import MAX_LAYERS
from chatbot2k.utils.changes import ChangeSignal

# A frame older than this counts as "the overlay doesn't send meters" (e.g. it can't, without a secure context).
METERING_TIMEOUT_SECONDS: Final = 1.0

# A strip of the mixer (#435): "master", "layer-<id>" or "group-<id>".
type StripKey = Annotated[str, Field(pattern=STRIP_KEY_PATTERN)]
# An effect of a strip (#398): "<strip key>/<effect ID>".
type EffectKey = Annotated[str, Field(pattern=EFFECT_KEY_PATTERN)]
# At most one reading per strip.
_MAX_STRIPS: Final = 1 + MAX_LAYERS + MAX_GROUPS

# Levels in dBFS; anything below the meters' scale is as good as silence. (None: silence.)
type Level = Optional[Annotated[float, Field(ge=-200.0, le=24.0)]]


@final
class MeterReading(BaseModel):
    """The level at one measuring point: peak and RMS in dBFS (None: silence)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    peak: Level = None
    rms: Level = None


# Gain reduction of a limiter or compressor in dB: 0 (none) or less.
type GainReduction = Annotated[float, Field(ge=-200.0, le=0.0)]


@final
class LimiterReading(BaseModel):
    """The meters of a limiter (#386) or compressor (#398), while it's on: the level going in and coming out, and the
    gain reduction now and the most since the last frame."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    input: MeterReading
    output: MeterReading
    gain_reduction: GainReduction
    gain_reduction_max: GainReduction


@final
class MeterFrame(BaseModel):
    """What the overlay sends: the levels of each strip (by key, "master" too), after its fader; and the meters of the
    limiters and compressors that are on, by effect key (#398; one that is on but missing here can't run on the
    overlay)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    channels: dict[StripKey, MeterReading] = Field(max_length=_MAX_STRIPS)
    limiters: dict[EffectKey, LimiterReading] = Field(
        default_factory=dict[EffectKey, LimiterReading], max_length=_MAX_STRIPS * MAX_EFFECTS
    )


@final
class MeterSnapshot(BaseModel):
    """What the web interface gets."""

    model_config = ConfigDict(frozen=True)

    # How many overlays are connected (to `/overlay/events`; the meters show the first one that sends levels).
    overlays: int
    # Whether an overlay sent levels recently. With an overlay but no levels, it can't measure: no secure context
    # (AudioWorklet needs https or localhost), or the WebSocket doesn't get through a proxy.
    is_metering: bool
    channels: Optional[dict[StripKey, MeterReading]] = None
    limiters: Optional[dict[EffectKey, LimiterReading]] = None


@final
class MeterRelay:
    """Takes the frames of the overlays and keeps the newest one of the overlay the meters show."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock: Final = clock
        # In the order they connected; the first one is the source.
        self._sources: Final[list[UUID]] = []
        self._frame: Optional[MeterFrame] = None
        self._frame_at = 0.0
        # Notified on every frame and whenever an overlay connects or disconnects.
        self.changes: Final = ChangeSignal()

    def connect(self) -> UUID:
        source: Final = uuid4()
        self._sources.append(source)
        self.changes.notify()
        return source

    def disconnect(self, source: UUID) -> None:
        if source not in self._sources:
            return
        was_active: Final = self._sources[0] == source
        self._sources.remove(source)
        if was_active:
            # The next overlay's levels come with its next frame.
            self._frame = None
        self.changes.notify()

    def publish(self, source: UUID, frame: MeterFrame) -> None:
        """Stores the frame if it comes from the overlay the meters show; frames of the others are ignored."""
        if not self._sources or self._sources[0] != source:
            return
        self._frame = frame
        self._frame_at = self._clock()
        self.changes.notify()

    def snapshot(self, *, overlays: int) -> MeterSnapshot:
        """`overlays`: how many overlays are connected, also those that send no levels."""
        is_metering: Final = self._frame is not None and self._clock() - self._frame_at <= METERING_TIMEOUT_SECONDS
        return MeterSnapshot(
            overlays=overlays,
            is_metering=is_metering,
            channels=self._frame.channels if is_metering and self._frame is not None else None,
            limiters=self._frame.limiters if is_metering and self._frame is not None else None,
        )
