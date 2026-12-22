"""The Stage's messages between the server and the overlay (#345, #347).

Server -> overlay, on the event stream (`/overlay/events?key=...`), each a JSON object with one top-level key:

- When an overlay connects, in this order: `overlay_version` (#382), `overlay_client` (`OverlayClientEvent`), `mixer`
  (#392), `stage_layers` (`chatbot2k.stage.layers.StageLayersEvent`). Changes made from then on follow as they
  happen. The overlay keeps no state of its own: what it needs after a reload, the server sends again.
- `stage_layers` again whenever a layer or a sound route changes (the whole state).

Overlay -> server:

- `POST /overlay/status?key=...` (`OverlayStatusReport`): what the overlay renders with, or that no renderer started.
  The Stage page shows it.
- The level meters (`/overlay/meters?key=...`, #385).

There are no acknowledgements for animations (decided in #345): the server times a script's waits from the durations
it sends.
"""

from typing import Annotated
from typing import Final
from typing import Optional
from typing import final
from uuid import UUID

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import StringConstraints

from chatbot2k.stage.hub import RendererKind

# Why no renderer started, as the overlay reports it (e.g. an exception's message): cut to this length.
MAX_RENDERER_ERROR_LENGTH: Final = 300


@final
class OverlayClientEvent(BaseModel):
    """Tells an overlay the ID of its connection, which it sends along with its status reports."""

    overlay_client: UUID


@final
class OverlayStatusReport(BaseModel):
    """What an overlay renders with (`POST /overlay/status`)."""

    model_config = ConfigDict(extra="ignore")

    client: UUID
    renderer: RendererKind
    error: Optional[Annotated[str, StringConstraints(max_length=MAX_RENDERER_ERROR_LENGTH * 4)]] = None
