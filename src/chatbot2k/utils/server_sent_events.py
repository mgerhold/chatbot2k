"""Server-sent events that tell live parts of a page to reload (see frontend/components/live-reload.js)."""

import asyncio
from collections.abc import AsyncIterator
from typing import Final

from starlette.requests import Request
from starlette.responses import StreamingResponse

from chatbot2k.app_state import AppState
from chatbot2k.utils.changes import ChangeSignal
from chatbot2k.utils.changes import wait_for_any

# How often the live view sends a keep-alive (and notices that the browser went away).
EVENTS_KEEP_ALIVE_SECONDS: Final = 5.0


def change_events(request: Request, app_state: AppState, signals: list[ChangeSignal]) -> StreamingResponse:
    """Server-sent events: "changed" whenever one of the signals is notified, and keep-alives meanwhile (e.g. for the
    live lists of the moderator area and the Event Log page). The page loads the new state itself."""

    async def _generate() -> AsyncIterator[bytes]:
        versions = [signal.version for signal in signals]
        try:
            while not app_state.is_shutting_down.is_set() and not await request.is_disconnected():
                changed = await wait_for_any(
                    list(zip(signals, versions, strict=True)), timeout_seconds=EVENTS_KEEP_ALIVE_SECONDS
                )
                if not changed:
                    yield b": keep-alive\r\n\r\n"
                    continue
                versions = [signal.version for signal in signals]
                yield b"event: message\r\ndata: changed\r\n\r\n"
        except asyncio.CancelledError:
            # The browser went away.
            pass

    return StreamingResponse(
        _generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
