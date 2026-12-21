import asyncio
import logging
from collections.abc import AsyncIterator
from typing import Annotated
from typing import Final
from uuid import uuid4

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from fastapi import WebSocket
from fastapi import status
from pydantic import ValidationError
from starlette.requests import Request
from starlette.responses import HTMLResponse
from starlette.responses import Response
from starlette.responses import StreamingResponse
from starlette.templating import Jinja2Templates

from chatbot2k.app_state import AppState
from chatbot2k.constants import TTS_AUDIO_ROUTE_PREFIX
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_templates
from chatbot2k.meters import MeterFrame
from chatbot2k.mixer import MixerEvent
from chatbot2k.mixer import load_mixer_state
from chatbot2k.overlay_version import OverlayReconnectEvent
from chatbot2k.overlay_version import OverlayVersionEvent
from chatbot2k.overlay_version import get_overlay_version
from chatbot2k.stage.elements import StageElementsEvent
from chatbot2k.stage.elements import load_persistent_elements
from chatbot2k.stage.layers import StageLayersEvent
from chatbot2k.stage.layers import load_stage_layers
from chatbot2k.stage.overlay_key import OVERLAY_KEY_PARAMETER
from chatbot2k.stage.overlay_key import is_overlay_key_valid
from chatbot2k.stage.protocol import MAX_RENDERER_ERROR_LENGTH
from chatbot2k.stage.protocol import OverlayClientEvent
from chatbot2k.stage.protocol import OverlayStatusReport
from chatbot2k.utils.sse import sse_encode

router: Final = APIRouter()

# The overlay's key, from the query string (`?key=...`, see `chatbot2k.stage.overlay_key`). Never log it.
type _OverlayKey = Annotated[str, Query(alias=OVERLAY_KEY_PARAMETER)]

# Shown in place of the overlay when its key is missing or outdated: small, on a transparent background, so that it
# doesn't cover the stream if OBS reloads an overlay whose key was replaced.
_INVALID_KEY_PAGE: Final = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="referrer" content="no-referrer"><title>Overlay</title>
<style>html,body{margin:0;background:transparent;font:16px system-ui,sans-serif;color:#fff}
p{display:inline-block;margin:8px;padding:6px 10px;background:rgba(0,0,0,.6);border-radius:6px}</style></head>
<body><p data-testid="overlay-key-invalid">
Overlay key missing or outdated: copy the overlay URL from the Stage page.</p></body></html>"""


def _forbidden() -> HTTPException:
    # Without the key in the message: error pages and logs must not repeat it.
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="The overlay key is missing or outdated.")


async def require_overlay_key(
    app_state: Annotated[AppState, Depends(get_app_state)],
    key: _OverlayKey = "",
) -> None:
    """Rejects requests of the overlay without the current key (403)."""
    if not is_overlay_key_valid(app_state.database, key):
        raise _forbidden()


@router.get("/overlay")
async def overlay(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    version: Annotated[str, Depends(get_overlay_version)],
    key: _OverlayKey = "",
) -> Response:
    """The overlay for the OBS browser source. `?preview=1` is the Stage page's preview (handled by the page)."""
    if not is_overlay_key_valid(app_state.database, key):
        return HTMLResponse(
            _INVALID_KEY_PAGE, status_code=status.HTTP_403_FORBIDDEN, headers={"Cache-Control": "no-store"}
        )
    response: Final = templates.TemplateResponse(
        request=request,
        name="overlay.html",
        context={"overlay_version": version},
    )
    # When the overlay reloads itself for a new version (#382), it must get the new page, not a cached one.
    response.headers["Cache-Control"] = "no-cache"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


_SSE_KEEP_ALIVE_INTERVAL = 1.0


@router.get("/overlay/events", name="overlay_events", dependencies=[Depends(require_overlay_key)])
async def overlay_events(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    version: Annotated[str, Depends(get_overlay_version)],
    preview: bool = False,
) -> StreamingResponse:
    """The overlay's events. `preview=true`: the Stage page's preview, which doesn't count as an overlay on stream."""

    async def _generate() -> AsyncIterator[bytes]:
        uuid: Final = uuid4()
        logging.info(f"{'Preview' if preview else 'Client'} connected to `/overlay/events` with UUID {uuid}")
        app_state.overlay_event_queues[uuid] = asyncio.Queue()
        app_state.stage.register(uuid, is_preview=preview)
        try:
            # First the version of the overlay page, so an overlay running old code reloads itself (#382). Then the
            # ID of the connection, the current mixer settings and the layers: the overlay keeps no state (also after a
            # reconnect). Changes made from here on are already queued.
            yield sse_encode(OverlayVersionEvent(overlay_version=version)).encode("utf-8")
            yield sse_encode(OverlayClientEvent(overlay_client=uuid)).encode("utf-8")
            yield sse_encode(MixerEvent(mixer=load_mixer_state(app_state.database))).encode("utf-8")
            yield sse_encode(StageLayersEvent(stage_layers=load_stage_layers(app_state.database))).encode("utf-8")
            persistent: Final = load_persistent_elements(app_state.database)
            yield sse_encode(StageElementsEvent(stage_elements=persistent)).encode("utf-8")
            while True:
                if app_state.is_shutting_down.is_set() or await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(
                        app_state.overlay_event_queues[uuid].get(),
                        timeout=_SSE_KEEP_ALIVE_INTERVAL,
                    )
                except TimeoutError:
                    # No new events--we send a comment message as keep-alive and continue waiting.
                    yield b": keep-alive\r\n\r\n"
                    continue
                if isinstance(event, OverlayReconnectEvent):
                    # The overlay reconnects on its own.
                    break
                yield sse_encode(event).encode("utf-8")
        except asyncio.CancelledError:
            # Client went away, stop sending events.
            pass
        finally:
            logging.info(f"Client disconnected from `/overlay/events` with UUID {uuid}")
            del app_state.overlay_event_queues[uuid]
            app_state.stage.unregister(uuid)

    headers: Final = {
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",  # If behind nginx, prevents buffering.
    }
    return StreamingResponse(_generate(), media_type="text/event-stream", headers=headers)


@router.post("/overlay/status", name="overlay_status", dependencies=[Depends(require_overlay_key)])
async def overlay_status(
    report: OverlayStatusReport,
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> Response:
    """What the overlay renders with (see `chatbot2k.stage.protocol`). A report for a connection that is gone (e.g. it
    crossed a reconnect) is ignored: the overlay reports again for its new connection. It isn't an error, so the
    overlay's console stays clean."""
    error: Final = None if report.error is None else report.error[:MAX_RENDERER_ERROR_LENGTH]
    app_state.stage.report_renderer(report.client, report.renderer, error)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# A frame is about 400 bytes; anything much larger isn't one.
_MAX_METER_MESSAGE_LENGTH: Final = 4096
# How often the meter socket checks for a shutdown while the overlay sends nothing.
_METER_SHUTDOWN_CHECK_INTERVAL: Final = 1.0


@router.websocket("/overlay/meters")
async def overlay_meters(
    websocket: WebSocket,
    app_state: Annotated[AppState, Depends(get_app_state)],
    key: _OverlayKey = "",
) -> None:
    """The overlay's level meters (#385), about 20 frames a second (see `chatbot2k.meters`). Invalid frames are
    ignored. Like `/overlay/events`, it needs the overlay's key; the socket closes when the key is replaced."""
    if not is_overlay_key_valid(app_state.database, key):
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return
    key_generation: Final = app_state.stage.key_generation
    await websocket.accept()
    relay: Final = app_state.meter_relay
    source: Final = relay.connect()
    try:
        while not app_state.is_shutting_down.is_set():
            if app_state.stage.key_generation != key_generation:
                await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
                break
            try:
                message = await asyncio.wait_for(websocket.receive(), timeout=_METER_SHUTDOWN_CHECK_INTERVAL)
            except TimeoutError:
                continue
            if message["type"] == "websocket.disconnect":
                break
            text = message.get("text")
            if not isinstance(text, str) or len(text) > _MAX_METER_MESSAGE_LENGTH:
                continue
            try:
                frame = MeterFrame.model_validate_json(text)
            except ValidationError:
                continue
            relay.publish(source, frame)
    finally:
        relay.disconnect(source)


@router.get(TTS_AUDIO_ROUTE_PREFIX + "/{audio_id}.wav", name="tts_audio")
async def tts_audio(
    audio_id: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> Response:
    """Synthesized speech for the overlay. Ids are random and expire shortly after playback."""
    wav: Final = app_state.tts_audio_store.get(audio_id)
    if wav is None:
        raise HTTPException(status_code=404)
    return Response(content=wav, media_type="audio/wav", headers={"Cache-Control": "no-store"})
