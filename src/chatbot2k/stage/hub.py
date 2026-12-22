"""What the server knows about the overlays right now (in memory, not saved): which of them are previews (the Stage
page's own, which don't count as an overlay on stream), whether their renderer started, and the elements shown since
the bot started (`chatbot2k.stage.elements`)."""

from collections.abc import Collection
from dataclasses import dataclass
from dataclasses import field
from enum import StrEnum
from typing import Final
from typing import Optional
from typing import final
from uuid import UUID

from chatbot2k.stage.elements import ShownElement
from chatbot2k.utils.changes import ChangeSignal


@final
class RendererKind(StrEnum):
    """What an overlay renders with (PixiJS's renderers), or that no renderer started."""

    WEBGL = "webgl"
    WEBGPU = "webgpu"
    CANVAS = "canvas"
    UNAVAILABLE = "unavailable"

    @property
    def label(self) -> str:
        match self:
            case RendererKind.WEBGL:
                return "WebGL"
            case RendererKind.WEBGPU:
                return "WebGPU"
            case RendererKind.CANVAS:
                return "Canvas 2D"
            case RendererKind.UNAVAILABLE:
                return "rendering unavailable"


@final
@dataclass
class OverlayClient:
    is_preview: bool
    # `None` until the overlay reported it.
    renderer: Optional[RendererKind] = None
    # Why no renderer started (only with `RendererKind.UNAVAILABLE`).
    renderer_error: Optional[str] = None


@final
@dataclass(frozen=True)
class OverlayStatus:
    """The connected overlays, for the Stage page."""

    # Overlays on stream (not counting previews).
    count: int
    # The renderers they reported, one per overlay that did.
    renderers: tuple[RendererKind, ...] = ()
    # Why rendering is unavailable, for each overlay where it is.
    renderer_errors: tuple[str, ...] = ()

    @property
    def is_rendering_unavailable(self) -> bool:
        return RendererKind.UNAVAILABLE in self.renderers


@final
@dataclass
class StageHub:
    """The connected overlays. The event streams register here (the queues stay in `AppState.overlay_event_queues`)."""

    clients: dict[UUID, OverlayClient] = field(default_factory=dict[UUID, OverlayClient])
    # Counts the key rotations, so that open connections (the level meters) notice that their key is no longer valid.
    key_generation: int = 0
    # The elements that show (or were made persistent) since the bot started, by ID.
    elements: dict[str, ShownElement] = field(default_factory=dict[str, ShownElement])
    # Notified whenever an overlay connects, disconnects or reports its renderer, or an element shows or leaves (the
    # Stage page's status).
    changes: ChangeSignal = field(default_factory=ChangeSignal)

    def register(self, client_id: UUID, *, is_preview: bool) -> None:
        self.clients[client_id] = OverlayClient(is_preview=is_preview)
        self.changes.notify()

    def unregister(self, client_id: UUID) -> None:
        self.clients.pop(client_id, None)
        self.changes.notify()

    def report_renderer(self, client_id: UUID, renderer: RendererKind, error: Optional[str] = None) -> bool:
        """Records what an overlay renders with. `False` if it isn't connected (any more)."""
        client: Final = self.clients.get(client_id)
        if client is None:
            return False
        client.renderer = renderer
        client.renderer_error = error if renderer == RendererKind.UNAVAILABLE else None
        self.changes.notify()
        return True

    def is_preview(self, client_id: UUID) -> bool:
        client: Final = self.clients.get(client_id)
        return client is not None and client.is_preview

    def overlay_count(self, connected: Collection[UUID]) -> int:
        """How many of the connected event streams (`AppState.overlay_event_queues`) are overlays on stream, not
        previews."""
        return sum(1 for client_id in connected if not self.is_preview(client_id))

    def status(self, connected: Collection[UUID]) -> OverlayStatus:
        on_stream: Final = [
            self.clients[client_id]
            for client_id in connected
            if client_id in self.clients and not self.clients[client_id].is_preview
        ]
        return OverlayStatus(
            count=self.overlay_count(connected),
            renderers=tuple(client.renderer for client in on_stream if client.renderer is not None),
            renderer_errors=tuple(
                client.renderer_error or "unknown error"
                for client in on_stream
                if client.renderer == RendererKind.UNAVAILABLE
            ),
        )
